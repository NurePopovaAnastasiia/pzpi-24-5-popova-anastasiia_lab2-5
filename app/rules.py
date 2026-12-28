import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import func, select

from . import texts
from .models import Audit, Evaluation, Measurement, Rule

WINDOW = timedelta(days=7)
# Технічні межі навчального генератора, не клінічні нормативи.
LIMITS = {"pulse": (1, 300), "surface_temp": (-10, 60)}


@dataclass(frozen=True)
class RangeResult:
    outcome: str
    lower_bound: Decimal | None = None
    upper_bound: Decimal | None = None
    direction: str | None = None
    deviation: Decimal | None = None


def quality(metric, value, flag):
    if flag != "ok":
        return flag
    if value is None:
        return "missing"
    a, b = LIMITS[metric]
    return "ok" if a <= value <= b else "invalid"


def assess_range(value, flag, count, low, high, margin):
    if flag != "ok":
        return RangeResult("unreliable")
    if count < 3 or value is None or low is None or high is None:
        return RangeResult("insufficient")

    current = Decimal(str(value))
    allowance = Decimal(str(margin))
    left = Decimal(str(low)) - allowance
    right = Decimal(str(high)) + allowance
    if current < left:
        return RangeResult("alert", left, right, "below", left - current)
    if current > right:
        return RangeResult("alert", left, right, "above", current - right)
    return RangeResult("within", left, right, "within", Decimal(0))


def evaluate(metric, value, flag, count, low, high, margin):
    result = assess_range(value, flag, count, low, high, margin)
    if result.outcome == "unreliable":
        return result.outcome, texts.UNRELIABLE.format(flag=flag)
    if result.outcome == "insufficient":
        return result.outcome, texts.INSUFFICIENT.format(count=count)

    unit = texts.UNITS[metric]
    why = texts.RANGE_RESULT.format(
        value=value,
        unit=unit,
        position=texts.OUTSIDE if result.outcome == "alert" else texts.INSIDE,
        left=result.lower_bound.normalize(),
        right=result.upper_bound.normalize(),
        low=low,
        high=high,
        margin=margin,
    )
    if result.outcome == "alert":
        why += texts.DEVIATION_DETAIL.format(
            direction=texts.DEVIATION_DIRECTIONS[result.direction],
            deviation=format(result.deviation.normalize(), "f").replace(".", ","),
            unit=unit,
        )
        why += texts.ALERT_NOTE
    return result.outcome, why


def active_rule(db, metric):
    return db.scalar(
        select(Rule)
        .where(Rule.metric == metric)
        .order_by(Rule.version.desc())
        .limit(1)
    )


def publish(db, data, author_id=None):
    # The initial row is permanent and serializes publications for this metric.
    db.scalar(select(Rule.id).where(Rule.metric == data.metric, Rule.version == 1).with_for_update())
    row = Rule(
        author_id=author_id,
        version=active_rule(db, data.metric).version + 1,
        **data.model_dump(),
    )
    db.add(row)
    db.flush()
    db.add(Audit(actor_id=author_id, action="rule.publish", object_id=row.id))
    return row


def assess(db, m):
    rule = active_rule(db, m.metric)
    v = Measurement.value
    oldest = datetime.min.replace(tzinfo=UTC)
    window_start = max(m.observed_at, oldest + WINDOW) - WINDOW
    count, low, high = db.execute(
        select(func.count(v), func.min(v), func.max(v)).where(
            Measurement.user_id == m.user_id,
            Measurement.metric == m.metric,
            Measurement.source == m.source,
            Measurement.quality == "ok",
            Measurement.observed_at >= window_start,
            Measurement.observed_at < m.observed_at,
        )
    ).one()
    outcome, reason = evaluate(
        m.metric, m.value, m.quality, count, low, high, rule.margin
    )
    e = Evaluation(
        measurement_id=m.id,
        rule_id=rule.id,
        history_count=count,
        low=low,
        high=high,
        outcome=outcome,
        reason=reason,
    )
    db.add(e)
    db.flush()
    return e, rule


def control_cases(metric):
    cases = json.loads(
        Path(__file__).with_name("control.json").read_text(encoding="utf-8")
    )
    return [case for case in cases if case["metric"] == metric]


def control_results(cases, margin):
    results = []
    for case in cases:
        history = case["history"]
        flag = quality(case["metric"], case["value"], case["flag"])
        result = assess_range(
            case["value"],
            flag,
            len(history),
            min(history, default=None),
            max(history, default=None),
            margin,
        )
        results.append(
            dict(case=case["case"], expected=case["expected"], actual=result.outcome)
        )
    return results


def control_score(results):
    passed = sum(case["expected"] == case["actual"] for case in results)
    total = len(results)
    return dict(
        passed=passed,
        total=total,
        match_percent=round(100 * passed / total, 2) if total else None,
    )


def control(rule):
    results = control_results(control_cases(rule.metric), rule.margin)
    return dict(version=rule.version, cases=results, **control_score(results))


def compare_rules(rule, margin):
    cases = control_cases(rule.metric)
    active = control_results(cases, rule.margin)
    candidate = control_results(cases, margin)
    return dict(
        metric=rule.metric,
        active=dict(version=rule.version, margin=rule.margin, **control_score(active)),
        candidate=dict(margin=margin, **control_score(candidate)),
        cases=[
            dict(
                case=current["case"],
                expected=current["expected"],
                active_actual=current["actual"],
                candidate_actual=proposed["actual"],
            )
            for current, proposed in zip(active, candidate, strict=True)
        ],
    )
