import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

from vidharbor.models import ReadyEvent
from vidharbor.notifications import Webhook, enqueue_existing, retry_manually, run_once, attach_existing_ready
from vidharbor import metrics


class Command(BaseCommand):
    help = "Deliver existing S04 video.ready events; no publication or transcoding."

    def add_arguments(self, parser):
        parser.add_argument("--url")
        parser.add_argument("--allow-host", action="append", default=[])
        parser.add_argument("--secret-file", default="/run/secrets/webhook_secret")
        parser.add_argument("--allow-test-loopback", action="store_true")
        parser.add_argument("--only-test-event", type=UUID, help="Limit the isolated chaos notifier to one event.")
        parser.add_argument("--once", action="store_true")
        parser.add_argument("--retry", help="Manually retry a blocked/exhausted event UUID.")

    def handle(self, *args, **options):
        from django.conf import settings
        if settings.RESTORE_MODE:
            raise CommandError("Restore mode: notifier is paused")
        only_event_id = options["only_test_event"]
        if only_event_id is not None and (
            not options["allow_test_loopback"] or settings.DATABASES["default"]["NAME"] != "vidharbor_chaos"
            or options["retry"]
        ):
            raise CommandError("Selecting one test event requires the local chaos notifier.")
        if options["retry"]:
            try:
                retry_manually(options["retry"])
            except (ValueError, ReadyEvent.DoesNotExist):
                raise CommandError("Event is missing or not retryable") from None
            self.stdout.write("Delivery scheduled with the existing event ID and row.")
            return
        try:
            if only_event_id is not None:
                destination = urlsplit(options["url"] or "")
                if destination.scheme != "http" or destination.hostname != "127.0.0.1":
                    raise CommandError("A selected test event may only be sent to the local loopback receiver.")
            secret = Path(options["secret_file"]).read_bytes().strip()
            webhook = Webhook(options["url"] or "", options["allow_host"], secret,
                              allow_test_loopback=options["allow_test_loopback"])
        except (OSError, ValueError):
            raise CommandError("Check webhook destination allowlist and secret file (at least 32 bytes).") from None
        while True:
            metrics.start_component_server()
            close_old_connections()
            attach_existing_ready(only_event_id=only_event_id)
            unqueued = ReadyEvent.objects.filter(delivery__isnull=True)
            if only_event_id is not None:
                unqueued = unqueued.filter(pk=only_event_id)
            for event_id in unqueued.values_list("pk", flat=True)[:100]:
                enqueue_existing(event_id)
            worked = run_once(webhook, only_event_id=only_event_id)
            metrics.tick(True)
            if options["once"]:
                return
            if not worked:
                time.sleep(1)
