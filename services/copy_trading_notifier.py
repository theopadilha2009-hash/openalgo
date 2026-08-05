"""Best-effort Telegram notifications for committed copy-trading events."""

from utils.logging import get_logger

logger = get_logger(__name__)


def notify_copy_trading_event(username: str, event_type: str, signal: dict) -> bool:
    """Notify a linked Telegram user without affecting the persisted workflow."""
    try:
        from database.telegram_db import get_telegram_user_by_username
        from services.telegram_alert_service import telegram_alert_service

        telegram_user = get_telegram_user_by_username(username)
        if not telegram_user:
            logger.debug(f"Copy trading notification skipped for {username}: Telegram not linked")
            return False

        order = signal.get("paper_order") or {}
        lines = [
            "Copy Trading - Paper Only",
            f"Event: {event_type}",
            f"Signal: {signal.get('id')}",
            f"Symbol: {signal.get('symbol')}",
            f"Side: {signal.get('side')}",
            f"Status: {signal.get('status')}",
            f"Score: {signal.get('score')}",
            f"Quantity: {signal.get('suggested_quantity')}",
        ]
        if order.get("paper_order_id"):
            lines.append(f"Paper order: {order['paper_order_id']}")
        if order.get("gross_pnl") is not None:
            lines.append(f"Paper PnL: {order['gross_pnl']}")
        return telegram_alert_service.send_alert_sync(
            telegram_user["telegram_id"], "\n".join(lines)
        )
    except Exception:
        logger.exception(f"Copy trading notification failed for event {event_type}")
        return False
