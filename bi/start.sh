#!/bin/sh
set -eu
superset db upgrade
superset fab create-admin --username admin --firstname Barni --lastname Admin \
  --email admin@example.invalid --password "$SUPERSET_ADMIN_PASSWORD" || true
superset init
python /bi/seed.py
exec gunicorn --bind 0.0.0.0:8088 --workers 2 --timeout 120 'superset.app:create_app()'
