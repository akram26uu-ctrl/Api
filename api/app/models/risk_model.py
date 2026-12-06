"""Learned risk model (frozen features, versions) and language-model reviews."""
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, JSON, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class RiskModelFeatures(Base):
    """Feature vector of an order as it was when the order arrived.

    Written once at creation and never updated: re-assessment rewrites the
    feature snapshot with signals that only exist later, and training on
    those would teach the model the future."""

    __tablename__ = "risk_model_features"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, unique=True)
    merchant_id: Mapped[UUID] = mapped_column(ForeignKey("merchants.id", ondelete="CASCADE"), nullable=False, index=True)
    environment: Mapped[str] = mapped_column(String(10), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(30), nullable=False)
    features: Mapped[dict] = mapped_column(JSON, nullable=False)
    rules_score: Mapped[int] = mapped_column(Integer, nullable=False)
    ml_probability: Mapped[float | None] = mapped_column(Float, nullable=True)
    ml_model_version_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("risk_model_versions.id", ondelete="SET NULL"), nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), index=True)


class RiskModelVersion(Base):
    """A trained model. Only one is ``active``. The active model scores every
    new order silently: its estimate is stored, never used for the decision."""

    __tablename__ = "risk_model_versions"
    __table_args__ = (
        CheckConstraint("status IN ('candidate', 'active', 'retired')", name="ck_risk_model_versions_status"),
        Index("ix_risk_model_versions_status", "status"),
        Index("uq_risk_model_versions_one_active", "status", unique=True,
              postgresql_where=text("status = 'active'"), sqlite_where=text("status = 'active'")),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="candidate")
    feature_schema_version: Mapped[str] = mapped_column(String(30), nullable=False)
    # LightGBM dump_model() JSON plus feature names and calibration points.
    model: Mapped[dict] = mapped_column(JSON, nullable=False)
    report: Mapped[dict] = mapped_column(JSON, nullable=False)
    trained_on: Mapped[int] = mapped_column(Integer, nullable=False)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AIReview(Base):
    """Outbox + result of one language-model review of an order."""

    __tablename__ = "ai_reviews"
    __table_args__ = (
        Index("ix_ai_reviews_status_next", "status", "next_attempt_at"),
        CheckConstraint("status IN ('queued', 'processing', 'done', 'failed', 'skipped')", name="ck_ai_reviews_status"),
        CheckConstraint("mode IN ('shadow', 'active')", name="ck_ai_reviews_mode"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, unique=True)
    merchant_id: Mapped[UUID] = mapped_column(ForeignKey("merchants.id", ondelete="CASCADE"), nullable=False, index=True)
    environment: Mapped[str] = mapped_column(String(10), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="queued")
    # Fixed when queued: a later change of the merchant's setting does not
    # change what an already-queued review may do.
    mode: Mapped[str] = mapped_column(String(10), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Bumped on every (re-)queue: a worker applies its verdict only if the
    # generation it claimed is still current.
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # When the current request was queued (the decision timeout counts from here).
    queued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    processing_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(255), nullable=True)
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    rules_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rules_decision: Mapped[str | None] = mapped_column(String(10), nullable=True)
    applied: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
