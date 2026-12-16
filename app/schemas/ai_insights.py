"""Request/response contracts for the AI intelligence endpoints. Every response is {result, meta, data}."""
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

Confidence = Literal["High", "Medium", "Low"]
DISCLAIMER = "AI-generated information for research and educational purposes only. Not investment advice."
Short = Field(default_factory=list, max_length=12)


class Lenient(BaseModel):
    """Model output: unknown keys are ignored (models add extras), but known keys are strictly typed."""
    model_config = ConfigDict(extra="ignore", str_max_length=1200)


class Meta(BaseModel):
    model: str
    provider: str
    generated_at: str
    data_timestamp: str | None = None
    confidence: Confidence = "Medium"
    warnings: list[str] = []
    unverified_numbers: list[str] = []  # figures in the AI text that do not appear in the supplied data
    sources: list[str] = []
    disclaimer: str = DISCLAIMER
    cached: bool = False


T = TypeVar("T")


class Envelope(BaseModel, Generic[T]):
    result: T
    meta: Meta
    data: dict | None = None  # figures computed by code (never by the model), shown next to the AI text


class AiRequest(BaseModel):
    regenerate: bool = False  # bypass the cache (rate-limited by a per-user cooldown)


# ---- A. financial ----
class FinancialRequest(AiRequest):
    symbol: str = Field(min_length=1, max_length=15)
    period: Literal["annual", "quarterly"] = "annual"
    limit: int = Field(5, ge=2, le=8)


class FinancialAskRequest(FinancialRequest):
    question: str = Field(min_length=3, max_length=300)


class MetricNote(Lenient):
    metric: str
    reported: str  # what the data says (facts, with period)
    interpretation: str  # the model's reading (opinion)


class FinancialAnalysis(Lenient):
    overall_assessment: Literal["Strong", "Moderately Strong", "Mixed", "Moderately Weak", "Weak", "Insufficient Data"]
    summary: str
    strengths: list[str] = Short
    risks: list[str] = Short
    metrics_analysis: list[MetricNote] = Short
    missing_data: list[str] = Short
    confidence: Confidence = "Medium"


class FigureRef(Lenient):
    label: str
    value: str
    period: str | None = None


class FinancialAnswer(Lenient):
    answer: str
    supporting_figures: list[FigureRef] = Short
    limitations: list[str] = Short
    answerable: bool = True
    confidence: Confidence = "Medium"


# ---- B. news / events ----
class NewsItemIn(BaseModel):
    id: str = Field(max_length=80)
    headline: str = Field(max_length=300)
    summary: str | None = Field(default=None, max_length=1500)
    publisher: str | None = Field(default=None, max_length=80)
    publishedAt: int | None = None
    relatedSymbols: list[str] = Field(default_factory=list, max_length=10)


class NewsSentimentRequest(AiRequest):
    articles: list[NewsItemIn] = Field(min_length=1, max_length=12)


class ArticleTag(Lenient):
    id: str
    sentiment: Literal["Bullish", "Bearish", "Neutral", "Mixed"]
    primary_ticker: str | None = None
    affected_tickers: list[str] = Field(default_factory=list, max_length=8)
    related_companies: list[str] = Field(default_factory=list, max_length=8)
    affected_sectors: list[str] = Field(default_factory=list, max_length=6)
    asset_classes: list[str] = Field(default_factory=list, max_length=4)
    impact: str
    confidence: Confidence = "Medium"
    reasons: list[str] = Field(default_factory=list, max_length=5)


class NewsSentiment(Lenient):
    items: list[ArticleTag]
    note: str = "Sentiment describes the article's content, not realised market performance."


class NewsBriefingRequest(AiRequest):
    window: Literal["today", "24h", "7d"] = "24h"
    watchlist: list[str] = Field(default_factory=list, max_length=20)


class NewsBriefing(Lenient):
    global_summary: str
    watchlist_summary: str | None = None
    key_developments: list[str] = Short
    bullish_themes: list[str] = Short
    bearish_themes: list[str] = Short
    sector_developments: list[str] = Short
    upcoming_events: list[str] = Short
    limitations: list[str] = Short


class EventIn(BaseModel):
    kind: Literal["economic", "corporate_action", "ipo", "dividend"] = "economic"
    name: str = Field(max_length=200)
    country: str | None = Field(default=None, max_length=60)
    category: str | None = Field(default=None, max_length=60)
    date: str | None = Field(default=None, max_length=40)
    previous: str | None = Field(default=None, max_length=40)
    forecast: str | None = Field(default=None, max_length=40)
    actual: str | None = Field(default=None, max_length=40)
    unit: str | None = Field(default=None, max_length=20)
    description: str | None = Field(default=None, max_length=800)
    symbol: str | None = Field(default=None, max_length=15)


class EventExplainRequest(AiRequest):
    event: EventIn


class EventExplanation(Lenient):
    what_it_is: str
    expected_vs_actual: str
    surprise: str
    market_implications: list[str] = Short
    caveats: list[str] = Short


# ---- C. technical ----
class TechnicalRequest(AiRequest):
    symbol: str = Field(min_length=1, max_length=15)
    timeframe: str = Field("1D", max_length=4)


class KeyLevel(Lenient):
    label: str
    price: float
    kind: Literal["support", "resistance", "order_block", "fvg", "liquidity", "other"] = "other"


class Scenario(Lenient):
    name: str
    description: str
    invalidation: str


class TechnicalExplanation(Lenient):
    trend: Literal["Bullish", "Bearish", "Neutral"]
    summary: str
    indicator_confluence: str = ""
    bullish_factors: list[str] = Short
    bearish_factors: list[str] = Short
    smc_observations: list[str] = Short
    key_levels: list[KeyLevel] = Short
    scenarios: list[Scenario] = Field(default_factory=list, max_length=4)
    invalidation_conditions: list[str] = Short
    confidence: Confidence = "Medium"


# ---- D. strategy ----
class StrategyBuildRequest(AiRequest):
    description: str = Field(min_length=5, max_length=600)
    symbol: str | None = Field(default=None, max_length=15)


class ConditionExplain(Lenient):
    part: str  # the user's words
    maps_to: str  # what the engine will actually do
    supported: bool = True


class StrategyDraft(Lenient):
    status: Literal["ok", "needs_clarification", "unsupported"]
    name: str = ""
    strategy_id: str | None = None
    exit_id: str | None = None
    symbol: str | None = None
    cost_profile: str | None = None
    explanation: list[ConditionExplain] = Short
    clarifying_questions: list[str] = Field(default_factory=list, max_length=4)
    unsupported_parts: list[str] = Short
    assumptions: list[str] = Short


class CritiqueRequest(AiRequest):
    symbol: str = Field(min_length=1, max_length=15)
    strategy: str = Field(max_length=40)
    exit: str = Field(max_length=40)
    cost: str | None = Field(default=None, max_length=30)
    cost_bps: float | None = Field(default=None, ge=0, le=500)
    capital: float = Field(100_000, gt=0, le=1e9)


class BacktestCritique(Lenient):
    summary: str
    strengths: list[str] = Short
    weaknesses: list[str] = Short
    risk_observations: list[str] = Short
    overfitting_indicators: list[str] = Short
    market_condition_sensitivity: list[str] = Short
    further_testing: list[str] = Short
    confidence: Confidence = "Medium"


# ---- E/H. options ----
class OptionsRequest(AiRequest):
    underlying: str = Field(min_length=1, max_length=15)
    expiration: int | None = None
    compare_expirations: list[int] = Field(default_factory=list, max_length=2)


class OptionsInsights(Lenient):
    summary: str
    put_call_positioning: list[str] = Short
    oi_concentration: list[str] = Short
    iv_observations: list[str] = Short
    liquidity: list[str] = Short
    volume_vs_oi: list[str] = Short
    expiration_notes: list[str] = Short
    risk_and_volatility: list[str] = Short
    data_caveats: list[str] = Short
    confidence: Confidence = "Medium"


# ---- F/G. market pulse / intelligence ----
class SectorIn(BaseModel):
    sector: str = Field(max_length=40)
    changePct: float = Field(ge=-100, le=1000)
    count: int | None = Field(default=None, ge=0, le=5000)
    expectedCount: int | None = Field(default=None, ge=0, le=5000)
    weightPct: float | None = Field(default=None, ge=0, le=100)
    asOf: int | None = Field(default=None, ge=0)


class ConstituentIn(BaseModel):
    symbol: str = Field(max_length=20)
    sector: str | None = Field(default=None, max_length=40)
    price: float | None = None
    changePct: float = Field(ge=-100, le=1000)
    volume: float | None = Field(default=None, ge=0)
    prevClose: float | None = None


class PulseRequest(AiRequest):
    watchlist: list[str] = Field(default_factory=list, max_length=20)
    sectors: list[SectorIn] = Field(default_factory=list, max_length=30)  # as shown on the dashboard (derived from live quotes)
    advancers: int | None = Field(default=None, ge=0, le=5000)
    decliners: int | None = Field(default=None, ge=0, le=5000)
    unchanged: int | None = Field(default=None, ge=0, le=5000)
    total_constituents: int | None = Field(default=None, ge=0, le=5000)
    missing_constituents: int | None = Field(default=None, ge=0, le=5000)
    constituents: list[ConstituentIn] = Field(default_factory=list, max_length=25)
    universe: str | None = Field(default=None, max_length=60)
    is_approximate_universe: bool | None = None
    coverage_note: str | None = Field(default=None, max_length=120)


class MarketPulse(Lenient):
    overview: str = ""
    bullish_themes: list[str] = Short
    bearish_themes: list[str] = Short
    strongest_sectors: list[str] = Short
    weakest_sectors: list[str] = Short
    upcoming_events: list[str] = Short
    limitations: list[str] = Short
    confidence: Confidence = "Medium"


class IntelligenceBriefing(Lenient):
    summary: str
    trend_summary: list[str] = Short
    sector_intelligence: list[str] = Short
    cross_asset_observations: list[str] = Short
    key_news_and_events: list[str] = Short
    watchlist_intelligence: list[str] = Short
    limitations: list[str] = Short
    confidence: Confidence = "Medium"


# ---- I. portfolio ----
class HoldingIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=15)
    quantity: float = Field(gt=0, le=1e12)
    cost_basis: float | None = Field(default=None, gt=0, le=1e9)  # per share, optional


class PortfolioRequest(AiRequest):
    holdings: list[HoldingIn] = Field(min_length=1, max_length=40)


class PortfolioAnalysis(Lenient):
    summary: str
    allocation_observations: list[str] = Short
    concentration_risks: list[str] = Short
    diversification: list[str] = Short
    performance_notes: list[str] = Short
    scenario_risks: list[str] = Short
    limitations: list[str] = Short
    confidence: Confidence = "Medium"


# ---- J. alerts ----
AlertCondition = Literal["price_above", "price_below", "crosses_above_sma", "crosses_below_sma", "rsi_above", "rsi_below",
                         "day_change_pct_above", "day_change_pct_below"]


class AlertParseRequest(AiRequest):
    text: str = Field(min_length=5, max_length=300)


class AlertSpec(BaseModel):
    """What the validator accepts. Nothing outside these fields is ever stored or executed."""
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(min_length=1, max_length=15, pattern=r"^[A-Za-z0-9.\-^=]+$")
    condition: AlertCondition
    value: float | None = Field(default=None, ge=-1e9, le=1e9)  # price level, RSI level or % change
    period: int | None = Field(default=None, ge=2, le=400)  # SMA length
    timeframe: Literal["1D"] = "1D"


class AlertDraft(Lenient):
    status: Literal["ok", "needs_clarification", "unsupported"]
    alert: dict | None = None
    explanation: str = ""
    clarifying_questions: list[str] = Field(default_factory=list, max_length=3)
    unsupported_parts: list[str] = Short
