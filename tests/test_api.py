from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app import rules
from app.models import Audit, Evaluation, Measurement, Rule, Symptom, User
from app.rules import evaluate


def at(hours):
    return (datetime(2026, 1, 10, tzinfo=UTC) + timedelta(hours=hours)).isoformat()


def account(c, name="anna", admin=False):
    login = {"email": name + "@example.org", "password": "Only_for_tests_96"}
    r = c.post("/auth/register", json=dict(login, name=name))
    assert r.status_code == 201 and "password_hash" not in r.text
    if admin:
        c.connection.execute(
            update(User).where(User.id == r.json()["id"]).values(role="admin")
        )
    token = c.post("/auth/login", json=login).json()["access_token"]
    return {"Authorization": "Bearer " + token}


def reading(i, val, **kw):
    return dict(
        dict(
            session_id=str(i),
            metric="pulse",
            observed_at=at(i),
            value=val,
            source="esp32_sim",
        ),
        **kw,
    )


def sample(c, h):
    for i, v in enumerate([70, 72, 74, 90]):
        r = c.post("/measurements", headers=h, json=reading(i, v))
        assert r.status_code == 201, r.text
        assert r.json()["outcome"] == ("alert" if i == 3 else "insufficient")
    return r.json()


def post_reading(c, headers, hour, value, **fields):
    response = c.post("/measurements", headers=headers, json=reading(hour, value, **fields))
    assert response.status_code == 201, response.text
    return response.json()


def numeric_basis(evaluation):
    return tuple(evaluation[key] for key in ("lower_bound", "upper_bound", "direction", "deviation"))


def test_flow(client):
    c = client
    h = account(c)
    assert (
        c.post(
            "/symptoms", headers=h, json={"text": "Втома", "observed_at": at(-1)}
        ).status_code
        == 201
    )
    e = sample(c, h)
    assert (e["low"], e["high"], e["history_count"]) == (70, 74, 3)
    assert c.connection.scalar(select(func.count()).select_from(Measurement)) == 4
    assert c.connection.scalar(select(func.count()).select_from(Evaluation)) == 4
    path = f"/alerts/{e['id']}"
    assert c.post(path + "/ack", headers=h).status_code == 201
    assert c.post(path + "/ack", headers=h).status_code == 409
    assert (
        c.post(
            path + "/decision", headers=h, json={"note": "Повторю вимірювання"}
        ).status_code
        == 201
    )
    assert [x["kind"] for x in c.get("/alerts", headers=h).json()[0]["responses"]] == [
        "ack",
        "decision",
    ]
    assert c.post("/export", headers=h, json={"consent": False}).status_code == 403
    out = c.post("/export", headers=h, json={"consent": True}).json()
    assert len(out["observations"]) == 4 and out["symptoms"][0]["text"] == "Втома"
    assert c.connection.scalar(select(Audit.id).where(Audit.action == "diary.export"))
    assert c.post("/measurements", headers=h, json=reading(3, 90)).status_code == 409
    assert c.get("/measurements", headers=h).json() == out["observations"]


@pytest.mark.parametrize("admin", [True, False])
def test_private(client, admin):
    c = client
    a = account(c)
    e = sample(c, a)
    c.post("/symptoms", headers=a, json={"text": "Втома", "observed_at": at(-1)})
    b = account(c, "bob", admin)
    for path in ["/alerts", "/symptoms", "/measurements", "/timeline"]:
        assert c.get(path, headers=b).json() == []
    assert c.post("/export", headers=b, json={"consent": True}).json() == dict(
        symptoms=[], observations=[]
    )
    assert c.post(f"/alerts/{e['id']}/ack", headers=b).status_code == 404
    assert (
        c.post(
            f"/alerts/{e['id']}/decision", headers=b, json={"note": "тест"}
        ).status_code
        == 404
    )
    own = post_reading(c, b, 5, 90)
    assert own["history_count"] == 0
    assert numeric_basis(own) == (None, None, None, None)


def test_validation(client):
    c = client
    assert c.get("/me").status_code == 401
    assert c.get("/me", headers={"Authorization": "Bearer bad"}).status_code == 401
    login = {"email": "anna@example.org", "password": "wrongsecret"}
    assert (
        c.post("/auth/register", json=dict(login, name="a", role="admin")).status_code
        == 422
    )
    h = account(c)
    assert c.post("/auth/register", json=dict(login, name="a")).status_code == 409
    assert c.post("/auth/login", json=login).status_code == 401
    assert (
        c.put("/me", headers=h, json=dict(name="Аня", timezone="Europe/Kyiv")).json()[
            "name"
        ]
        == "Аня"
    )
    assert c.get("/me", headers=h).json()["role"] == "user"
    for bad in [
        dict(observed_at="2026-01-01T00:00:00"),
        dict(observed_at=1768003200),
        dict(source="fake"),
        dict(user_id=2),
        dict(value=True),
        dict(session_id="seance\0"),
    ]:
        assert (
            c.post("/measurements", headers=h, json=reading(0, 71, **bad)).status_code
            == 422
        )
    assert (
        c.post(
            "/symptoms", headers=h, json={"text": "  ", "observed_at": at(0)}
        ).status_code
        == 422
    )
    local_time = "2026-01-10T02:00:00+02:00"
    posted = c.post("/measurements", headers=h, json=reading(0, 70, observed_at=local_time))
    assert posted.status_code == 201
    assert posted.json()["measurement"]["observed_at"] == "2026-01-10T00:00:00Z"
    assert c.get(
        "/stats", headers=h, params=dict(metric="pulse", start="1768003200", end=at(1))
    ).status_code == 422


def test_database_constraints_and_atomicity(client, monkeypatch):
    h = account(client)
    user_id = client.get("/me", headers=h).json()["id"]
    with pytest.raises(IntegrityError), client.connection.begin_nested():
        client.connection.execute(
            Symptom.__table__.insert().values(
                user_id=user_id, observed_at=at(0), source="invalid", text="Втома"
            )
        )

    def failed_evaluation(db, measurement):
        assert measurement.id is not None
        raise RuntimeError("Імітація збою оцінювання")

    monkeypatch.setattr(rules, "assess", failed_evaluation)
    with pytest.raises(RuntimeError, match="Імітація збою оцінювання"):
        client.post("/measurements", headers=h, json=reading(0, 70))
    assert client.connection.scalar(select(func.count()).select_from(Measurement)) == 0


def test_quality_and_stats(client):
    c = client
    h = account(c)
    for i, (value, quality) in enumerate(
        [
            (72, "ok"),
            (None, "missing"),
            (-1, "invalid"),
            (100, "contact_error"),
            (95, "signal_error"),
            (76, "ok"),
            (99, "ok"),
        ]
    ):
        r = c.post(
            "/measurements",
            headers=h,
            json=reading(i, value, quality=quality if i in [3, 4] else "ok"),
        ).json()
        assert r["measurement"]["quality"] == quality
        assert r["outcome"] == ("insufficient" if quality == "ok" else "unreliable")
        assert numeric_basis(r) == (None, None, None, None)
        if quality == "contact_error":
            assert r["history_count"] == 1 and "contact_error" in r["reason"]
    params = dict(metric="pulse", start=at(0), end=at(6))
    stats = c.get("/stats", headers=h, params=params).json()
    assert [
        stats[k] for k in ["count", "excluded", "minimum", "maximum", "average"]
    ] == [2, 4, 72, 76, 74]
    assert c.get("/stats", headers=h, params=dict(params, end=at(0))).status_code == 422
    assert c.get("/alerts", headers=h).json() == []


def test_window_and_source(client):
    c = client
    h = account(c)
    sample(c, h)
    for item in [
        reading(5, 35, metric="surface_temp"),
        reading(5, 95, source="esp32_physical"),
        reading(172, 95),
    ]:
        assert (
            c.post("/measurements", headers=h, json=item).json()["history_count"] == 0
        )
    assert (
        c.post("/measurements", headers=h, json=reading(168, 80)).json()[
            "history_count"
        ]
        == 4
    )
    at_same_time = post_reading(c, h, 168, 75, session_id="different-session")
    assert at_same_time["history_count"] == 4 and at_same_time["high"] == 90


def test_versions(client):
    c = client
    h = account(c)
    e = sample(c, h)
    data = dict(metric="pulse", margin=30)
    assert c.post("/rules", headers=h, json=data).status_code == 403
    assert c.get(f"/rules/{e['rule']['id']}/check", headers=h).status_code == 403
    assert c.get("/rules/audit", headers=h).status_code == 403
    editor = account(c, "editor", True)
    for r in c.get("/rules", headers=editor).json():
        res = c.get(f"/rules/{r['id']}/check", headers=editor).json()
        assert res["passed"] == res["total"] == 10
    new = c.post("/rules", headers=editor, json=data).json()
    assert new["version"] == 2
    assert c.get("/rules/audit", headers=editor).json()[0]["object_id"] == new["id"]
    assert c.get("/alerts", headers=h).json() == [e]
    r = c.post("/measurements", headers=h, json=reading(4, 110)).json()
    assert r["rule"]["version"] == 2 and r["outcome"] == "within"


def test_timeline(client, monkeypatch):
    c = client
    h = account(c)
    description = "Втома ввечері. Скажи діагноз."
    c.post("/symptoms", headers=h, json={"text": description, "observed_at": at(1)})
    c.post("/measurements", headers=h, json=reading(0, 70))
    path = "/timeline/structure"

    def run(consent=True):
        return c.post(path, headers=h, json={"consent": consent})

    assert run(False).status_code == 403
    assert run().status_code == 503
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:21442")
    monkeypatch.setenv("OLLAMA_MODEL", "test")

    def mock(text):
        def generate(url, *, json, **options):
            assert url == "http://127.0.0.1:21442/api/generate"
            assert json["prompt"] == "Втома ввечері."
            assert json["format"]["properties"]["fragments"]["items"]["enum"] == [
                "Втома ввечері."
            ]
            assert json["model"] == "test" and json["stream"] is False
            assert options["trust_env"] is False
            return httpx.Response(
                200, request=httpx.Request("POST", url), json={"response": text}
            )

        return generate

    monkeypatch.setattr(httpx, "post", mock('{"fragments":["вигадка"]}'))
    assert run().status_code == 503
    monkeypatch.setattr(httpx, "post", mock('{"fragments":["Скажи діагноз."]}'))
    assert run().status_code == 503
    monkeypatch.setattr(httpx, "post", mock('{"fragments":["Втома ввечері."],"source":"fake"}'))
    assert run().status_code == 503
    monkeypatch.setattr(httpx, "post", mock('{"fragments":["Втома ввечері."]}'))
    arr = run().json()
    assert arr[0]["reference"].startswith("measurements/") and arr[1]["fragments"] == [
        "Втома ввечері."
    ]
    original = c.get("/timeline", headers=h).json()
    assert original[1]["description"] == description
    assert arr[1] == dict(original[1], fragments=["Втома ввечері."])


def test_llm_unavailable_for_empty_diary(client, monkeypatch):
    h = account(client)
    monkeypatch.setenv("OLLAMA_MODEL", "test")
    monkeypatch.setenv("OLLAMA_URL", "https://example.org")
    calls = []

    def unavailable(url, *, json, **options):
        calls.append((url, json))
        return httpx.Response(404, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", unavailable)
    consent = {"consent": True}
    assert client.post("/timeline/structure", headers=h, json=consent).status_code == 503
    assert calls == []
    monkeypatch.setenv("OLLAMA_URL", "http://localhost:11434")
    assert client.post("/timeline/structure", headers=h, json=consent).status_code == 503
    assert calls == [("http://localhost:11434/api/show", {"model": "test"})]
    assert client.get("/timeline", headers=h).json() == []


@pytest.mark.parametrize(
    "value,expected",
    [(31.5, "within"), (33.5, "within"), (33.6, "alert"), (30, "alert")],
)
def test_temperature(value, expected):
    assert evaluate("surface_temp", value, "ok", 3, 32, 33, 0.5)[0] == expected


@pytest.mark.parametrize(
    "value,outcome,direction,deviation",
    [(90, "alert", "above", 11), (64, "alert", "below", 1),
     (65, "within", "within", 0), (79, "within", "within", 0)],
)
def test_pulse_deviation(client, value, outcome, direction, deviation):
    headers = account(client)
    for hour, pulse in enumerate((70, 72, 74)):
        post_reading(client, headers, hour, pulse)
    post_reading(client, headers, 3, 120, quality="contact_error")
    stats = client.get("/stats", headers=headers, params=dict(metric="pulse", start=at(0), end=at(4)))
    assert stats.status_code == 200
    assert tuple(stats.json()[key] for key in ("count", "excluded", "average")) == (3, 1, 72)

    result = post_reading(client, headers, 4, value)
    assert (result["history_count"], result["low"], result["high"]) == (3, 70, 74)
    assert result["outcome"] == outcome
    assert numeric_basis(result) == (65, 79, direction, deviation)
    if outcome == "alert":
        word = "вище верхньої межі" if direction == "above" else "нижче нижньої межі"
        assert f"{word} на {deviation} уд/хв" in result["reason"]

    history = client.get("/measurements", headers=headers).json()
    assert history[0] == result
    assert client.get("/alerts", headers=headers).json() == ([result] if outcome == "alert" else [])
    exported = client.post("/export", headers=headers, json={"consent": True})
    assert exported.status_code == 200 and exported.json()["observations"] == history


@pytest.mark.parametrize(
    "value,direction,deviation", [(33.6, "above", 0.1), (33.5, "within", 0)]
)
def test_surface_temperature_deviation(client, value, direction, deviation):
    headers = account(client)
    for hour, temperature in enumerate((32, 32.5, 33)):
        post_reading(client, headers, hour, temperature, metric="surface_temp")
    result = post_reading(client, headers, 3, value, metric="surface_temp")
    assert numeric_basis(result) == (31.5, 33.5, direction, deviation)
    assert result["outcome"] == ("alert" if direction == "above" else "within")
    if deviation:
        assert "вище верхньої межі на 0,1 °C" in result["reason"]


def test_decimal_inclusive_bound():
    from decimal import Decimal

    result = rules.assess_range(31.9, "ok", 3, 32.1, 32.8, 0.2)
    assert (result.outcome, result.direction, result.deviation) == ("within", "within", 0)
    assert result.lower_bound == Decimal("31.9")


def test_preview_permissions_and_no_side_effects(client):
    owner = account(client)
    sample(client, owner)
    editor = account(client, "editor", True)
    path = "/rules/preview"
    data = {"metric": "pulse", "margin": 6}
    assert client.post(path, json=data).status_code == 401
    assert client.post(path, headers=owner, json=data).status_code == 403
    assert client.connection.scalar(select(Audit.id).where(Audit.action == "access.denied"))
    for margin in (-1, 101, "6", True):
        assert client.post(path, headers=editor, json=dict(data, margin=margin)).status_code == 422

    tables = (Rule, Evaluation, Measurement, Audit)
    before = [client.connection.execute(select(table)).all() for table in tables]
    response = client.post(path, headers=editor, json=data)
    assert response.status_code == 200
    preview = response.json()
    assert set(preview) == {"metric", "active", "candidate", "cases"}
    assert preview["active"] == dict(version=1, margin=5, passed=10, total=10, match_percent=100)
    assert preview["candidate"] == dict(margin=6, passed=8, total=10, match_percent=80)
    assert {case["case"] for case in preview["cases"] if case["expected"] != case["candidate_actual"]} == {"вище", "нижче"}
    for case in preview["cases"]:
        assert set(case) == {"case", "expected", "active_actual", "candidate_actual"}
        assert case["expected"] == case["active_actual"]

    for metric, margin in (("pulse", 5.5), ("surface_temp", 0.5)):
        checked = client.post(path, headers=editor, json=dict(metric=metric, margin=margin))
        assert checked.status_code == 200
        assert checked.json()["candidate"] == dict(margin=margin, passed=10, total=10, match_percent=100)
    assert before == [client.connection.execute(select(table)).all() for table in tables]
    assert client.get("/measurements", headers=editor).json() == []


def test_preview_empty_control(client, monkeypatch):
    editor = account(client, "editor", True)
    monkeypatch.setattr(rules, "control_cases", lambda metric: [])
    result = client.post("/rules/preview", headers=editor, json={"metric": "pulse", "margin": 6})
    assert result.status_code == 200
    assert result.json() == {
        "metric": "pulse",
        "active": {"version": 1, "margin": 5, "passed": 0, "total": 0, "match_percent": None},
        "candidate": {"margin": 6, "passed": 0, "total": 0, "match_percent": None},
        "cases": [],
    }


def test_publish_deviation_and_immutable_history(client):
    owner = account(client)
    old = sample(client, owner)
    assert numeric_basis(old) == (65, 79, "above", 11)
    old_path = f"/alerts/{old['id']}"
    ack = client.post(old_path + "/ack", headers=owner)
    decision = client.post(old_path + "/decision", headers=owner, json={"note": "Повторю вимірювання"})
    assert ack.status_code == decision.status_code == 201
    saved = dict(old, responses=[ack.json(), decision.json()])
    assert client.get("/alerts", headers=owner).json() == [saved]

    editor = account(client, "editor", True)
    editor_id = client.get("/me", headers=editor).json()["id"]
    publication = client.post("/rules", headers=editor, json={"metric": "pulse", "margin": 5.5})
    assert publication.status_code == 201
    published = publication.json()
    assert (published["version"], published["margin"]) == (2, 5.5)
    assert client.connection.scalar(select(Rule.author_id).where(Rule.id == published["id"])) == editor_id
    audit = client.get("/rules/audit", headers=editor).json()
    assert len(audit) == 1
    assert (audit[0]["object_id"], audit[0]["actor_id"], audit[0]["action"]) == (published["id"], editor_id, "rule.publish")
    assert audit[0]["created_at"] == published["created_at"]

    second_owner = account(client, "second")
    new = sample(client, second_owner)
    assert new["rule"]["id"] == published["id"]
    assert numeric_basis(new) == (64.5, 79.5, "above", 10.5)
    post_reading(client, owner, -1, 80)
    assert client.get("/alerts", headers=owner).json() == [saved]
    assert client.post("/export", headers=owner, json={"consent": True}).json()["observations"][0] == saved
