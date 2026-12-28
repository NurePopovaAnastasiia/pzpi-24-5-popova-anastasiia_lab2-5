import io
import json

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.admin import change_account, settings_export, settings_import
from app.db import session
from app.main import app
from app.models import Audit


def test_readiness_and_web(client):
    assert client.get("/health").json() == {"status": "ok"}
    page = client.get("/")
    assert page.status_code == 200
    assert "Щоденник самоспостереження" in page.text
    assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
    for asset in ("app.js", "text.js", "style.css"):
        assert client.get(f"/assets/{asset}").status_code == 200

    class Unavailable:
        def execute(self, statement):
            raise OperationalError(None, None, Exception())

    previous_session = app.dependency_overrides[session]
    app.dependency_overrides[session] = Unavailable
    try:
        assert client.get("/health").status_code == 503
    finally:
        app.dependency_overrides[session] = previous_session


def test_account_suspension_and_reactivation(client):
    credentials = {"email": "suspension@example.org", "password": "synthetic-only"}
    assert client.post("/auth/register", json=dict(credentials, name="Тест")).status_code == 201
    original = client.post("/auth/login", json=credentials).json()["access_token"]
    headers = {"Authorization": "Bearer " + original}
    with Session(client.connection) as db, db.begin():
        change_account(db, credentials["email"], "disable")
    assert client.get("/me", headers=headers).status_code == 401
    assert client.post("/auth/login", json=credentials).status_code == 401
    with Session(client.connection) as db, db.begin():
        change_account(db, credentials["email"], "enable")
    assert client.get("/me", headers=headers).status_code == 401
    token = client.post("/auth/login", json=credentials).json()["access_token"]
    assert client.get("/me", headers={"Authorization": "Bearer " + token}).status_code == 200
    with Session(client.connection) as db:
        events = db.scalars(select(Audit).where(Audit.action.startswith("account.")).order_by(Audit.id))
        assert [event.action for event in events] == ["account.disable", "account.enable"]


def test_settings_round_trip_and_validation(client):
    with Session(client.connection) as db, db.begin():
        original = io.StringIO()
        settings_export(db, original)
        assert json.loads(original.getvalue()) == {
            "format": 1, "margins": {"pulse": 5, "surface_temp": 0.5},
        }
        with pytest.raises(SystemExit):
            settings_import(db, io.StringIO('{"format":1,"margins":{"pulse":6,"surface_temp":-1}}'))
        assert db.scalars(select(Audit).where(Audit.action == "rule.publish")).all() == []
        settings_import(db, io.StringIO('{"format":1,"margins":{"pulse":5.5,"surface_temp":0.5}}'))
        result = io.StringIO()
        settings_export(db, result)
        assert json.loads(result.getvalue())["margins"] == {"pulse": 5.5, "surface_temp": 0.5}
        assert len(db.scalars(select(Audit).where(Audit.action == "rule.publish")).all()) == 2
        assert db.scalar(select(Audit).where(Audit.action == "settings.import"))
