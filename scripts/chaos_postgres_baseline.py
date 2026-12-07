"""Exercise one normal upload on the dedicated PostgreSQL proxy lab."""

import hashlib
import json
import socket
import sys
import time
from datetime import datetime, timezone
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, HTTPCookieProcessor, ProxyHandler, Request, build_opener
from uuid import uuid4

import django

from smoke_s07 import normalized_id, spans

HTTP_TIMEOUT = 15
POLL_TIMEOUT = 120


class LocalRequests(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(opener, url, *, method="GET", data=None, headers=None, expected=200):
    headers = {"Host": "127.0.0.1", **(headers or {})} if url.startswith("http://web/") else (headers or {})
    if isinstance(data, dict):
        data = json.dumps(data).encode()
        headers = {**headers, "Content-Type": "application/json"}
    with opener.open(Request(url, data=data, headers=headers, method=method), timeout=HTTP_TIMEOUT) as response:
        if response.status != expected:
            raise RuntimeError(f"Unexpected HTTP status {response.status} for {method} {url}")
        return response.read(), response.headers


def wait_for(check, detail):
    until = time.monotonic() + POLL_TIMEOUT
    while time.monotonic() < until:
        result = check()
        if result is not None:
            return result
        time.sleep(2)
    raise RuntimeError(f"Timed out waiting for {detail}")


def tempo_ready(opener):
    try:
        request(opener, "http://tempo:3200/ready")
    except HTTPError as exc:
        if exc.code == 503:
            return None
        raise
    return True


def prometheus(opener):
    query = '{__name__=~"up|vidharbor_metrics_collection_up|vidharbor_backend_up|vidharbor_queue_ready_messages|vidharbor_processing_jobs|vidharbor_attempt_duration_seconds_count|vidharbor_attempt_duration_seconds_sum|vidharbor_command_outbox_pending|vidharbor_webhook_deliveries"}'
    body, _ = request(opener, "http://prometheus:9090/api/v1/query?" + urlencode({"query": query}))
    return json.loads(body)["data"]["result"]


def metric(samples, name, **labels):
    matching = [
        float(sample["value"][1])
        for sample in samples
        if sample["metric"]["__name__"] == name
        and all(sample["metric"].get(key) == value for key, value in labels.items())
    ]
    return matching[0] if len(matching) == 1 else None


def snapshot(samples):
    targets = {
        item["metric"]["instance"]: int(float(item["value"][1]))
        for item in samples if item["metric"]["__name__"] == "up"
    }
    return {
        "targets": targets,
        "collector_up": metric(samples, "vidharbor_metrics_collection_up"),
        "postgres_up": metric(samples, "vidharbor_backend_up", backend="postgres"),
        "rabbitmq_up": metric(samples, "vidharbor_backend_up", backend="rabbitmq"),
        "ready_messages": metric(samples, "vidharbor_queue_ready_messages", queue="video.jobs"),
        "dlq_messages": metric(samples, "vidharbor_queue_ready_messages", queue="video.dlq"),
        "jobs_succeeded": metric(samples, "vidharbor_processing_jobs", state="ready"),
        "attempt_count": metric(samples, "vidharbor_attempt_duration_seconds_count"),
        "attempt_seconds_sum": metric(samples, "vidharbor_attempt_duration_seconds_sum"),
        "outbox_pending": metric(samples, "vidharbor_command_outbox_pending"),
        "webhook_deliveries": {
            item["metric"]["state"]: int(float(item["value"][1]))
            for item in samples if item["metric"]["__name__"] == "vidharbor_webhook_deliveries"
        },
    }


def healthy_snapshot(opener):
    state = snapshot(prometheus(opener))
    if (len(state["targets"]) == 7 and all(state["targets"].values())
            and all(state[key] == 1 for key in ("collector_up", "postgres_up", "rabbitmq_up"))
            and all(state[key] is not None for key in (
                "jobs_succeeded", "attempt_count", "attempt_seconds_sum",
                "ready_messages", "dlq_messages", "outbox_pending"))
            and len(state["webhook_deliveries"]) == 6 and not any(state["webhook_deliveries"].values())):
        return state
    return None


def main(fixture):
    # The launcher mounts the script outside the application working directory.
    sys.path.insert(0, str(Path.cwd()))
    django.setup()
    from django.conf import settings
    from django.db import connection
    from vidharbor.metrics_sampler import DEADLINE, INTERVAL, MAX_AGE
    from vidharbor.models import Job

    db = settings.DATABASES["default"]
    if db["NAME"] != "vidharbor_chaos" or db["HOST"] != "toxiproxy":
        raise RuntimeError("The smoke test requires the dedicated proxied database.")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT current_database(), host(inet_client_addr()), "
            "current_setting('statement_timeout'), current_setting('lock_timeout'), "
            "current_setting('idle_in_transaction_session_timeout')"
        )
        db_name, peer, statement_timeout, lock_timeout, idle_timeout = cursor.fetchone()
    proxy_address = socket.gethostbyname("toxiproxy")
    if db_name != "vidharbor_chaos" or peer != proxy_address:
        raise RuntimeError("PostgreSQL did not see the Toxiproxy container as the client.")
    connection.close()

    anonymous = build_opener(ProxyHandler({}), LocalRequests())
    author = build_opener(ProxyHandler({}), LocalRequests(), HTTPCookieProcessor(CookieJar()))
    base = "http://web"
    request(anonymous, base + "/health/ready")
    wait_for(lambda: tempo_ready(anonymous), "Tempo readiness")
    before = wait_for(lambda: healthy_snapshot(anonymous), "healthy pre-upload metrics")

    def csrf():
        body, _ = request(author, base + "/api/auth/session")
        return {"X-CSRFToken": json.loads(body)["csrf_token"]}

    content = fixture.read_bytes()
    if not 0 < len(content) <= 16 * 1024**2:
        raise RuntimeError("Use a small local MP4 fixture.")
    suffix = uuid4().hex
    account = {"username": "chaos-baseline-" + suffix[:12], "password": "Lab-only-" + uuid4().hex}
    request(author, base + "/api/auth/register", method="POST", data=account, headers=csrf(), expected=201)
    request(author, base + "/api/auth/login", method="POST", data=account, headers=csrf())

    started_utc = datetime.now(timezone.utc).isoformat()
    started = time.monotonic()
    body, _ = request(author, base + "/api/uploads", method="POST", expected=201, headers=csrf(),
                      data={"title": "PostgreSQL proxy baseline " + suffix[:8], "size": len(content)})
    upload_id = json.loads(body)["id"]
    upload_url = base + "/api/uploads/" + upload_id
    _, put = request(author, upload_url + "/content", method="PUT", data=content,
                     headers={**csrf(), "Content-Type": "application/octet-stream"})
    body, completed = request(author, upload_url + "/complete", method="POST",
                              headers={**csrf(), "traceparent": put["traceparent"]})
    created = json.loads(body)
    trace_id = put["traceparent"].split("-")[1]
    if completed["traceparent"].split("-")[1] != trace_id or completed["X-Correlation-ID"] != upload_id:
        raise RuntimeError("Upload and completion did not share the expected IDs.")

    def published_video():
        body, _ = request(anonymous, base + "/api/catalog")
        return next((video for video in json.loads(body)["videos"] if video["id"] == created["video_id"]), None)

    video = wait_for(published_video, "video publication")
    publication_wall_seconds = round(time.monotonic() - started, 3)
    playlist, _ = request(anonymous, base + video["playlist_url"])
    if not playlist.startswith(b"#EXTM3U"):
        raise RuntimeError("The new video has no valid HLS master playlist.")
    job_state = Job.objects.values_list("state", flat=True).get(pk=created["job_id"])
    if job_state != Job.State.SUCCEEDED:
        raise RuntimeError("The traced job did not reach SUCCEEDED.")

    def exported_trace():
        try:
            data, _ = request(anonymous, "http://tempo:3200/api/traces/" + trace_id)
        except HTTPError as exc:
            if exc.code == 404:
                return None
            raise
        trace = spans(json.loads(data))
        matching = []
        for span in trace:
            attrs = {attr["key"]: attr["value"].get("stringValue") for attr in span.get("attributes", [])}
            if attrs.get("vidharbor.job_id") == created["job_id"] and attrs.get("vidharbor.correlation_id") == upload_id:
                matching.append({
                    "name": span["name"],
                    "service": span["service"],
                    "span_id": normalized_id(span["spanId"], 8),
                    "start_unix_ns": span["startTimeUnixNano"],
                    "duration_ms": round((int(span["endTimeUnixNano"]) - int(span["startTimeUnixNano"])) / 1e6, 3),
                })
        return matching if {"job.create", "outbox.publish", "worker.process", "video.publish"}.issubset(
            item["name"] for item in matching
        ) else None

    trace = wait_for(exported_trace, "correlated Tempo spans")

    def collected():
        state = healthy_snapshot(anonymous)
        if (state is not None and state["jobs_succeeded"] >= before["jobs_succeeded"] + 1
                and state["attempt_count"] >= before["attempt_count"] + 1):
            return state
        return None

    after = wait_for(collected, "Prometheus job and attempt deltas")
    return {
        "status": "PASS", "started_utc": started_utc, "finished_utc": datetime.now(timezone.utc).isoformat(),
        "fixture": {"size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()},
        "database": {"name": db_name, "host": db["HOST"], "port": db["PORT"],
                     "server_observed_client_ip": peer, "toxiproxy_ip": proxy_address},
        "timeouts": {
            "django_connect_seconds": db["OPTIONS"]["connect_timeout"],
            "django_conn_max_age_seconds": db["CONN_MAX_AGE"],
            "postgres_statement": statement_timeout, "postgres_lock": lock_timeout,
            "postgres_idle_in_transaction": idle_timeout,
            "collector_deadline_seconds": DEADLINE, "collector_wait_seconds": INTERVAL,
            "collector_max_snapshot_age_seconds": MAX_AGE, "smoke_http_seconds": HTTP_TIMEOUT,
        },
        "job": {**created, "upload_id": upload_id, "correlation_id": upload_id, "trace_id": trace_id,
                "state": str(job_state), "publication_wall_seconds": publication_wall_seconds, "hls_master": True},
        "tempo": trace, "prometheus_before": before, "prometheus_after": after,
    }


if __name__ == "__main__":
    try:
        print(json.dumps(main(Path(sys.argv[1])), ensure_ascii=True))
    except HTTPError as exc:
        sys.exit(f"Baseline request failed with HTTP {exc.code}.")
