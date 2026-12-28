from sqlalchemy import select

from . import rules, texts
from .models import Evaluation, Measurement, ResponseEvent, Rule, Symptom


def entries(db, uid):
    return db.scalars(
        select(Symptom)
        .where(Symptom.user_id == uid)
        .order_by(Symptom.observed_at, Symptom.id)
    ).all()


def observations(db, uid, alerts=False):
    stmt = (
        select(Evaluation, Measurement, Rule)
        .join_from(Evaluation, Measurement)
        .join_from(Evaluation, Rule)
        .where(Measurement.user_id == uid)
    )
    if alerts:
        stmt = stmt.where(Evaluation.outcome == "alert")
    rows = db.execute(
        stmt.order_by(Measurement.observed_at.desc(), Measurement.id.desc())
    ).all()
    events = {e.id: [] for e, m, r in rows}
    for item in db.scalars(
        select(ResponseEvent)
        .join(Evaluation)
        .join(Measurement)
        .where(Measurement.user_id == uid)
        .order_by(ResponseEvent.id)
    ):
        if item.evaluation_id in events:
            events[item.evaluation_id].append(item)
    return [result(e, m, r, events[e.id]) for e, m, r in rows]


def result(e, m, rule, responses):
    bounds = rules.RangeResult(e.outcome)
    if e.outcome in ("alert", "within"):
        bounds = rules.assess_range(
            m.value, m.quality, e.history_count, e.low, e.high, rule.margin
        )
    # Історична оцінка може відрізнятися від нового десяткового порівняння на межі.
    consistent = e.outcome == bounds.outcome
    return dict(
        id=e.id,
        measurement=m,
        rule=rule,
        history_count=e.history_count,
        low=e.low,
        high=e.high,
        lower_bound=bounds.lower_bound,
        upper_bound=bounds.upper_bound,
        direction=bounds.direction if consistent else None,
        deviation=bounds.deviation if consistent else None,
        outcome=e.outcome,
        reason=e.reason,
        created_at=e.created_at,
        responses=responses,
    )


def timeline(db, uid):
    items = [
        dict(
            observed_at=s.observed_at,
            source=s.source,
            reference=f"symptoms/{s.id}",
            description=s.text,
        )
        for s in entries(db, uid)
    ]
    for m in db.scalars(select(Measurement).where(Measurement.user_id == uid)):
        name = texts.METRICS[m.metric]
        val = f"{m.value:g} {texts.UNITS[m.metric]}" if m.value is not None else texts.MISSING
        items.append(
            dict(
                observed_at=m.observed_at,
                source=m.source,
                reference=f"measurements/{m.id}",
                description=f"{name} — {val} ({m.quality})",
            )
        )
    return sorted(items, key=lambda t: (t["observed_at"], t["reference"]))
