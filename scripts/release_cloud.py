"""Reviewed release entry point. A step that fails after the pause leaves dispatch paused.

Run only after CI passes, with the owner's approval of the exact release commit.
Database and Blob credentials are read into memory without logging their values.
No migrations run inside request handlers or application startup.
A release whose migration files are the ones production already runs opens no database:
it needs no database credential, takes no snapshot and applies nothing.
"""
from __future__ import annotations

import gzip
import json
import os
import subprocess
import time
from pathlib import Path

import httpx
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

from scripts.vercel_release import VercelProject

ROOT = Path(__file__).resolve().parents[1]


def request(path, *, method="POST"):
    response = httpx.request(method, os.environ["FORECASTLAB_RELEASE_API"] + path,
        headers={"authorization": "Bearer " + os.environ["FORECASTLAB_RELEASE_SECRET"]}, timeout=40)
    if response.status_code != 200:
        raise RuntimeError(f"release_endpoint_failed:{path}:{response.status_code}")
    return response.json()


def configure_release_environment(values):
    # Vercel exports sensitive provider settings as [SENSITIVE]. A release
    # needs only the integration's database and Blob credentials; importing
    # every value would feed redacted booleans/numbers into application config.
    for key in ("DATABASE_URL_UNPOOLED", "BLOB_READ_WRITE_TOKEN"):
        if not values.get(key) or values[key] == "[SENSITIVE]":
            raise RuntimeError("release_credential_unavailable:" + key)
    url = make_url(values["DATABASE_URL_UNPOOLED"]).set(drivername="postgresql+psycopg")
    os.environ.update({
        "FORECASTLAB_ENV": "production", "FORECASTLAB_ALLOW_LOCAL_FIXTURES": "false",
        "FORECASTLAB_EMBEDDED_WORKER": "false", "FORECASTLAB_BLOB_TOKEN": values["BLOB_READ_WRITE_TOKEN"],
        "FORECASTLAB_DATABASE_URL": url.render_as_string(hide_password=False),
    })
    return url


def schema_files(files):
    """The migration files among {path: SHA-1}: what decides whether a release changes the database."""
    return {path: digest for path, digest in files.items() if path == "alembic.ini" or path.startswith("alembic/")}


def database_for_release(api_client, api_bundle):
    """The database URL for the snapshot and the migrations, or None when this release changes no migration.

    Runs before dispatch is paused, so a credential the release cannot read never leaves dispatch paused.
    On 2026-12-10 the database variables were added again as sensitive ones, which Vercel never returns,
    and the next release (2026-12-12) failed after the pause although it only carried new data files.
    Without a readable credential the release goes on only if its migration files are, digest for digest,
    the ones the live production deployment was built from: then there is nothing to back up before and
    nothing to apply. A release that adds or changes a migration still stops here.
    """
    try:
        return configure_release_environment(api_client.environment())
    except RuntimeError as unreadable:
        if not str(unreadable).startswith("release_credential_unavailable:"):
            raise
        ours = schema_files({entry["file"]: entry["sha"] for entry in api_bundle["files"]})
        if not ours or ours != schema_files(api_client.production_files()):
            raise
        print(json.dumps({"database": "not opened", "reason": str(unreadable),
            "schema": "same migration files as production: no snapshot, no migration"}), flush=True)
        return None


def migrate_database(url):
    """Snapshot the database, check the snapshot reads back, apply the migrations and check the pause held."""
    # pg_dump captures the OLD schema before importing the new application's
    # metadata, so a migration adding tables cannot break the backup.
    pg_env = {**os.environ, "PGHOST": url.host or "", "PGPORT": str(url.port or 5432),
        "PGUSER": url.username or "", "PGPASSWORD": url.password or "", "PGDATABASE": url.database or "", "PGSSLMODE": "require"}
    dumped = subprocess.run(["pg_dump", "--no-owner", "--no-privileges"], env=pg_env, capture_output=True)
    if dumped.returncode:
        raise RuntimeError("pre_release_snapshot_failed")
    from forecastlab_api.artifact_store import get_bytes, put_bytes
    from forecastlab_api.migrate import apply_migrations
    archive = put_bytes(gzip.compress(dumped.stdout), prefix="release-backups", content_type="application/gzip")
    if gzip.decompress(get_bytes(archive)) != dumped.stdout:
        raise RuntimeError("pre_release_backup_verification_failed")
    print("Private snapshot verified; applying additive migrations.", flush=True)
    apply_migrations(url.render_as_string(hide_password=False))
    engine = create_engine(url)
    from sqlalchemy import text
    with engine.connect() as connection:
        if connection.execute(text("SELECT enabled FROM autopilot_state WHERE id='personal'")).scalar():
            raise RuntimeError("release_pause_lost")
    engine.dispose()


def release_with_clients(api_client, web_client, control_request=request):
    """Keep the backup, migration and staged-promotion path identical for both runners."""
    try:
        # Reading and uploading the committed files changes nothing in production, so a bundle that is
        # too large or an upload Vercel refuses stops the release before dispatch is paused.
        print("Uploading the release files.", flush=True)
        api_bundle = api_client.prepare(ROOT, web=False)
        web_bundle = web_client.prepare(ROOT, web=True)
        url = database_for_release(api_client, api_bundle)
        print("Pausing dispatch and draining active work.", flush=True)
        deadline = time.monotonic() + 720
        while not control_request("/internal/release/pause")["drained"]:
            if time.monotonic() >= deadline:
                raise RuntimeError("release_drain_timeout")
            time.sleep(15)
        if url is not None:
            migrate_database(url)
        api = api_client.stage(ROOT, api_bundle, web=False)
        web = web_client.stage(ROOT, web_bundle, web=True)
        api_client.smoke(api, "/health", 200)
        api_client.smoke(api, "/api/settings", 401)  # direct API calls, without the web proxy's secret, stay refused
        web_client.smoke(web, "/login", 200)
        web_client.smoke(web, "/api/settings", 200)  # reads through the web app are public (PR #81); writes need the owner
        print("Staged checks passed; promoting API and web.", flush=True)
        api_client.promote(api)
        web_client.promote(web)
        result = control_request("/internal/release/complete")
        print(json.dumps({"released": True, "api": api["url"], "web": web["url"], **result}), flush=True)
    finally:
        api_client.client.close()
        web_client.client.close()


def main():
    if not os.environ.get("FORECASTLAB_RELEASE_SECRET"):
        raise RuntimeError("release_secret_required")
    api_client = VercelProject(os.environ["FORECASTLAB_API_PROJECT_ID"], os.environ["FORECASTLAB_API_VERCEL_TOKEN"], os.environ["VERCEL_ORG_ID"])
    web_client = VercelProject(os.environ["FORECASTLAB_WEB_PROJECT_ID"], os.environ["FORECASTLAB_WEB_VERCEL_TOKEN"], os.environ["VERCEL_ORG_ID"])
    release_with_clients(api_client, web_client)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(json.dumps({"released": False, "dispatch": "left paused if pause succeeded", "category": type(exc).__name__,
            "reason": str(exc) if isinstance(exc, RuntimeError) else "Review release diagnostics without exposing secrets"}))
        raise SystemExit(1) from None
