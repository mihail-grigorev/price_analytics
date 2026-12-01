import os
from copy import deepcopy
from urllib.parse import urlsplit

from superset.config import TALISMAN_CONFIG as DEFAULT_TALISMAN_CONFIG

SECRET_KEY = os.environ["SUPERSET_SECRET_KEY"]
SQLALCHEMY_DATABASE_URI = "sqlite:////app/superset_home/superset.db"
FEATURE_FLAGS = {"DASHBOARD_NATIVE_FILTERS": True}
ENABLE_PROXY_FIX = False

monitor = os.getenv("MONITOR_ORIGIN", "http://127.0.0.1:18080").rstrip("/")
parsed = urlsplit(monitor)
if parsed.scheme not in {"http", "https"} or not parsed.hostname or (
    parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password
) or any(ch.isspace() or ch in ";'\"" for ch in monitor):
    raise ValueError("MONITOR_ORIGIN must be the exact application origin")
TALISMAN_CONFIG = deepcopy(DEFAULT_TALISMAN_CONFIG)
TALISMAN_CONFIG["frame_options"] = None
TALISMAN_CONFIG["content_security_policy"]["frame-ancestors"] = ["'self'", monitor]
