"""The ForecastLab API: the track record, the research behind each question, and the owner's question requests.

Everything the site shows is built by the daily run into ``data/`` (scripts/build_track_record.py); the API only
serves those files. The database holds the owner's sessions and the questions he asked.
"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from forecastlab.paths import project_root
from forecastlab.version import __version__
from forecastlab_api.auth import install_auth
from forecastlab_api.auth import router as auth_router
from forecastlab_api.config import settings
from forecastlab_api.question_requests import router as question_requests_router
from forecastlab_api.research_log import question_research
from forecastlab_api.tables import create_tables


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """A local run creates its database; in production the schema changes only in a release."""
    if not settings.cloud:
        create_tables()
    yield


app = FastAPI(title="ForecastLab", version=__version__, lifespan=lifespan)
app.include_router(question_requests_router)
app.include_router(auth_router)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.web_origin, "http://127.0.0.1:3000", "http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
install_auth(app)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "forecastlab-api", "version": __version__}


@app.get("/api/track-record")
def api_track_record() -> dict[str, Any]:
    """Every recorded forecast with its outcome."""
    path = project_root() / "data" / "track_record.json"
    if not path.exists():
        raise HTTPException(404, "No track record has been built yet")
    record: dict[str, Any] = json.loads(path.read_text())
    return record


@app.get("/api/research/{directory}/{question}")
def api_question_research(directory: str, question: str) -> dict[str, Any]:
    """The research and the brief behind one question."""
    found = question_research(project_root() / "data", directory, question)
    if found is None:
        raise HTTPException(404, "No research was saved for this question")
    return found
