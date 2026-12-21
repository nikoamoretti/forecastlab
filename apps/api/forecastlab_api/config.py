"""Settings, read from FORECASTLAB_* environment variables (and a local .env file)."""
from __future__ import annotations

import os

from pydantic_settings import BaseSettings, SettingsConfigDict

from forecastlab.paths import project_root

ROOT = project_root()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(ROOT / ".env"), env_prefix="FORECASTLAB_", extra="ignore")

    env: str = "local"
    web_origin: str = "http://127.0.0.1:3000"
    database_url: str = f"sqlite:///{ROOT / 'data' / 'forecastlab.db'}"
    # The owner's sign-in: GitHub OAuth, the cookie signing key, and the secret the web proxy sends with every call.
    github_client_id: str | None = None
    github_client_secret: str | None = None
    owner_github_id: str | None = None
    session_secret: str | None = None
    internal_secret: str | None = None

    @property
    def cloud(self) -> bool:
        return self.env != "local" or bool(os.environ.get("VERCEL"))


settings = Settings()
if settings.cloud and os.environ.get("DATABASE_URL") and not os.environ.get("FORECASTLAB_DATABASE_URL"):
    # Vercel's Postgres integration provides DATABASE_URL; SQLAlchemy needs the driver named in it.
    settings.database_url = os.environ["DATABASE_URL"].replace("postgres://", "postgresql+psycopg://", 1).replace("postgresql://", "postgresql+psycopg://", 1)
