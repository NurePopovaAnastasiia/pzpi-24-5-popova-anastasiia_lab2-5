import os

from sqlalchemy.engine import make_url

url = os.environ["TEST_DATABASE_URL"]
if not make_url(url).database.endswith("_test"):
    raise RuntimeError("Потрібна окрема база із суфіксом _test")
os.environ["DATABASE_URL"] = url
os.environ.pop("OLLAMA_MODEL", None)
os.environ.pop("OLLAMA_URL", None)

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.db import engine, session
from app.main import app


@pytest.fixture(scope="session", autouse=True)
def migration():
    cfg = Config("alembic.ini")
    command.upgrade(cfg, "head")
    command.check(cfg)


@pytest.fixture
def client():
    with engine.connect() as conn:
        tx = conn.begin()

        def temporary():
            with Session(
                bind=conn,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            ) as db:
                yield db

        app.dependency_overrides[session] = temporary
        try:
            with TestClient(app) as api:
                api.connection = conn
                yield api
        finally:
            app.dependency_overrides.clear()
            tx.rollback()
