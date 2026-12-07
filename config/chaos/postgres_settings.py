"""Route Django database traffic through the isolated lab's PostgreSQL proxy."""

from copy import deepcopy

from .settings import *  # noqa: F403
from .settings import DATABASES as DIRECT_DATABASES

if DIRECT_DATABASES["default"]["NAME"] != "vidharbor_chaos":
    raise ValueError("The chaos settings require the dedicated vidharbor_chaos database.")

DATABASES = deepcopy(DIRECT_DATABASES)
DATABASES["default"]["HOST"] = "toxiproxy"
