"""Exercise one named video.ready event through the isolated Webhook proxy."""

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import URLError
from uuid import UUID

import django

sys.path.insert(0, "/app")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "vidharbor.settings")
django.setup()

from django.conf import settings
from django.core.management import call_command
from vidharbor.management.commands import notify_ready
from vidharbor.models import Delivery, Outbox
from vidharbor.notifications import Webhook, attach_existing_ready, claim, finish

URL = "http://127.0.0.1:18080/video-ready"


def require_chaos():
    if settings.DATABASES["default"]["NAME"] != "vidharbor_chaos" or settings.RESTORE_MODE:
        raise RuntimeError("Expected the active isolated chaos database")


class ObservedWebhook(Webhook):
    def send(self, event, now=None):
        began = datetime.now(timezone.utc)
        monotonic = time.monotonic()
        open_request = self.opener.open
        timed_out = False

        def observe_open(*args, **kwargs):
            nonlocal timed_out
            try:
                return open_request(*args, **kwargs)
            except (TimeoutError, URLError) as error:
                timed_out = isinstance(error, TimeoutError) or isinstance(getattr(error, "reason", None), TimeoutError)
                raise

        self.opener.open = observe_open
        try:
            outcome, reason, retry_after = super().send(event, now)
        finally:
            self.opener.open = open_request
        print(json.dumps({
            "type": "notifier-attempt", "event_id": str(event.pk),
            "started_utc": began.isoformat(), "finished_utc": datetime.now(timezone.utc).isoformat(),
            "http_elapsed_ms": round((time.monotonic() - monotonic) * 1000, 3),
            "socket_timeout": timed_out, "outcome": outcome, "reason": reason,
        }), flush=True)
        return outcome, reason, retry_after


def notify(event_id):
    notify_ready.Webhook = ObservedWebhook
    call_command(notify_ready.Command(), url=URL, allow_host=["127.0.0.1"],
                 allow_test_loopback=True, only_test_event=event_id)


def inspect(event_id):
    fields = ("state", "attempts", "total_attempts", "started_at", "due_at", "reason")
    print(json.dumps(Delivery.objects.filter(pk=event_id).values(*fields).first(), default=str))


def send_once(event_id):
    source = Outbox.objects.get(pk=event_id, kind="video.ready")
    transport = Webhook(
        URL, ["127.0.0.1"],
        Path("/run/secrets/webhook_secret").read_bytes().strip(), allow_test_loopback=True,
    )
    attach_existing_ready(only_event_id=source.pk)
    delivery = claim(source.pk)
    if delivery is None:
        raise RuntimeError("The selected event is not due or cannot be sent")
    began = time.monotonic()
    outcome, reason, retry_after = transport.send(delivery.event)
    elapsed_ms = round((time.monotonic() - began) * 1000, 3)
    finish(delivery, outcome, reason, retry_after)
    delivery.refresh_from_db()
    print(json.dumps({
        "event_id": str(source.pk), "video_id": str(delivery.event.video_id),
        "row": delivery.event.sheet_row, "outcome": outcome, "reason": reason,
        "state": delivery.state, "attempts": delivery.attempts,
        "total_attempts": delivery.total_attempts, "http_elapsed_ms": elapsed_ms,
        "http_ack_verified": outcome == "written",
    }))
    if outcome != "written" or delivery.state != Delivery.State.WRITTEN:
        raise SystemExit(1)


if __name__ == "__main__":
    require_chaos()
    if len(sys.argv) == 2:
        send_once(UUID(sys.argv[1]))
    else:
        {"notify": notify, "inspect": inspect}[sys.argv[1]](UUID(sys.argv[2]))
