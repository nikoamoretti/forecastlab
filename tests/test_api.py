from __future__ import annotations

import json

from forecastlab.version import __version__


def test_health_names_the_service_and_version(client) -> None:
    assert client.get("/health").json() == {"status": "ok", "service": "forecastlab-api", "version": __version__}


def test_the_track_record_is_served_from_the_built_file(client, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("forecastlab_api.main.project_root", lambda: tmp_path)
    assert client.get("/api/track-record").status_code == 404
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "track_record.json").write_text(json.dumps({"version": "track_record_v2", "questions": []}))
    assert client.get("/api/track-record").json() == {"version": "track_record_v2", "questions": []}


def test_research_for_an_unknown_question_is_not_found(client, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("forecastlab_api.main.project_root", lambda: tmp_path)
    assert client.get("/api/research/prospective_markets_20261221/nope").status_code == 404


def test_the_api_serves_only_the_live_routes(client) -> None:
    paths = set(client.get("/openapi.json").json()["paths"])
    assert paths == {"/health", "/api/track-record", "/api/research/{directory}/{question}", "/api/question-requests",
                     "/api/question-requests/{request_id}", "/api/question-requests/{request_id}/answered",
                     "/api/auth/github", "/api/auth/github/callback", "/api/auth/code", "/api/auth/session",
                     "/api/auth/logout"}
