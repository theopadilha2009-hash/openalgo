"""Application service for paper-only copy trading.

This module intentionally has no import path to broker order services. Approval
creates a local ``PaperOrder`` and cannot be switched into live execution.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from database import copy_trading_db as db
from services.copy_trading_risk import (
    RiskAssessment,
    RiskPolicy,
    RiskValidationError,
    SignalCandidate,
    assess_candidate,
)


class CopyTradingError(RuntimeError):
    """Base error for safe API mapping."""


class CopyTradingSafetyError(CopyTradingError):
    """Raised when the paper-only invariant is not satisfied."""


class CopyTradingNotFound(CopyTradingError):
    """Raised when an owned entity is not found."""


class CopyTradingConflict(CopyTradingError):
    """Raised when a state transition is invalid or already completed."""


class CopyTradingKillSwitch(CopyTradingError):
    """Raised when the per-user kill switch blocks new activity."""


_SOURCE_PATTERN = re.compile(r"^[a-z0-9._-]{1,32}$")
_EVENT_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _truthy_env(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def assert_paper_only() -> None:
    """Fail closed if deployment configuration contradicts paper-only mode."""
    if not _truthy_env("COPY_TRADING_ENABLED", "true"):
        raise CopyTradingSafetyError("copy trading is disabled by configuration")
    if not _truthy_env("COPY_TRADING_PAPER_ONLY", "true"):
        raise CopyTradingSafetyError(
            "live execution is not implemented; COPY_TRADING_PAPER_ONLY must remain true"
        )


def load_risk_policy() -> RiskPolicy:
    """Load server-owned risk limits; signal producers cannot override them."""
    return RiskPolicy.from_mapping(
        {
            "capital": os.getenv("COPY_TRADING_CAPITAL_BRL", "100000"),
            "risk_per_trade_pct": os.getenv("COPY_TRADING_RISK_PER_TRADE_PCT", "0.50"),
            "max_allocation_pct": os.getenv("COPY_TRADING_MAX_ALLOCATION_PCT", "10"),
            "minimum_sample_size": os.getenv("COPY_TRADING_MIN_SAMPLE_SIZE", "30"),
            "minimum_score": os.getenv("COPY_TRADING_MIN_SCORE", "60"),
        }
    )


def _decimal_string(value) -> str | None:
    return None if value is None else format(Decimal(value), "f")


def _timestamp(value) -> str | None:
    return value.isoformat() if value else None


def serialize_order(order: db.PaperOrder | None) -> dict | None:
    if order is None:
        return None
    return {
        "id": order.id,
        "paper_order_id": order.paper_order_id,
        "signal_id": order.signal_id,
        "symbol": order.symbol,
        "side": order.side,
        "quantity": order.quantity,
        "status": order.status,
        "fill_price": _decimal_string(order.fill_price),
        "exit_price": _decimal_string(order.exit_price),
        "gross_pnl": _decimal_string(order.gross_pnl),
        "filled_at": _timestamp(order.filled_at),
        "closed_at": _timestamp(order.closed_at),
    }


def serialize_signal(signal: db.CopySignal) -> dict:
    return {
        "id": signal.id,
        "source": signal.source,
        "source_event_id": signal.source_event_id,
        "symbol": signal.symbol,
        "market": signal.market,
        "side": signal.side,
        "entry_price": _decimal_string(signal.entry_price),
        "stop_loss": _decimal_string(signal.stop_loss),
        "take_profit": _decimal_string(signal.take_profit),
        "observed_win_rate": _decimal_string(signal.observed_win_rate),
        "adjusted_win_rate": _decimal_string(signal.adjusted_win_rate),
        "sample_size": signal.sample_size,
        "risk_reward_ratio": _decimal_string(signal.risk_reward_ratio),
        "expected_value": _decimal_string(signal.expected_value),
        "score": _decimal_string(signal.score),
        "risk_budget": _decimal_string(signal.risk_budget),
        "allocation_cap": _decimal_string(signal.allocation_cap),
        "suggested_quantity": signal.suggested_quantity,
        "status": signal.status,
        "block_reason": signal.block_reason,
        "review_reason": signal.review_reason,
        "reviewed_by": signal.reviewed_by,
        "reviewed_at": _timestamp(signal.reviewed_at),
        "created_at": _timestamp(signal.created_at),
        "updated_at": _timestamp(signal.updated_at),
        "paper_order": serialize_order(signal.paper_order),
    }


def serialize_audit(event: db.CopyAuditEvent) -> dict:
    try:
        details = json.loads(event.details)
    except (TypeError, json.JSONDecodeError):
        details = {}
    return {
        "id": event.id,
        "signal_id": event.signal_id,
        "event_type": event.event_type,
        "actor": event.actor,
        "details": details,
        "created_at": _timestamp(event.created_at),
    }


def _audit(
    *,
    user_id: str,
    event_type: str,
    actor: str,
    signal_id: int | None = None,
    details: dict | None = None,
) -> None:
    db.db_session.add(
        db.CopyAuditEvent(
            signal_id=signal_id,
            user_id=user_id,
            event_type=event_type,
            actor=actor,
            details=json.dumps(details or {}, sort_keys=True, default=str),
        )
    )


def _kill_switch_enabled(user_id: str) -> bool:
    config = db.db_session.get(db.CopyTradingConfig, user_id)
    return bool(config and config.kill_switch_enabled)


def _ensure_activity_allowed(user_id: str) -> None:
    assert_paper_only()
    if _kill_switch_enabled(user_id):
        raise CopyTradingKillSwitch("copy-trading kill switch is enabled")


def _validate_identity(source: object, source_event_id: object) -> tuple[str, str]:
    normalized_source = str(source or "").strip().lower()
    normalized_event_id = str(source_event_id or "").strip()
    if not _SOURCE_PATTERN.fullmatch(normalized_source):
        raise RiskValidationError("source has an invalid format")
    if not _EVENT_PATTERN.fullmatch(normalized_event_id):
        raise RiskValidationError("source_event_id has an invalid format")
    return normalized_source, normalized_event_id


class CopyTradingService:
    """Transactional state machine for signal review and simulated execution."""

    def create_signal(
        self,
        *,
        user_id: str,
        payload: dict[str, object],
        actor: str,
        source_override: str | None = None,
        policy: RiskPolicy | None = None,
    ) -> tuple[dict, bool]:
        _ensure_activity_allowed(user_id)
        source, source_event_id = _validate_identity(
            source_override or payload.get("source"), payload.get("source_event_id")
        )
        candidate = SignalCandidate.from_mapping(payload)
        applied_policy = policy or load_risk_policy()
        assessment = assess_candidate(candidate, applied_policy)

        existing = (
            db.db_session.query(db.CopySignal)
            .filter_by(
                user_id=user_id,
                source=source,
                source_event_id=source_event_id,
            )
            .first()
        )
        if existing:
            return serialize_signal(existing), False

        status = "pending_approval" if assessment.eligible else "blocked"
        block_reason = "; ".join(assessment.block_reasons) or None
        signal = db.CopySignal(
            user_id=user_id,
            source=source,
            source_event_id=source_event_id,
            symbol=candidate.symbol,
            market="B3",
            side=candidate.side,
            entry_price=candidate.entry_price,
            stop_loss=candidate.stop_loss,
            take_profit=candidate.take_profit,
            observed_win_rate=candidate.observed_win_rate,
            adjusted_win_rate=assessment.adjusted_win_rate,
            sample_size=candidate.sample_size,
            risk_reward_ratio=assessment.risk_reward_ratio,
            expected_value=assessment.expected_value,
            score=assessment.score,
            risk_budget=assessment.risk_budget,
            allocation_cap=assessment.allocation_cap,
            suggested_quantity=assessment.suggested_quantity,
            status=status,
            block_reason=block_reason,
        )
        db.db_session.add(signal)
        try:
            db.db_session.flush()
            self._record_analysis_audit(signal, assessment, actor)
            db.db_session.commit()
        except IntegrityError:
            db.db_session.rollback()
            existing = (
                db.db_session.query(db.CopySignal)
                .filter_by(
                    user_id=user_id,
                    source=source,
                    source_event_id=source_event_id,
                )
                .first()
            )
            if existing:
                return serialize_signal(existing), False
            raise
        except Exception:
            db.db_session.rollback()
            raise

        return serialize_signal(signal), True

    @staticmethod
    def _record_analysis_audit(
        signal: db.CopySignal, assessment: RiskAssessment, actor: str
    ) -> None:
        _audit(
            user_id=signal.user_id,
            signal_id=signal.id,
            event_type="signal_received",
            actor=actor,
            details={"source": signal.source, "source_event_id": signal.source_event_id},
        )
        _audit(
            user_id=signal.user_id,
            signal_id=signal.id,
            event_type="analysis_completed",
            actor="risk_engine",
            details={
                "adjusted_win_rate": assessment.adjusted_win_rate,
                "risk_reward_ratio": assessment.risk_reward_ratio,
                "expected_value": assessment.expected_value,
                "score": assessment.score,
            },
        )
        _audit(
            user_id=signal.user_id,
            signal_id=signal.id,
            event_type="risk_passed" if assessment.eligible else "risk_blocked",
            actor="risk_engine",
            details={
                "suggested_quantity": assessment.suggested_quantity,
                "reasons": list(assessment.block_reasons),
            },
        )

    def approve_signal(self, *, user_id: str, signal_id: int, actor: str) -> dict:
        _ensure_activity_allowed(user_id)
        signal = (
            db.db_session.query(db.CopySignal)
            .filter_by(id=signal_id, user_id=user_id)
            .first()
        )
        if not signal:
            raise CopyTradingNotFound("signal not found")
        if signal.status != "pending_approval":
            raise CopyTradingConflict(f"signal cannot be approved from status {signal.status}")

        now = _utc_now()
        transitioned = (
            db.db_session.query(db.CopySignal)
            .filter_by(id=signal_id, user_id=user_id, status="pending_approval")
            .update(
                {
                    db.CopySignal.status: "filled",
                    db.CopySignal.reviewed_by: actor,
                    db.CopySignal.reviewed_at: now,
                    db.CopySignal.updated_at: now,
                },
                synchronize_session="fetch",
            )
        )
        if transitioned != 1:
            db.db_session.rollback()
            raise CopyTradingConflict("signal state changed before approval completed")
        paper_order = db.PaperOrder(
            paper_order_id=f"PAPER-{uuid.uuid4().hex.upper()}",
            signal_id=signal.id,
            user_id=user_id,
            symbol=signal.symbol,
            side=signal.side,
            quantity=signal.suggested_quantity,
            status="filled",
            fill_price=signal.entry_price,
            filled_at=now,
        )
        db.db_session.add(paper_order)
        _audit(
            user_id=user_id,
            signal_id=signal.id,
            event_type="approved",
            actor=actor,
            details={"paper_only": True},
        )
        _audit(
            user_id=user_id,
            signal_id=signal.id,
            event_type="paper_order_filled",
            actor="paper_broker",
            details={
                "paper_order_id": paper_order.paper_order_id,
                "quantity": paper_order.quantity,
                "fill_price": paper_order.fill_price,
            },
        )
        try:
            db.db_session.commit()
        except IntegrityError as exc:
            db.db_session.rollback()
            raise CopyTradingConflict("signal was already converted to a paper order") from exc
        except Exception:
            db.db_session.rollback()
            raise
        return serialize_signal(signal)

    def reject_signal(
        self, *, user_id: str, signal_id: int, actor: str, reason: str
    ) -> dict:
        assert_paper_only()
        signal = (
            db.db_session.query(db.CopySignal)
            .filter_by(id=signal_id, user_id=user_id)
            .first()
        )
        if not signal:
            raise CopyTradingNotFound("signal not found")
        if signal.status != "pending_approval":
            raise CopyTradingConflict(f"signal cannot be rejected from status {signal.status}")
        normalized_reason = reason.strip()[:500]
        if not normalized_reason:
            raise RiskValidationError("rejection reason is required")

        now = _utc_now()
        transitioned = (
            db.db_session.query(db.CopySignal)
            .filter_by(id=signal_id, user_id=user_id, status="pending_approval")
            .update(
                {
                    db.CopySignal.status: "rejected",
                    db.CopySignal.review_reason: normalized_reason,
                    db.CopySignal.reviewed_by: actor,
                    db.CopySignal.reviewed_at: now,
                    db.CopySignal.updated_at: now,
                },
                synchronize_session="fetch",
            )
        )
        if transitioned != 1:
            db.db_session.rollback()
            raise CopyTradingConflict("signal state changed before rejection completed")
        _audit(
            user_id=user_id,
            signal_id=signal.id,
            event_type="rejected",
            actor=actor,
            details={"reason": normalized_reason},
        )
        try:
            db.db_session.commit()
        except Exception:
            db.db_session.rollback()
            raise
        return serialize_signal(signal)

    def close_position(
        self, *, user_id: str, signal_id: int, actor: str, exit_price: object
    ) -> dict:
        assert_paper_only()
        signal = (
            db.db_session.query(db.CopySignal)
            .filter_by(id=signal_id, user_id=user_id)
            .first()
        )
        if not signal:
            raise CopyTradingNotFound("signal not found")
        if signal.status != "filled" or not signal.paper_order:
            raise CopyTradingConflict(f"signal has no open paper position from status {signal.status}")
        try:
            normalized_exit = Decimal(str(exit_price))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise RiskValidationError("exit_price must be a finite number") from exc
        if not normalized_exit.is_finite() or normalized_exit <= 0:
            raise RiskValidationError("exit_price must be greater than zero")

        order = signal.paper_order
        direction = Decimal("1") if signal.side == "BUY" else Decimal("-1")
        gross_pnl = (normalized_exit - Decimal(order.fill_price)) * order.quantity * direction
        now = _utc_now()
        transitioned = (
            db.db_session.query(db.CopySignal)
            .filter_by(id=signal_id, user_id=user_id, status="filled")
            .update(
                {db.CopySignal.status: "closed", db.CopySignal.updated_at: now},
                synchronize_session="fetch",
            )
        )
        if transitioned != 1:
            db.db_session.rollback()
            raise CopyTradingConflict("paper position state changed before close completed")
        order.exit_price = normalized_exit
        order.gross_pnl = gross_pnl
        order.closed_at = now
        order.status = "closed"
        _audit(
            user_id=user_id,
            signal_id=signal.id,
            event_type="paper_position_closed",
            actor=actor,
            details={"exit_price": normalized_exit, "gross_pnl": gross_pnl},
        )
        try:
            db.db_session.commit()
        except Exception:
            db.db_session.rollback()
            raise
        return serialize_signal(signal)

    def set_kill_switch(self, *, user_id: str, actor: str, enabled: bool) -> dict:
        assert_paper_only()
        config = db.db_session.get(db.CopyTradingConfig, user_id)
        if config is None:
            config = db.CopyTradingConfig(
                user_id=user_id, kill_switch_enabled=enabled, updated_by=actor
            )
            db.db_session.add(config)
        else:
            config.kill_switch_enabled = enabled
            config.updated_by = actor
        _audit(
            user_id=user_id,
            event_type="kill_switch_changed",
            actor=actor,
            details={"enabled": enabled},
        )
        try:
            db.db_session.commit()
        except Exception:
            db.db_session.rollback()
            raise
        return {"kill_switch_enabled": enabled}

    def overview(self, *, user_id: str, status: str | None = None) -> dict:
        assert_paper_only()
        allowed_statuses = {"pending_approval", "blocked", "rejected", "filled", "closed"}
        if status is not None and status not in allowed_statuses:
            raise RiskValidationError("invalid status filter")

        query = db.db_session.query(db.CopySignal).filter_by(user_id=user_id)
        if status:
            query = query.filter_by(status=status)
        signals = query.order_by(db.CopySignal.created_at.desc()).limit(100).all()
        counts = dict(
            db.db_session.query(db.CopySignal.status, func.count(db.CopySignal.id))
            .filter_by(user_id=user_id)
            .group_by(db.CopySignal.status)
            .all()
        )
        audits = (
            db.db_session.query(db.CopyAuditEvent)
            .filter_by(user_id=user_id)
            .order_by(db.CopyAuditEvent.created_at.desc(), db.CopyAuditEvent.id.desc())
            .limit(100)
            .all()
        )
        policy = load_risk_policy()
        return {
            "mode": "paper",
            "paper_only": True,
            "live_execution_available": False,
            "kill_switch_enabled": _kill_switch_enabled(user_id),
            "policy": {
                "capital": str(policy.capital),
                "risk_per_trade_pct": str(policy.risk_per_trade_pct),
                "max_allocation_pct": str(policy.max_allocation_pct),
                "minimum_sample_size": policy.minimum_sample_size,
                "minimum_score": str(policy.minimum_score),
            },
            "statistics": {state: counts.get(state, 0) for state in sorted(allowed_statuses)},
            "signals": [serialize_signal(signal) for signal in signals],
            "audit_events": [serialize_audit(event) for event in audits],
        }
