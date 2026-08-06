"""Deterministic risk analysis for the paper-only copy-trading workflow."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal, InvalidOperation


class RiskValidationError(ValueError):
    """Raised when a candidate cannot be evaluated safely."""


_SYMBOL_PATTERN = re.compile(r"^[A-Z0-9._-]{1,32}$")
_MONEY_QUANTUM = Decimal("0.00000001")


def _as_decimal(value: object, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise RiskValidationError(f"{field} must be a finite number") from exc
    if not result.is_finite():
        raise RiskValidationError(f"{field} must be a finite number")
    return result


@dataclass(frozen=True)
class RiskPolicy:
    capital: Decimal = Decimal("100000")
    risk_per_trade_pct: Decimal = Decimal("0.50")
    max_allocation_pct: Decimal = Decimal("10")
    minimum_sample_size: int = 30
    minimum_score: Decimal = Decimal("60")

    @classmethod
    def from_mapping(cls, data: dict[str, object] | None) -> RiskPolicy:
        values = data or {}
        try:
            minimum_sample_size = int(values.get("minimum_sample_size", 30))
        except (TypeError, ValueError) as exc:
            raise RiskValidationError("minimum_sample_size must be an integer") from exc
        policy = cls(
            capital=_as_decimal(values.get("capital", "100000"), "capital"),
            risk_per_trade_pct=_as_decimal(
                values.get("risk_per_trade_pct", "0.50"), "risk_per_trade_pct"
            ),
            max_allocation_pct=_as_decimal(
                values.get("max_allocation_pct", "10"), "max_allocation_pct"
            ),
            minimum_sample_size=minimum_sample_size,
            minimum_score=_as_decimal(values.get("minimum_score", "60"), "minimum_score"),
        )
        if policy.capital <= 0 or policy.capital > Decimal("100000000000"):
            raise RiskValidationError("capital must be greater than zero and within the limit")
        if not Decimal("0.01") <= policy.risk_per_trade_pct <= Decimal("5"):
            raise RiskValidationError("risk_per_trade_pct must be between 0.01 and 5")
        if not Decimal("0.10") <= policy.max_allocation_pct <= Decimal("100"):
            raise RiskValidationError("max_allocation_pct must be between 0.10 and 100")
        if not 1 <= policy.minimum_sample_size <= 1_000_000:
            raise RiskValidationError("minimum_sample_size must be between 1 and 1000000")
        if not Decimal("0") <= policy.minimum_score <= Decimal("100"):
            raise RiskValidationError("minimum_score must be between 0 and 100")
        return policy


@dataclass(frozen=True)
class SignalCandidate:
    symbol: str
    side: str
    entry_price: Decimal
    stop_loss: Decimal
    take_profit: Decimal
    observed_win_rate: Decimal
    sample_size: int

    @classmethod
    def from_mapping(cls, data: dict[str, object]) -> SignalCandidate:
        symbol = str(data.get("symbol", "")).strip().upper()
        side = str(data.get("side", "")).strip().upper()
        if not _SYMBOL_PATTERN.fullmatch(symbol):
            raise RiskValidationError("symbol must contain only A-Z, 0-9, dot, dash or underscore")
        if side not in {"BUY", "SELL"}:
            raise RiskValidationError("side must be BUY or SELL")

        entry_price = _as_decimal(data.get("entry_price"), "entry_price")
        stop_loss = _as_decimal(data.get("stop_loss"), "stop_loss")
        take_profit = _as_decimal(data.get("take_profit"), "take_profit")
        observed_win_rate = _as_decimal(data.get("observed_win_rate"), "observed_win_rate")
        try:
            sample_size = int(data.get("sample_size", 0))
        except (TypeError, ValueError) as exc:
            raise RiskValidationError("sample_size must be an integer") from exc

        for name, value in (
            ("entry_price", entry_price),
            ("stop_loss", stop_loss),
            ("take_profit", take_profit),
        ):
            if value <= 0 or value > Decimal("100000000"):
                raise RiskValidationError(f"{name} must be greater than zero and within the limit")
        if not Decimal("0") <= observed_win_rate <= Decimal("1"):
            raise RiskValidationError("observed_win_rate must be between 0 and 1")
        if not 1 <= sample_size <= 1_000_000:
            raise RiskValidationError("sample_size must be between 1 and 1000000")

        if side == "BUY" and not stop_loss < entry_price < take_profit:
            raise RiskValidationError("BUY geometry requires stop_loss < entry_price < take_profit")
        if side == "SELL" and not take_profit < entry_price < stop_loss:
            raise RiskValidationError("SELL geometry requires take_profit < entry_price < stop_loss")

        return cls(
            symbol=symbol,
            side=side,
            entry_price=entry_price.quantize(_MONEY_QUANTUM),
            stop_loss=stop_loss.quantize(_MONEY_QUANTUM),
            take_profit=take_profit.quantize(_MONEY_QUANTUM),
            observed_win_rate=observed_win_rate,
            sample_size=sample_size,
        )


@dataclass(frozen=True)
class RiskAssessment:
    adjusted_win_rate: Decimal
    risk_reward_ratio: Decimal
    expected_value: Decimal
    score: Decimal
    suggested_quantity: int
    risk_budget: Decimal
    allocation_cap: Decimal
    eligible: bool
    block_reasons: tuple[str, ...]


def _wilson_lower_bound(rate: Decimal, sample_size: int) -> Decimal:
    probability = float(rate)
    z = 1.96
    denominator = 1 + (z * z / sample_size)
    centre = probability + (z * z / (2 * sample_size))
    margin = z * math.sqrt(
        (probability * (1 - probability) / sample_size) + (z * z / (4 * sample_size**2))
    )
    return Decimal(str(max(0.0, (centre - margin) / denominator)))


def assess_candidate(candidate: SignalCandidate, policy: RiskPolicy) -> RiskAssessment:
    loss_per_unit = abs(candidate.entry_price - candidate.stop_loss)
    gain_per_unit = abs(candidate.take_profit - candidate.entry_price)
    risk_reward_ratio = gain_per_unit / loss_per_unit
    adjusted_win_rate = _wilson_lower_bound(
        candidate.observed_win_rate, candidate.sample_size
    )
    expected_value = adjusted_win_rate * risk_reward_ratio - (Decimal("1") - adjusted_win_rate)

    probability_component = adjusted_win_rate * Decimal("100")
    reward_component = min(risk_reward_ratio / Decimal("3"), Decimal("1")) * Decimal("100")
    sample_component = min(Decimal(candidate.sample_size) / Decimal("100"), Decimal("1")) * Decimal(
        "100"
    )
    score = (
        probability_component * Decimal("0.55")
        + reward_component * Decimal("0.30")
        + sample_component * Decimal("0.15")
    )

    risk_budget = policy.capital * policy.risk_per_trade_pct / Decimal("100")
    allocation_cap = policy.capital * policy.max_allocation_pct / Decimal("100")
    risk_quantity = int((risk_budget / loss_per_unit).to_integral_value(rounding=ROUND_FLOOR))
    allocation_quantity = int(
        (allocation_cap / candidate.entry_price).to_integral_value(rounding=ROUND_FLOOR)
    )
    suggested_quantity = max(0, min(risk_quantity, allocation_quantity))

    reasons: list[str] = []
    if candidate.sample_size < policy.minimum_sample_size:
        reasons.append(
            f"sample_size {candidate.sample_size} is below minimum {policy.minimum_sample_size}"
        )
    if expected_value <= 0:
        reasons.append("confidence-adjusted expected value is not positive")
    if score < policy.minimum_score:
        reasons.append(f"score {score:.2f} is below minimum {policy.minimum_score:.2f}")
    if suggested_quantity < 1:
        reasons.append("risk and allocation limits produce zero quantity")

    return RiskAssessment(
        adjusted_win_rate=adjusted_win_rate.quantize(Decimal("0.000001")),
        risk_reward_ratio=risk_reward_ratio.quantize(Decimal("0.000001")),
        expected_value=expected_value.quantize(Decimal("0.000001")),
        score=score.quantize(Decimal("0.01")),
        suggested_quantity=suggested_quantity,
        risk_budget=risk_budget.quantize(Decimal("0.01")),
        allocation_cap=allocation_cap.quantize(Decimal("0.01")),
        eligible=not reasons,
        block_reasons=tuple(reasons),
    )
