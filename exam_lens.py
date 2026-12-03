"""Offline probability routing for binary forecasting."""

from dataclasses import dataclass
from datetime import datetime
import math


EXTERNAL_MARKETS = frozenset({"Kalshi", "Manifold", "Polymarket"})

# 資格錨點（Claude 加）：沒有可用市場價時，模型的閉卷判斷只算「假說」，
# 只准把基準率錨點推動一部分（對數勝算上）。權重之後交給錯題本按模型學。
QUALIFICATION_WEIGHT = {"observed_new": 1.0, "derived": 0.75, "hypothesis": 0.5, "unknown": 0.0}


def _logit(p):
    p = min(max(p, .01), .99)
    return math.log(p / (1 - p))


def anchored(model_probability, base_rate, qualification):
    if base_rate is None:
        return model_probability
    if model_probability is None:
        return min(max(base_rate, .01), .99)
    w = QUALIFICATION_WEIGHT[qualification]
    x = _logit(base_rate) + w * (_logit(model_probability) - _logit(base_rate))
    return min(max(1 / (1 + math.exp(-x)), .01), .99)


@dataclass(frozen=True)
class Contract:
    question_id: str
    criteria_fingerprint: str
    deadline: datetime


@dataclass(frozen=True)
class MarketQuote:
    """A quote already matched to a contract and read from its original source."""

    contract: Contract
    platform: str
    original_id: str
    observed_at: datetime
    yes_probability: float


@dataclass(frozen=True)
class OfficialOutcome:
    """A settled result checked by the caller against the exact resolution criteria."""

    contract: Contract
    record_url: str
    available_at: datetime
    yes: bool


@dataclass(frozen=True)
class Decision:
    probability: float | None
    route: str
    sources: tuple[str, ...] = ()
    tension: bool = False


def decide(
    contract: Contract,
    as_of: datetime,
    model_probability: float | None,
    *,
    market_quotes: tuple[MarketQuote, ...] = (),
    official_outcomes: tuple[OfficialOutcome, ...] = (),
    enabled: bool = False,
    base_rate: float | None = None,
    qualification: str = "hypothesis",
) -> Decision:
    """Use validated inputs only. The supplied model probability is a judgment."""
    if model_probability is not None and not 0 <= model_probability <= 1:
        raise ValueError("Model probability must be between 0 and 1")
    if not enabled:
        return Decision(model_probability, "model")
    if qualification not in QUALIFICATION_WEIGHT:
        raise ValueError("Unknown qualification")
    model = Decision(anchored(model_probability, base_rate, qualification),
                     "model" if base_rate is None else "anchored_model")

    results = [
        record for record in official_outcomes
        if record.contract == contract and record.available_at <= as_of and record.record_url
        and type(record.yes) is bool
    ]
    outcomes = {record.yes for record in results}
    if results:
        sources = tuple(sorted({record.record_url for record in results}))
        if len(outcomes) == 1:
            return Decision(float(next(iter(outcomes))), "official_outcome", sources)
        return Decision(model.probability, "model", sources, tension=True)

    eligible = [
        quote for quote in market_quotes
        if quote.contract == contract and quote.platform in EXTERNAL_MARKETS
        and quote.original_id and quote.observed_at <= as_of
        and quote.observed_at <= contract.deadline and 0 <= quote.yes_probability <= 1
    ]
    latest = {}
    for quote in eligible:
        key = (quote.platform, quote.original_id)
        latest[key] = max(quote.observed_at, latest.get(key, quote.observed_at))

    current = [
        quote for quote in eligible
        if quote.observed_at == latest[quote.platform, quote.original_id]
    ]
    prices = {quote.yes_probability for quote in current}
    sources = tuple(sorted({f"{quote.platform}:{quote.original_id}" for quote in current}))
    if len(prices) == 1:
        return Decision(next(iter(prices)), "market", sources)
    if current:
        return Decision(model.probability, "model", sources, tension=True)
    return model
