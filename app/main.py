from pathlib import Path

from argon2.exceptions import VerifyMismatchError
from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from . import diary, llm, rules, texts
from . import schemas as s
from .db import DB
from .models import Audit, Evaluation, Measurement, ResponseEvent, Rule, Symptom, User
from .security import Admin, Me, hasher, issue

app = FastAPI(
    title=texts.TITLE,
    version="1.1.0",
    description=texts.DESCRIPTION,
)
AUTH = texts.AUTH
DATA = texts.DIARY
ALERTS = texts.ALERTS
ADMIN = texts.RULES
WEB = Path(__file__).resolve().parent.parent / "web"
app.mount("/assets", StaticFiles(directory=WEB, check_dir=False), name="web")


@app.get("/", include_in_schema=False)
def web_client():
    return FileResponse(
        WEB / "index.html",
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
            "Referrer-Policy": "no-referrer",
        },
    )


@app.get("/health", include_in_schema=False)
def readiness(db: DB):
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError:
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ok"}


@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    return JSONResponse(
        status_code=422,
        content={
            "detail": texts.INVALID_INPUT,
            "fields": [list(e["loc"]) for e in exc.errors()],
        },
    )


def save(db):
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, texts.CONFLICT)


@app.post(
    "/auth/register",
    response_model=s.Account,
    status_code=201,
    tags=[AUTH],
    summary=texts.REGISTER,
)
def register(data: s.Registration, db: DB):
    user = User(
        email=data.email.lower(),
        name=data.name,
        timezone=data.timezone,
        password_hash=hasher.hash(data.password.get_secret_value()),
    )
    db.add(user)
    save(db)
    return user


@app.post(
    "/auth/login", response_model=s.Token, tags=[AUTH], summary=texts.LOGIN
)
def login(data: s.Credentials, db: DB):
    user = db.scalar(select(User).where(User.email == data.email.lower()))
    try:
        if user and user.active:
            hasher.verify(user.password_hash, data.password.get_secret_value())
        else:
            user = None
    except VerifyMismatchError:
        user = None
    if user is None:
        db.add(Audit(action="login.failed"))
        db.commit()
        raise HTTPException(401, texts.LOGIN_FAILED)
    db.add(Audit(actor_id=user.id, action="login.ok"))
    db.commit()
    return dict(access_token=issue(user))


@app.get(
    "/me", response_model=s.Account, tags=[AUTH], summary=texts.PROFILE
)
def profile(user: Me):
    return user


@app.put(
    "/me", response_model=s.Account, tags=[AUTH], summary=texts.UPDATE_PROFILE
)
def update(data: s.Profile, db: DB, user: Me):
    user.name, user.timezone = data.name, data.timezone
    db.add(Audit(actor_id=user.id, action="profile.update"))
    save(db)
    return user


@app.post(
    "/symptoms",
    response_model=s.EntryOut,
    status_code=201,
    tags=[DATA],
    summary=texts.ADD_ENTRY,
)
def add_entry(data: s.Entry, db: DB, user: Me):
    row = Symptom(user_id=user.id, **data.model_dump())
    db.add(row)
    save(db)
    return row


@app.get(
    "/symptoms",
    response_model=list[s.EntryOut],
    tags=[DATA],
    summary=texts.ENTRIES,
)
def symptoms(db: DB, user: Me):
    return diary.entries(db, user.id)


@app.post(
    "/measurements",
    response_model=s.EvaluationOut,
    status_code=201,
    tags=[DATA],
    summary=texts.MEASURE,
    description=texts.MEASURE_DESCRIPTION,
)
def measure(data: s.Reading, db: DB, user: Me):
    db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    m = Measurement(user_id=user.id, **data.model_dump())
    m.quality = rules.quality(m.metric, m.value, m.quality)
    db.add(m)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, texts.DUPLICATE_MEASUREMENT)
    e, rule = rules.assess(db, m)
    save(db)
    return diary.result(e, m, rule, [])


@app.get(
    "/measurements",
    response_model=list[s.EvaluationOut],
    tags=[DATA],
    summary=texts.MEASUREMENTS,
)
def history(db: DB, user: Me):
    return diary.observations(db, user.id)


@app.get(
    "/stats",
    response_model=s.Stats,
    tags=[DATA],
    summary=texts.STATS,
)
def stats(
    metric: s.Metric,
    start: s.ZonedTime,
    end: s.ZonedTime,
    db: DB,
    user: Me,
    source: s.MeasurementSource = "esp32_sim",
):
    if start >= end:
        raise HTTPException(422, texts.INVALID_WINDOW)
    v = Measurement.value
    ok = Measurement.quality == "ok"
    n, total, low, high, avg = db.execute(
        select(
            func.count(v).filter(ok),
            func.count(Measurement.id),
            func.min(v).filter(ok),
            func.max(v).filter(ok),
            func.avg(v).filter(ok),
        ).where(
            Measurement.user_id == user.id,
            Measurement.source == source,
            Measurement.metric == metric,
            Measurement.observed_at >= start,
            Measurement.observed_at < end,
        )
    ).one()
    return dict(
        metric=metric,
        start=start,
        end=end,
        count=n,
        excluded=total - n,
        minimum=low,
        maximum=high,
        average=avg,
    )


@app.get(
    "/alerts",
    response_model=list[s.EvaluationOut],
    tags=[ALERTS],
    summary=texts.ALERT_HISTORY,
)
def alerts(db: DB, user: Me):
    return diary.observations(db, user.id, True)


def respond(db, uid, alert_id, kind, note=None):
    row = db.scalar(
        select(Evaluation)
        .join(Measurement)
        .where(
            Evaluation.id == alert_id,
            Evaluation.outcome == "alert",
            Measurement.user_id == uid,
        )
    )
    if row is None:
        raise HTTPException(404, texts.ALERT_NOT_FOUND)
    event = ResponseEvent(evaluation_id=row.id, kind=kind, note=note)
    db.add_all([event, Audit(actor_id=uid, action="alert." + kind, object_id=row.id)])
    save(db)
    return event


@app.post(
    "/alerts/{alert_id}/ack",
    response_model=s.Event,
    status_code=201,
    tags=[ALERTS],
    summary=texts.ACKNOWLEDGE,
)
def acknowledge(alert_id: int, db: DB, user: Me):
    return respond(db, user.id, alert_id, "ack")


@app.post(
    "/alerts/{alert_id}/decision",
    response_model=s.Event,
    status_code=201,
    tags=[ALERTS],
    summary=texts.DECISION,
)
def decision(alert_id: int, data: s.Decision, db: DB, user: Me):
    return respond(db, user.id, alert_id, "decision", data.note)


@app.get(
    "/timeline",
    response_model=list[s.TimelineItem],
    tags=[DATA],
    summary=texts.TIMELINE,
)
def timeline(db: DB, user: Me):
    return diary.timeline(db, user.id)


@app.post(
    "/timeline/structure",
    response_model=list[s.TimelineItem],
    tags=[DATA],
    summary=texts.STRUCTURE,
)
def structure(data: s.Consent, db: DB, user: Me):
    if not data.consent:
        raise HTTPException(403, texts.STRUCTURE_CONSENT)
    items = diary.timeline(db, user.id)
    db.add(Audit(actor_id=user.id, action="llm.request"))
    save(db)
    return llm.structure(items)


@app.post(
    "/export",
    response_model=s.Export,
    tags=[DATA],
    summary=texts.EXPORT,
)
def export(data: s.Consent, db: DB, user: Me):
    if not data.consent:
        raise HTTPException(403, texts.EXPORT_CONSENT)
    data_out = dict(
        symptoms=diary.entries(db, user.id),
        observations=diary.observations(db, user.id),
    )
    db.add(Audit(actor_id=user.id, action="diary.export"))
    save(db)
    return data_out


@app.get(
    "/rules",
    response_model=list[s.RuleOut],
    tags=[ADMIN],
    summary=texts.VERSIONS,
)
def versions(db: DB, user: Me):
    return db.scalars(select(Rule).order_by(Rule.metric, Rule.version.desc())).all()


@app.post(
    "/rules",
    response_model=s.RuleOut,
    status_code=201,
    tags=[ADMIN],
    summary=texts.PUBLISH,
)
def publish(data: s.RuleIn, db: DB, user: Admin):
    try:
        row = rules.publish(db, data, user.id)
        save(db)
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, texts.REFRESH_VERSIONS)
    return row


@app.post(
    "/rules/preview",
    response_model=s.RulePreview,
    tags=[ADMIN],
    summary=texts.PREVIEW,
)
def preview(data: s.RuleIn, db: DB, user: Admin):
    rule = rules.active_rule(db, data.metric)
    return rules.compare_rules(rule, data.margin)


@app.get(
    "/rules/{rule_id}/check",
    response_model=s.Control,
    tags=[ADMIN],
    summary=texts.CHECK,
)
def check(rule_id: int, db: DB, user: Admin):
    rule = db.get(Rule, rule_id)
    if rule is None:
        raise HTTPException(404, texts.RULE_NOT_FOUND)
    return rules.control(rule)


@app.get(
    "/rules/audit",
    response_model=list[s.Log],
    tags=[ADMIN],
    summary=texts.AUDIT,
)
def audit(db: DB, user: Admin):
    return db.scalars(
        select(Audit).where(Audit.action == "rule.publish").order_by(Audit.id.desc())
    ).all()


# Єдина схема помилок для опису контракту OpenAPI.
def specification():
    from fastapi.openapi.utils import get_openapi

    if app.openapi_schema is not None:
        return app.openapi_schema
    doc = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    schemas = doc["components"]["schemas"]
    schemas["Error"] = s.Error.model_json_schema()
    schemas.pop("HTTPValidationError", None)
    schemas.pop("ValidationError", None)
    for path, methods in doc["paths"].items():
        for method, op in methods.items():
            codes = set()
            if path != "/auth/register":
                codes.add(401)
            if "422" in op["responses"]:
                codes.add(422)
            if path in (
                "/export",
                "/timeline/structure",
                "/rules/audit",
                "/rules/preview",
                "/rules/{rule_id}/check",
            ) or (path == "/rules" and method == "post"):
                codes.add(403)
            if "{" in path:
                codes.add(404)
            if method == "post" and (
                path in ("/auth/register", "/measurements", "/rules")
                or path.startswith("/alerts/")
            ):
                codes.add(409)
            if path == "/timeline/structure":
                codes.add(503)
            for code in sorted(codes):
                op["responses"][str(code)] = {
                    "description": texts.ERROR_DESCRIPTIONS[code],
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/Error"}
                        }
                    },
                }
    app.openapi_schema = doc
    return doc


app.openapi = specification
