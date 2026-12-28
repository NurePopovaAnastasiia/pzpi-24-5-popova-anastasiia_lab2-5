from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped
from sqlalchemy.orm import mapped_column as col


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True)}


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = col(primary_key=True)
    email: Mapped[str] = col(unique=True)
    password_hash: Mapped[str]
    name: Mapped[str]
    timezone: Mapped[str]
    role: Mapped[str] = col(default="user")
    active: Mapped[bool] = col(server_default="true")
    auth_version: Mapped[int] = col(server_default="0")
    __table_args__ = (CheckConstraint("role IN ('user','admin')"),)


class Symptom(Base):
    __tablename__ = "symptoms"
    id: Mapped[int] = col(primary_key=True)
    user_id: Mapped[int] = col(ForeignKey("users.id"))
    observed_at: Mapped[datetime]
    source: Mapped[str]
    text: Mapped[str]
    __table_args__ = (
        Index("ix_symptom_time", "user_id", "observed_at"),
        CheckConstraint("length(trim(text)) > 0"),
        CheckConstraint("source IN ('web','android')", name="ck_symptoms_source"),
    )


class Measurement(Base):
    __tablename__ = "measurements"
    id: Mapped[int] = col(primary_key=True)
    user_id: Mapped[int] = col(ForeignKey("users.id"))
    session_id: Mapped[str]
    observed_at: Mapped[datetime]
    source: Mapped[str]
    metric: Mapped[str]
    value: Mapped[float | None]
    quality: Mapped[str]
    __table_args__ = (
        UniqueConstraint("user_id", "session_id", "metric"),
        Index("ix_measurement_time", "user_id", "metric", "observed_at"),
        CheckConstraint("metric IN ('pulse','surface_temp')"),
        CheckConstraint("source IN ('esp32_sim','esp32_physical')"),
        CheckConstraint(
            "quality IN ('ok','signal_error','contact_error','missing','invalid')"
        ),
        CheckConstraint("quality <> 'ok' OR value IS NOT NULL"),
    )


class Rule(Base):
    __tablename__ = "rule_versions"
    id: Mapped[int] = col(primary_key=True)
    metric: Mapped[str]
    version: Mapped[int]
    margin: Mapped[float]
    author_id: Mapped[int | None] = col(ForeignKey("users.id"))
    created_at: Mapped[datetime] = col(server_default=func.now())
    __table_args__ = (
        UniqueConstraint("metric", "version"),
        CheckConstraint("metric IN ('pulse','surface_temp')"),
        CheckConstraint("margin >= 0 AND version > 0"),
    )


class Evaluation(Base):
    __tablename__ = "evaluations"
    id: Mapped[int] = col(primary_key=True)
    measurement_id: Mapped[int] = col(ForeignKey("measurements.id"), unique=True)
    rule_id: Mapped[int] = col(ForeignKey("rule_versions.id"))
    history_count: Mapped[int]
    low: Mapped[float | None]
    high: Mapped[float | None]
    outcome: Mapped[str]
    reason: Mapped[str]
    created_at: Mapped[datetime] = col(server_default=func.now())
    __table_args__ = (
        CheckConstraint("outcome IN ('alert','within','insufficient','unreliable')"),
    )


class ResponseEvent(Base):
    __tablename__ = "responses"
    id: Mapped[int] = col(primary_key=True)
    evaluation_id: Mapped[int] = col(ForeignKey("evaluations.id"))
    kind: Mapped[str]
    note: Mapped[str | None]
    created_at: Mapped[datetime] = col(server_default=func.now())
    __table_args__ = (
        UniqueConstraint("evaluation_id", "kind"),
        CheckConstraint("kind IN ('ack','decision')"),
        CheckConstraint("kind <> 'decision' OR note IS NOT NULL"),
    )


class Audit(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = col(primary_key=True)
    actor_id: Mapped[int | None] = col(ForeignKey("users.id"))
    action: Mapped[str]
    object_id: Mapped[int | None]
    created_at: Mapped[datetime] = col(server_default=func.now())
