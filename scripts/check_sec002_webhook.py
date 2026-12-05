"""Send one signed event to an ephemeral loopback-only test receiver."""
import json
import os
import secrets
import sys
import tempfile
import threading
from unittest.mock import patch
from uuid import UUID

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "vidharbor.settings")
django.setup()

from django.core.management import call_command
from vidharbor.models import ReadyEvent, SheetAllocator
from vidharbor.notifications import Webhook
from vidharbor.test_receiver import receiver


def main(video_id):
    secret = secrets.token_hex(48).encode()
    rows = {}

    def write_row(payload):
        number = payload["sheet_row"]
        return 200 if rows.setdefault(number, payload) == payload else 409

    with receiver(secret, ("127.0.0.1", 0)) as server, tempfile.NamedTemporaryFile() as file:
        file.write(secret)
        file.flush()
        url = f"http://127.0.0.1:{server.server_port}/video-ready"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        with patch("vidharbor.test_receiver.write_row", side_effect=write_row):
            thread.start()
            try:
                call_command("notify_ready", "--url", url, "--allow-host", "127.0.0.1",
                             "--allow-test-loopback", "--secret-file", file.name, "--once")
                event = ReadyEvent.objects.get(video_id=video_id)
                assert event.delivery.state == "WRITTEN"
                webhook = Webhook(url, ["127.0.0.1"], secret, allow_test_loopback=True)
                assert webhook.send(event)[0] == "written"
            finally:
                server.shutdown()
                thread.join()
    count = sum(row["event_id"] == str(event.pk) for row in rows.values())
    assert count == 1
    print(json.dumps({"event_id": str(event.pk), "row": event.sheet_row,
                      "allocator": SheetAllocator.objects.get(pk=1).next_row, "records": count}))


if __name__ == "__main__":
    main(UUID(sys.argv[1]))
