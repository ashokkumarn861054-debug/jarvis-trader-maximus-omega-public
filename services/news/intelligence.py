"""News & Event Intelligence: ingestion, deduplication, sentiment scoring, calendar impact & event-risk warnings."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

ImpactLevel = Literal["HIGH", "MEDIUM", "LOW"]
ProvenanceTag = Literal["confirmed_release", "provider_estimate", "ai_interpretation", "demo_fixture"]

_BULLISH_WORDS = frozenset({"hawkish", "growth", "beat", "surge", "rally", "strong", "expansion", "upgrade"})
_BEARISH_WORDS = frozenset(
    {"dovish", "recession", "miss", "plunge", "crash", "weak", "contraction", "downgrade", "inflation_shock"}
)


class NewsItem(BaseModel):
    item_id: str
    headline: str
    source: str
    published_at: datetime
    currencies: list[str] = Field(default_factory=list)
    impact: ImpactLevel = "MEDIUM"
    provenance: ProvenanceTag = "demo_fixture"
    sentiment_score: float = Field(default=0.0, ge=-1.0, le=1.0)
    sentiment_label: Literal["bullish", "bearish", "neutral"] = "neutral"


class EconomicCalendarEvent(BaseModel):
    event_id: str
    title: str
    currency: str
    scheduled_at: datetime
    impact: ImpactLevel
    provenance: ProvenanceTag = "provider_estimate"


class EventIntelligenceSummary(BaseModel):
    instrument: str
    items_evaluated: int
    duplicates_filtered: int
    aggregate_sentiment: float
    high_impact_event_risk: bool
    warnings: list[str] = Field(default_factory=list)
    news: list[NewsItem] = Field(default_factory=list)
    upcoming_events: list[EconomicCalendarEvent] = Field(default_factory=list)
    external_feed_configured: bool = False


class NewsAndEventService:
    """Evaluates financial news & economic calendar events with strict provenance and deduplication."""

    def __init__(self, news_api_key: str | None = None) -> None:
        self.news_api_key = news_api_key
        self._ingested_news: list[NewsItem] = []
        self._calendar: list[EconomicCalendarEvent] = []

    def score_sentiment(self, text: str) -> tuple[float, Literal["bullish", "bearish", "neutral"]]:
        words = {w.strip(".,!?:;()[]").lower() for w in text.split()}
        bull = len(words & _BULLISH_WORDS)
        bear = len(words & _BEARISH_WORDS)
        if bull == bear:
            return 0.0, "neutral"
        score = max(-1.0, min(1.0, (bull - bear) / max(bull + bear, 1)))
        label: Literal["bullish", "bearish", "neutral"] = "bullish" if score > 0 else "bearish"
        return round(score, 3), label

    def ingest_items(
        self,
        raw_items: list[dict[str, object]],
        provenance: ProvenanceTag = "confirmed_release",
    ) -> tuple[int, int]:
        """Validate timestamps, deduplicate by headline+source hash, and score sentiment."""
        seen_hashes = {
            hashlib.sha256(f"{n.source.lower()}|{n.headline.lower()}".encode()).hexdigest() for n in self._ingested_news
        }
        added = 0
        dups = 0
        for raw in raw_items:
            headline = str(raw.get("headline", "")).strip()
            source = str(raw.get("source", "unknown")).strip()
            if not headline:
                continue
            key = hashlib.sha256(f"{source.lower()}|{headline.lower()}".encode()).hexdigest()
            if key in seen_hashes:
                dups += 1
                continue
            seen_hashes.add(key)
            pub = raw.get("published_at")
            ts = pub if isinstance(pub, datetime) else datetime.now(UTC)
            score, label = self.score_sentiment(headline)
            raw_ccy = raw.get("currencies", [])
            ccy_list = [str(c).upper() for c in raw_ccy] if isinstance(raw_ccy, list) else []
            raw_imp = str(raw.get("impact", "MEDIUM")).upper()
            imp: ImpactLevel = raw_imp if raw_imp in ("HIGH", "MEDIUM", "LOW") else "MEDIUM"  # type: ignore[assignment]
            self._ingested_news.append(
                NewsItem(
                    item_id=f"news_{key[:12]}",
                    headline=headline,
                    source=source,
                    published_at=ts,
                    currencies=ccy_list,
                    impact=imp,
                    provenance=provenance,
                    sentiment_score=score,
                    sentiment_label=label,
                )
            )
            added += 1
        return added, dups

    def add_calendar_event(self, event: EconomicCalendarEvent) -> None:
        self._calendar.append(event)

    def summarize_for_instrument(self, instrument: str) -> EventIntelligenceSummary:
        sym = instrument.upper()
        ccys = {sym[:3], sym[3:]} if len(sym) == 6 else {sym}
        relevant_news = [n for n in self._ingested_news if not n.currencies or bool(set(n.currencies) & ccys)]
        relevant_events = [e for e in self._calendar if e.currency.upper() in ccys]

        high_risk = any(n.impact == "HIGH" for n in relevant_news) or any(e.impact == "HIGH" for e in relevant_events)
        warnings: list[str] = []
        if not self.news_api_key and not relevant_news:
            warnings.append("External financial news API key not configured; no live news feed active.")
        if high_risk:
            warnings.append(f"HIGH-IMPACT macro event risk detected for {sym}; tighten exposure or WAIT.")

        agg_sent = (
            round(sum(n.sentiment_score for n in relevant_news) / len(relevant_news), 3) if relevant_news else 0.0
        )
        return EventIntelligenceSummary(
            instrument=sym,
            items_evaluated=len(relevant_news),
            duplicates_filtered=0,
            aggregate_sentiment=agg_sent,
            high_impact_event_risk=high_risk,
            warnings=warnings,
            news=relevant_news[-10:],
            upcoming_events=relevant_events[-10:],
            external_feed_configured=bool(self.news_api_key),
        )
