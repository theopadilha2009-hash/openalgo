"""Regression tests for the paper-only copy-trading state machine."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from flask import Flask, jsonify
from flask_wtf.csrf import CSRFProtect, generate_csrf
from sqlalchemy import inspect
from sqlalchemy.orm import scoped_session, sessionmaker

from database import copy_trading_db as db
from database.engine_factory import create_db_engine
from limiter import limiter
from services.copy_trading_risk import (
    RiskPolicy,
    RiskValidationError,
    SignalCandidate,
    assess_candidate,
)
from services.copy_trading_service import (
    CopyTradingConflict,
    CopyTradingKillSwitch,
    CopyTradingNotFound,
    CopyTradingSafetyError,
    CopyTradingService,
)


@pytest.fixture(autouse=True)
def isolated_copy_trading_database(tmp_path, monkeypatch):
    test_engine = create_db_engine(f"sqlite:///{tmp_path / 'copy-trading.db'}")
    test_session = scoped_session(sessionmaker(autocommit=False, autoflush=False, bind=test_engine))
    original_query = db.Base.__dict__["query"]
    monkeypatch.setattr(db, "engine", test_engine)
    monkeypatch.setattr(db, "db_session", test_session)
    db.Base.query = test_session.query_property()
    db.Base.metadata.create_all(bind=test_engine)
    monkeypatch.setenv("COPY_TRADING_ENABLED", "true")
    monkeypatch.setenv("COPY_TRADING_PAPER_ONLY", "true")
    try:
        yield
    finally:
        test_session.remove()
        test_engine.dispose()
        db.Base.query = original_query


@pytest.fixture
def service():
    return CopyTradingService()


@pytest.fixture
def permissive_policy():
    return RiskPolicy(
        capital=Decimal("100000"),
        risk_per_trade_pct=Decimal("0.5"),
        max_allocation_pct=Decimal("10"),
        minimum_sample_size=30,
        minimum_score=Decimal("60"),
    )


def candidate_payload(event_id="deal-1001"):
    return {
        "source": "manual",
        "source_event_id": event_id,
        "symbol": "PETR4",
        "side": "BUY",
        "entry_price": "30.00",
        "stop_loss": "29.00",
        "take_profit": "32.00",
        "observed_win_rate": "0.75",
        "sample_size": 200,
    }


def test_risk_engine_rejects_invalid_stop_geometry():
    payload = candidate_payload()
    payload["stop_loss"] = "31.00"
    with pytest.raises(RiskValidationError, match="BUY geometry"):
        SignalCandidate.from_mapping(payload)


def test_wilson_adjustment_and_position_size_are_deterministic(permissive_policy):
    assessment = assess_candidate(
        SignalCandidate.from_mapping(candidate_payload()), permissive_policy
    )
    assert assessment.eligible is True
    assert assessment.adjusted_win_rate < Decimal("0.75")
    assert assessment.risk_reward_ratio == Decimal("2.000000")
    assert assessment.suggested_quantity == 333
    assert assessment.score >= Decimal("60")


def test_low_sample_signal_is_persisted_as_blocked(service, permissive_policy):
    payload = candidate_payload()
    payload["sample_size"] = 5
    signal, created = service.create_signal(
        user_id="alice", payload=payload, actor="alice", policy=permissive_policy
    )
    assert created is True
    assert signal["status"] == "blocked"
    assert "below minimum" in signal["block_reason"]
    assert db.db_session.query(db.PaperOrder).count() == 0


def test_signal_replay_is_idempotent(service, permissive_policy):
    first, first_created = service.create_signal(
        user_id="alice",
        payload=candidate_payload(),
        actor="mt5_bridge",
        source_override="mt5",
        policy=permissive_policy,
    )
    second, second_created = service.create_signal(
        user_id="alice",
        payload=candidate_payload(),
        actor="mt5_bridge",
        source_override="mt5",
        policy=permissive_policy,
    )
    assert first_created is True
    assert second_created is False
    assert second["id"] == first["id"]
    assert db.db_session.query(db.CopySignal).count() == 1


def test_complete_paper_lifecycle_never_creates_a_broker_order(service, permissive_policy):
    signal, _ = service.create_signal(
        user_id="alice",
        payload=candidate_payload(),
        actor="alice",
        policy=permissive_policy,
    )
    filled = service.approve_signal(user_id="alice", signal_id=signal["id"], actor="alice")
    assert filled["status"] == "filled"
    assert filled["paper_order"]["paper_order_id"].startswith("PAPER-")
    assert filled["paper_order"]["status"] == "filled"

    with pytest.raises(CopyTradingConflict):
        service.approve_signal(user_id="alice", signal_id=signal["id"], actor="alice")
    assert db.db_session.query(db.PaperOrder).count() == 1

    closed = service.close_position(
        user_id="alice", signal_id=signal["id"], actor="alice", exit_price="31.50"
    )
    assert closed["status"] == "closed"
    assert closed["paper_order"]["status"] == "closed"
    assert Decimal(closed["paper_order"]["gross_pnl"]) == Decimal("499.50000000")
    event_types = {row.event_type for row in db.db_session.query(db.CopyAuditEvent).all()}
    assert {
        "signal_received",
        "analysis_completed",
        "risk_passed",
        "approved",
        "paper_order_filled",
        "paper_position_closed",
    }.issubset(event_types)


def test_rejection_and_ownership_are_enforced(service, permissive_policy):
    signal, _ = service.create_signal(
        user_id="alice",
        payload=candidate_payload(),
        actor="alice",
        policy=permissive_policy,
    )
    with pytest.raises(CopyTradingNotFound):
        service.approve_signal(user_id="bob", signal_id=signal["id"], actor="bob")
    rejected = service.reject_signal(
        user_id="alice", signal_id=signal["id"], actor="alice", reason="manual review"
    )
    assert rejected["status"] == "rejected"
    assert rejected["review_reason"] == "manual review"


def test_kill_switch_blocks_ingestion_and_approval_but_allows_paper_close(
    service, permissive_policy
):
    signal, _ = service.create_signal(
        user_id="alice",
        payload=candidate_payload(),
        actor="alice",
        policy=permissive_policy,
    )
    service.set_kill_switch(user_id="alice", actor="alice", enabled=True)
    with pytest.raises(CopyTradingKillSwitch):
        service.create_signal(
            user_id="alice",
            payload=candidate_payload("deal-1002"),
            actor="alice",
            policy=permissive_policy,
        )
    with pytest.raises(CopyTradingKillSwitch):
        service.approve_signal(user_id="alice", signal_id=signal["id"], actor="alice")

    service.set_kill_switch(user_id="alice", actor="alice", enabled=False)
    filled = service.approve_signal(user_id="alice", signal_id=signal["id"], actor="alice")
    service.set_kill_switch(user_id="alice", actor="alice", enabled=True)
    closed = service.close_position(
        user_id="alice", signal_id=filled["id"], actor="alice", exit_price="29.50"
    )
    assert closed["status"] == "closed"


def test_setting_paper_only_false_disables_the_feature(service, monkeypatch, permissive_policy):
    monkeypatch.setenv("COPY_TRADING_PAPER_ONLY", "false")
    with pytest.raises(CopyTradingSafetyError, match="live execution is not implemented"):
        service.create_signal(
            user_id="alice",
            payload=candidate_payload(),
            actor="alice",
            policy=permissive_policy,
        )


def test_schema_migration_is_idempotent():
    db.init_db()
    db.init_db()
    assert set(db.Base.metadata.tables).issubset(inspect(db.engine).get_table_names())


def test_concurrent_approval_creates_exactly_one_paper_order(service, permissive_policy):
    signal, _ = service.create_signal(
        user_id="alice",
        payload=candidate_payload(),
        actor="alice",
        policy=permissive_policy,
    )
    db.db_session.remove()
    barrier = Barrier(2)

    def approve_once():
        barrier.wait()
        try:
            CopyTradingService().approve_signal(
                user_id="alice", signal_id=signal["id"], actor="alice"
            )
            return "approved"
        except CopyTradingConflict:
            return "conflict"
        finally:
            db.db_session.remove()

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(lambda _: approve_once(), range(2)))

    assert sorted(outcomes) == ["approved", "conflict"]
    assert db.db_session.query(db.PaperOrder).count() == 1


def test_http_contract_enforces_csrf_session_and_webhook_secret(monkeypatch):
    import blueprints.copy_trading as routes

    app = Flask(__name__)
    app.config.update(
        SECRET_KEY="copy-trading-test-secret-that-is-long-enough",
        TESTING=True,
        WTF_CSRF_ENABLED=True,
        RATELIMIT_ENABLED=False,
    )
    csrf = CSRFProtect(app)
    limiter.init_app(app)
    app.register_blueprint(routes.copy_trading_bp)
    app.register_blueprint(routes.copy_trading_webhook_bp)
    csrf.exempt(routes.copy_trading_webhook_bp)
    monkeypatch.setattr(routes, "notify_copy_trading_event", lambda *args, **kwargs: True)
    monkeypatch.setattr(routes, "_copy_owner_exists", lambda username: username == "alice")
    monkeypatch.setenv("DISABLE_SESSION_EXPIRY", "true")

    @app.get("/test-csrf")
    def test_csrf_token():
        return jsonify({"csrf_token": generate_csrf()})

    client = app.test_client()
    with client.session_transaction() as flask_session:
        flask_session.update({"user": "alice"})

    without_csrf = client.post("/copy-trading/api/signals", json=candidate_payload())
    assert without_csrf.status_code == 400

    csrf_token = client.get("/test-csrf").get_json()["csrf_token"]
    created = client.post(
        "/copy-trading/api/signals",
        json=candidate_payload(),
        headers={"X-CSRFToken": csrf_token},
    )
    assert created.status_code == 201
    assert created.get_json()["data"]["signal"]["status"] == "pending_approval"

    monkeypatch.setenv("COPY_TRADING_OWNER_USER", "alice")
    monkeypatch.setenv("COPY_TRADING_WEBHOOK_TOKEN", "t" * 48)
    unauthorized = client.post(
        "/copy-trading/webhook/signal",
        json=candidate_payload("deal-webhook-1"),
        headers={"X-Copy-Trading-Token": "wrong"},
    )
    assert unauthorized.status_code == 401
    webhook_created = client.post(
        "/copy-trading/webhook/signal",
        json=candidate_payload("deal-webhook-1"),
        headers={"X-Copy-Trading-Token": "t" * 48},
    )
    assert webhook_created.status_code == 201
    replay = client.post(
        "/copy-trading/webhook/signal",
        json=candidate_payload("deal-webhook-1"),
        headers={"X-Copy-Trading-Token": "t" * 48},
    )
    assert replay.status_code == 200
    assert replay.get_json()["data"]["created"] is False


def test_webhook_rejects_unreachable_owner_wrong_media_type_and_large_body(monkeypatch):
    import blueprints.copy_trading as routes

    app = Flask(__name__)
    app.config.update(TESTING=True, RATELIMIT_ENABLED=False)
    limiter.init_app(app)
    app.register_blueprint(routes.copy_trading_webhook_bp)
    client = app.test_client()
    token = "t" * 48
    monkeypatch.setenv("COPY_TRADING_OWNER_USER", "missing-owner")
    monkeypatch.setenv("COPY_TRADING_WEBHOOK_TOKEN", token)
    monkeypatch.setattr(routes, "_copy_owner_exists", lambda username: False)

    missing_owner = client.post(
        "/copy-trading/webhook/signal",
        json=candidate_payload(),
        headers={"X-Copy-Trading-Token": token},
    )
    assert missing_owner.status_code == 503

    monkeypatch.setattr(routes, "_copy_owner_exists", lambda username: True)
    wrong_media_type = client.post(
        "/copy-trading/webhook/signal",
        data="not-json",
        headers={"X-Copy-Trading-Token": token, "Content-Type": "text/plain"},
    )
    assert wrong_media_type.status_code == 415
    too_large = client.post(
        "/copy-trading/webhook/signal",
        data=b"{" + (b" " * routes._MAX_WEBHOOK_BYTES) + b"}",
        headers={"X-Copy-Trading-Token": token, "Content-Type": "application/json"},
    )
    assert too_large.status_code == 413


def test_telegram_paper_commands_are_owner_scoped_and_never_call_a_broker(
    monkeypatch, service, permissive_policy
):
    import services.telegram_bot_service as telegram_module

    signal, _ = service.create_signal(
        user_id="alice",
        payload=candidate_payload("telegram-approval"),
        actor="alice",
        policy=permissive_policy,
    )
    linked_username = {"value": "bob"}
    monkeypatch.setattr(
        telegram_module,
        "get_telegram_user",
        lambda telegram_id: {
            "telegram_id": telegram_id,
            "openalgo_username": linked_username["value"],
        },
    )
    monkeypatch.setattr(telegram_module, "log_command", lambda *args, **kwargs: True)
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=991),
        effective_chat=SimpleNamespace(id=991),
        message=SimpleNamespace(reply_text=AsyncMock()),
    )
    context = SimpleNamespace(args=[str(signal["id"])])

    bot = telegram_module.TelegramBotService()
    asyncio.run(bot.cmd_paperapprove(update, context))
    assert db.db_session.query(db.PaperOrder).count() == 0
    assert "signal not found" in update.message.reply_text.await_args.args[0]

    linked_username["value"] = "alice"
    update.message.reply_text.reset_mock()
    asyncio.run(bot.cmd_paperapprove(update, context))

    paper_order = db.db_session.query(db.PaperOrder).one()
    assert paper_order.paper_order_id.startswith("PAPER-")
    assert "PAPER fill created" in update.message.reply_text.await_args.args[0]
    assert not any(
        name in Path(telegram_module.__file__).read_text()
        for name in ("place_order_service", "OrderSend")
    )


def test_copy_notification_uses_existing_executor_instead_of_blocking(monkeypatch):
    import database.telegram_db as telegram_db
    import services.telegram_alert_service as alert_module
    from services.copy_trading_notifier import notify_copy_trading_event

    submissions = []

    class RecordingExecutor:
        def submit(self, function, *args):
            submissions.append((function, args))

    monkeypatch.setattr(
        telegram_db,
        "get_telegram_user_by_username",
        lambda username: {"telegram_id": 771},
    )
    monkeypatch.setattr(alert_module, "alert_executor", RecordingExecutor())
    signal = {
        "id": 4,
        "symbol": "PETR4",
        "side": "BUY",
        "status": "pending_approval",
        "score": "80",
        "suggested_quantity": 10,
    }

    assert notify_copy_trading_event("alice", "pending approval", signal) is True
    assert len(submissions) == 1
    assert submissions[0][1][0] == 771
    assert "/paperapprove 4" in submissions[0][1][1]


def test_mt5_bridge_persists_before_delivery_and_only_dequeues_after_outcome():
    bridge = (
        Path(__file__).parents[1] / "integrations/mt5/CopyTradingSignalBridge.mq5"
    ).read_text()

    assert "OrderSend" not in bridge
    assert "FileMove(" in bridge
    assert "if(queueDirty && !SaveQueue())" in bridge
    assert "DeliveryResult result = SendDealSignal(dealTicket);" in bridge
    assert "if(result == DELIVERY_OK)" in bridge
    assert bridge.index("DeliveryResult result") < bridge.index(
        "RemoveQueueHead();", bridge.index("DeliveryResult result")
    )
    assert "retry_limit_reached" in bridge
