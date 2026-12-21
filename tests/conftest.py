from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker


@pytest.fixture(autouse=True)
def _clear_live_macro_cache() -> Generator[None, None, None]:
    """The process-wide live monthly macro cache must never carry data between tests."""
    from forecastlab.macro import LIVE_MONTHLY_CACHE

    LIVE_MONTHLY_CACHE.clear()
    yield
    LIVE_MONTHLY_CACHE.clear()


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[TestClient, None, None]:
    """The API on an empty database in ``tmp_path``."""
    from forecastlab_api import db as db_module
    from forecastlab_api import main as main_mod
    from forecastlab_api.db import Base, configure_sqlite_engine, get_db

    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}", future=True, connect_args={"check_same_thread": False, "timeout": 30})
    configure_sqlite_engine(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(db_module, "SessionLocal", SessionLocal)
    monkeypatch.setattr("forecastlab_api.tables.engine", engine)

    def override() -> Generator[Session, None, None]:
        with SessionLocal() as session:
            yield session
            session.commit()

    main_mod.app.dependency_overrides[get_db] = override
    with TestClient(main_mod.app) as test_client:
        yield test_client
    main_mod.app.dependency_overrides.clear()
