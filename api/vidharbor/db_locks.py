"""Acquire the existing row locks without granting the caller table writes."""
from django.db import connection

from .models import Job, Video


def _lock_and_get(model, statement, pk):
    if not connection.in_atomic_block:
        raise RuntimeError("The row lock must be acquired inside a transaction")
    with connection.cursor() as cursor:
        cursor.execute(statement, [pk])
        if not cursor.fetchone()[0]:
            raise model.DoesNotExist
    return model.objects.get(pk=pk)


def lock_job(pk):
    return _lock_and_get(Job, "SELECT vh_internal.lock_job(%s)", pk)


def lock_video(pk):
    return _lock_and_get(Video, "SELECT vh_internal.lock_video(%s)", pk)
