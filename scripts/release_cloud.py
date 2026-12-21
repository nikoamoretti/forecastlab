"""Release the API and the web app to production: upload, stage, check, promote.

Run by .github/workflows/release.yml. The staged deployments are checked before production moves, so a
release that fails any step leaves the live site as it was. The database is never touched: its two tables
(forecastlab_api/tables.py) do not change in a release.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from scripts.vercel_release import VercelProject

ROOT = Path(__file__).resolve().parents[1]


def release_with_clients(api_client: VercelProject, web_client: VercelProject) -> None:
    try:
        print("Uploading the release files.", flush=True)
        api_bundle = api_client.prepare(ROOT, web=False)
        web_bundle = web_client.prepare(ROOT, web=True)
        api = api_client.stage(ROOT, api_bundle, web=False)
        web = web_client.stage(ROOT, web_bundle, web=True)
        api_client.smoke(api, "/health", 200)
        api_client.smoke(api, "/api/track-record", 401)  # direct API calls, without the web proxy's secret, stay refused
        web_client.smoke(web, "/login", 200)
        web_client.smoke(web, "/api/track-record", 200)  # reads through the web app are public; writes need the owner
        print("Staged checks passed; promoting API and web.", flush=True)
        api_client.promote(api)
        web_client.promote(web)
        print(json.dumps({"released": True, "api": api["url"], "web": web["url"]}), flush=True)
    finally:
        api_client.client.close()
        web_client.client.close()


def main() -> None:
    team = os.environ["VERCEL_ORG_ID"]
    release_with_clients(
        VercelProject(os.environ["FORECASTLAB_API_PROJECT_ID"], os.environ["FORECASTLAB_API_VERCEL_TOKEN"], team),
        VercelProject(os.environ["FORECASTLAB_WEB_PROJECT_ID"], os.environ["FORECASTLAB_WEB_VERCEL_TOKEN"], team))


if __name__ == "__main__":
    main()
