#!/usr/bin/env bash
# Local dev/test database bootstrap. Run as a Postgres superuser, e.g.:
#   sudo -u postgres scripts/dev_db.sh
# Creates the owner + runtime roles with the throwaway password "dev" and the
# databases formaly_dev and formaly_test. Never use this outside local dev.
set -euo pipefail
psql -v ON_ERROR_STOP=1 <<'SQL'
DO $$
DECLARE r text;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'formaly_owner') THEN
    CREATE ROLE formaly_owner LOGIN PASSWORD 'dev';
  END IF;
  FOREACH r IN ARRAY ARRAY['formaly_app', 'formaly_import', 'formaly_reid', 'formaly_dlp'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('CREATE ROLE %I', r);
    END IF;
    EXECUTE format('ALTER ROLE %I LOGIN PASSWORD ''dev''', r);
  END LOOP;
END $$;
SQL
for db in formaly_dev formaly_test; do
  psql -Atc "SELECT 1 FROM pg_database WHERE datname='$db'" | grep -q 1 \
    || psql -v ON_ERROR_STOP=1 -c "CREATE DATABASE $db OWNER formaly_owner"
done
