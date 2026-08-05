"""Session API and authenticated signal webhook for paper-only copy trading."""

import os
import secrets

from flask import Blueprint, jsonify, request, session

from limiter import limiter
from services.copy_trading_notifier import notify_copy_trading_event
from services.copy_trading_risk import RiskValidationError
from services.copy_trading_service import (
    CopyTradingConflict,
    CopyTradingKillSwitch,
    CopyTradingNotFound,
    CopyTradingSafetyError,
    CopyTradingService,
)
from utils.logging import get_logger
from utils.session import check_account_session

logger = get_logger(__name__)

copy_trading_bp = Blueprint("copy_trading_bp", __name__)
copy_trading_webhook_bp = Blueprint("copy_trading_webhook_bp", __name__)
service = CopyTradingService()
_MAX_WEBHOOK_BYTES = 16 * 1024


def _success(data: dict, status_code: int = 200):
    return jsonify({"status": "success", "data": data}), status_code


def _error(message: str, status_code: int):
    return jsonify({"status": "error", "message": message}), status_code


def _json_payload() -> dict:
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise RiskValidationError("request body must be a JSON object")
    return payload


def _copy_owner_exists(username: str) -> bool:
    """Verify that MT5 signals cannot be assigned to an unreachable account."""
    from database.user_db import db_session as user_db_session
    from database.user_db import find_user_by_exact_username

    try:
        return find_user_by_exact_username(username) is not None
    finally:
        user_db_session.remove()


def _handle_expected_error(exc: Exception):
    if isinstance(exc, RiskValidationError):
        return _error(str(exc), 400)
    if isinstance(exc, CopyTradingNotFound):
        return _error(str(exc), 404)
    if isinstance(exc, CopyTradingConflict):
        return _error(str(exc), 409)
    if isinstance(exc, CopyTradingKillSwitch):
        return _error(str(exc), 423)
    if isinstance(exc, CopyTradingSafetyError):
        return _error(str(exc), 503)
    raise exc


@copy_trading_bp.route("/copy-trading/api/overview", methods=["GET"])
@check_account_session
@limiter.limit("120/minute")
def overview():
    try:
        return _success(
            service.overview(user_id=session["user"], status=request.args.get("status"))
        )
    except (RiskValidationError, CopyTradingSafetyError) as exc:
        return _handle_expected_error(exc)
    except Exception:
        logger.exception("Failed to load copy-trading overview")
        return _error("failed to load copy-trading overview", 500)


@copy_trading_bp.route("/copy-trading/api/signals", methods=["POST"])
@check_account_session
@limiter.limit("30/minute")
def create_manual_signal():
    try:
        username = session["user"]
        signal, created = service.create_signal(
            user_id=username,
            payload=_json_payload(),
            actor=username,
        )
        if created:
            notify_copy_trading_event(username, "pending approval", signal)
        return _success({"signal": signal, "created": created}, 201 if created else 200)
    except (
        RiskValidationError,
        CopyTradingKillSwitch,
        CopyTradingSafetyError,
    ) as exc:
        return _handle_expected_error(exc)
    except Exception:
        logger.exception("Failed to create manual copy-trading signal")
        return _error("failed to create signal", 500)


@copy_trading_bp.route("/copy-trading/api/signals/<int:signal_id>/approve", methods=["POST"])
@check_account_session
@limiter.limit("30/minute")
def approve_signal(signal_id: int):
    try:
        username = session["user"]
        signal = service.approve_signal(user_id=username, signal_id=signal_id, actor=username)
        notify_copy_trading_event(username, "paper order filled", signal)
        return _success({"signal": signal})
    except (
        CopyTradingConflict,
        CopyTradingKillSwitch,
        CopyTradingNotFound,
        CopyTradingSafetyError,
    ) as exc:
        return _handle_expected_error(exc)
    except Exception:
        logger.exception(f"Failed to approve copy-trading signal {signal_id}")
        return _error("failed to approve signal", 500)


@copy_trading_bp.route("/copy-trading/api/signals/<int:signal_id>/reject", methods=["POST"])
@check_account_session
@limiter.limit("30/minute")
def reject_signal(signal_id: int):
    try:
        username = session["user"]
        payload = _json_payload()
        signal = service.reject_signal(
            user_id=username,
            signal_id=signal_id,
            actor=username,
            reason=str(payload.get("reason", "")),
        )
        notify_copy_trading_event(username, "rejected", signal)
        return _success({"signal": signal})
    except (
        RiskValidationError,
        CopyTradingConflict,
        CopyTradingNotFound,
        CopyTradingSafetyError,
    ) as exc:
        return _handle_expected_error(exc)
    except Exception:
        logger.exception(f"Failed to reject copy-trading signal {signal_id}")
        return _error("failed to reject signal", 500)


@copy_trading_bp.route("/copy-trading/api/signals/<int:signal_id>/close", methods=["POST"])
@check_account_session
@limiter.limit("30/minute")
def close_position(signal_id: int):
    try:
        username = session["user"]
        payload = _json_payload()
        signal = service.close_position(
            user_id=username,
            signal_id=signal_id,
            actor=username,
            exit_price=payload.get("exit_price"),
        )
        notify_copy_trading_event(username, "paper position closed", signal)
        return _success({"signal": signal})
    except (
        RiskValidationError,
        CopyTradingConflict,
        CopyTradingNotFound,
        CopyTradingSafetyError,
    ) as exc:
        return _handle_expected_error(exc)
    except Exception:
        logger.exception(f"Failed to close copy-trading signal {signal_id}")
        return _error("failed to close paper position", 500)


@copy_trading_bp.route("/copy-trading/api/kill-switch", methods=["POST"])
@check_account_session
@limiter.limit("10/minute")
def set_kill_switch():
    try:
        username = session["user"]
        payload = _json_payload()
        enabled = payload.get("enabled")
        if not isinstance(enabled, bool):
            raise RiskValidationError("enabled must be a boolean")
        return _success(service.set_kill_switch(user_id=username, actor=username, enabled=enabled))
    except (RiskValidationError, CopyTradingSafetyError) as exc:
        return _handle_expected_error(exc)
    except Exception:
        logger.exception("Failed to update copy-trading kill switch")
        return _error("failed to update kill switch", 500)


@copy_trading_webhook_bp.route("/copy-trading/webhook/signal", methods=["POST"])
@limiter.limit("30/minute")
def ingest_mt5_signal():
    """Receive replay-safe MT5 signals using a dedicated shared secret."""
    configured_token = os.getenv("COPY_TRADING_WEBHOOK_TOKEN", "")
    owner = os.getenv("COPY_TRADING_OWNER_USER", "").strip()
    if len(configured_token) < 32 or not owner:
        return _error("copy-trading webhook is not configured", 503)
    supplied_token = request.headers.get("X-Copy-Trading-Token", "")
    if not secrets.compare_digest(configured_token, supplied_token):
        return _error("unauthorized", 401)
    if not _copy_owner_exists(owner):
        return _error("configured copy-trading owner does not exist", 503)
    if not request.is_json:
        return _error("content type must be application/json", 415)
    if request.content_length is None:
        return _error("content length is required", 411)
    if request.content_length > _MAX_WEBHOOK_BYTES:
        return _error("request body exceeds 16 KiB", 413)

    try:
        signal, created = service.create_signal(
            user_id=owner,
            payload=_json_payload(),
            actor="mt5_bridge",
            source_override="mt5",
        )
        if created:
            notify_copy_trading_event(owner, "MT5 signal pending approval", signal)
        return _success({"signal": signal, "created": created}, 201 if created else 200)
    except (
        RiskValidationError,
        CopyTradingKillSwitch,
        CopyTradingSafetyError,
    ) as exc:
        return _handle_expected_error(exc)
    except Exception:
        logger.exception("Failed to ingest MT5 copy-trading signal")
        return _error("failed to ingest signal", 500)
