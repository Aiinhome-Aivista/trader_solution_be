from typing import Literal

from pydantic import BaseModel, Field

NumericField = Literal["price", "changePct", "volumeM", "fromHigh52"]


class ScreenRequest(BaseModel):
    question: str = Field(min_length=2, max_length=300)
    sectors: list[str] = Field(default_factory=list, max_length=40)
    countries: list[str] = Field(default_factory=lambda: ["United States", "India"], max_length=40)


class ScreenRule(BaseModel):
    field: Literal["price", "changePct", "volumeM", "fromHigh52", "sector", "country"]
    op: Literal[">", "<", "="]
    value: str  # numeric fields hold a number as text, the same shape the Screener page uses


class ScreenSort(BaseModel):
    field: NumericField
    dir: Literal["asc", "desc"] = "desc"


class ScreenSpec(BaseModel):
    engine: Literal["llm"] = "llm"
    join: Literal["AND", "OR"] = "AND"
    rules: list[ScreenRule] = Field(default_factory=list, max_length=6)
    sort: ScreenSort | None = None
    limit: int = Field(default=15, ge=1, le=50)
    explain: str = Field(default="", max_length=200)


class NarrateRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=15)


class NarrateResponse(BaseModel):
    text: str
    warnings: list[str] = Field(default_factory=list)  # figures in `text` that are not in the underlying facts
    provider: str
    model: str
    cached: bool = False
