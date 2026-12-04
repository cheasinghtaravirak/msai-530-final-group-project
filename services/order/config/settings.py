import os

from retail_common.settings_base import *  # noqa: F403

INSTALLED_APPS += ["caches", "sales"]  # noqa: F405
EVENT_HANDLER_MODULES = ["caches.handlers"]

CATALOG_URL = os.environ.get("CATALOG_URL", "http://catalog:8000")
# S9. Falls back to the catalog host renamed, because the cloud deployment sets CATALOG_URL and no INVENTORY_URL.
INVENTORY_URL = os.environ.get("INVENTORY_URL") or CATALOG_URL.replace("catalog", "inventory")
