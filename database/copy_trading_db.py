"""Isolated persistence for the paper-only copy-trading workflow."""

import os

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import relationship, scoped_session, sessionmaker
from sqlalchemy.sql import func

from database.engine_factory import create_db_engine
from utils.logging import get_logger

logger = get_logger(__name__)

COPY_TRADING_DATABASE_URL = os.getenv(
    "COPY_TRADING_DATABASE_URL", "sqlite:///db/copy_trading.db"
)
engine = create_db_engine(COPY_TRADING_DATABASE_URL)
db_session = scoped_session(sessionmaker(autocommit=False, autoflush=False, bind=engine))
Base = declarative_base()
Base.query = db_session.query_property()


class CopySignal(Base):
    __tablename__ = "copy_signals"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String(255), nullable=False)
    source = Column(String(32), nullable=False)
    source_event_id = Column(String(128), nullable=False)
    symbol = Column(String(32), nullable=False)
    market = Column(String(16), nullable=False, default="B3")
    side = Column(String(4), nullable=False)
    entry_price = Column(Numeric(20, 8), nullable=False)
    stop_loss = Column(Numeric(20, 8), nullable=False)
    take_profit = Column(Numeric(20, 8), nullable=False)
    observed_win_rate = Column(Numeric(9, 8), nullable=False)
    adjusted_win_rate = Column(Numeric(9, 8), nullable=False)
    sample_size = Column(Integer, nullable=False)
    risk_reward_ratio = Column(Numeric(20, 8), nullable=False)
    expected_value = Column(Numeric(20, 8), nullable=False)
    score = Column(Numeric(6, 2), nullable=False)
    risk_budget = Column(Numeric(20, 2), nullable=False)
    allocation_cap = Column(Numeric(20, 2), nullable=False)
    suggested_quantity = Column(Integer, nullable=False)
    status = Column(String(24), nullable=False)
    block_reason = Column(Text)
    review_reason = Column(Text)
    reviewed_by = Column(String(255))
    reviewed_at = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    paper_order = relationship("PaperOrder", back_populates="signal", uselist=False)
    audit_events = relationship("CopyAuditEvent", back_populates="signal")

    __table_args__ = (
        UniqueConstraint(
            "user_id", "source", "source_event_id", name="uq_copy_signal_source_event"
        ),
        CheckConstraint("side IN ('BUY', 'SELL')", name="ck_copy_signal_side"),
        CheckConstraint(
            "status IN ('pending_approval', 'blocked', 'rejected', 'filled', 'closed')",
            name="ck_copy_signal_status",
        ),
        Index("idx_copy_signal_user_status", "user_id", "status"),
        Index("idx_copy_signal_created", "created_at"),
    )


class PaperOrder(Base):
    __tablename__ = "copy_paper_orders"

    id = Column(Integer, primary_key=True, autoincrement=True)
    paper_order_id = Column(String(64), nullable=False, unique=True)
    signal_id = Column(Integer, ForeignKey("copy_signals.id"), nullable=False, unique=True)
    user_id = Column(String(255), nullable=False)
    symbol = Column(String(32), nullable=False)
    side = Column(String(4), nullable=False)
    quantity = Column(Integer, nullable=False)
    status = Column(String(16), nullable=False, default="filled")
    fill_price = Column(Numeric(20, 8), nullable=False)
    exit_price = Column(Numeric(20, 8))
    gross_pnl = Column(Numeric(20, 8))
    filled_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    closed_at = Column(DateTime(timezone=True))

    signal = relationship("CopySignal", back_populates="paper_order")

    __table_args__ = (
        CheckConstraint("status IN ('filled', 'closed')", name="ck_copy_paper_order_status"),
        CheckConstraint("side IN ('BUY', 'SELL')", name="ck_copy_paper_order_side"),
        CheckConstraint("quantity > 0", name="ck_copy_paper_order_quantity"),
        Index("idx_copy_paper_order_user_status", "user_id", "status"),
    )


class CopyAuditEvent(Base):
    __tablename__ = "copy_audit_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    signal_id = Column(Integer, ForeignKey("copy_signals.id"))
    user_id = Column(String(255), nullable=False)
    event_type = Column(String(48), nullable=False)
    actor = Column(String(255), nullable=False)
    details = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    signal = relationship("CopySignal", back_populates="audit_events")

    __table_args__ = (
        Index("idx_copy_audit_user_created", "user_id", "created_at"),
        Index("idx_copy_audit_signal_created", "signal_id", "created_at"),
    )


class CopyTradingConfig(Base):
    __tablename__ = "copy_trading_config"

    user_id = Column(String(255), primary_key=True)
    kill_switch_enabled = Column(Boolean, nullable=False, default=False)
    updated_by = Column(String(255), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


def init_db():
    """Create copy-trading tables in the isolated database."""
    from database.db_init_helper import init_db_with_logging

    return init_db_with_logging(Base, engine, "Copy Trading DB", logger)
