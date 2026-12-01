import os

SECRET_KEY = os.environ["SUPERSET_SECRET_KEY"]
SQLALCHEMY_DATABASE_URI = "sqlite:////app/superset_home/superset.db"
FEATURE_FLAGS = {"DASHBOARD_NATIVE_FILTERS": True}
ENABLE_PROXY_FIX = False
