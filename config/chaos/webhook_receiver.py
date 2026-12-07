"""Serve the existing signed test receiver with a private SQLite store."""

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

import django
from django.conf import settings

sys.path.insert(0, "/app")
settings.configure(
    INSTALLED_APPS=["django.contrib.auth", "django.contrib.contenttypes", "vidharbor"],
    DATABASES={"default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": "/var/lib/vidharbor/test-webhook-receiver.sqlite3",
    }},
    USE_TZ=True,
)
django.setup()

from django.db import connection
from vidharbor.models import ReceiverRow
from vidharbor import test_receiver


def record_writes():
    write_row = test_receiver.write_row

    def observed(payload):
        status = write_row(payload)
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        print(json.dumps({"type": "receiver-write", "at_utc": datetime.now(timezone.utc).isoformat(),
                          "event_id": payload["event_id"], "row": payload["sheet_row"],
                          "status": status, "payload_sha256": digest}), flush=True)
        return status

    test_receiver.write_row = observed


def main():
    if sys.argv[1:] == ["serve"]:
        if ReceiverRow._meta.db_table not in connection.introspection.table_names():
            with connection.schema_editor() as schema:
                schema.create_model(ReceiverRow)
        connection.close()
        secret = Path("/run/secrets/webhook_secret").read_bytes().strip()
        record_writes()
        with test_receiver.receiver(secret, ("127.0.0.1", 18081)) as server:
            print("Local test receiver ready on 127.0.0.1:18081", flush=True)
            server.serve_forever()
    elif len(sys.argv) == 3 and sys.argv[1] == "inspect":
        event_id = UUID(sys.argv[2])
        rows = ReceiverRow.objects.filter(event_id=event_id)
        print(json.dumps({"rows": list(rows.values("number", "event_id")),
                          "total_rows": ReceiverRow.objects.count()}, default=str))
    else:
        raise SystemExit("Usage: webhook_receiver.py serve | inspect EVENT_ID")


if __name__ == "__main__":
    main()
