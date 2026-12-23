"""Advanced AI: MoE capability routing, semantic cache, RAG playbook, hallucination gate, calibration."""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np

Modality = Literal["text_reasoning", "multimodal_vision", "structured_extraction"]


def _embed_text(text: str, dim: int = 64) -> np.ndarray:
    """Deterministic lightweight hashed character/word n-gram embedding (zero external API required)."""
    vec = np.zeros(dim, dtype=float)
    tokens = re.findall(r"[a-z0-9_]+", text.lower())
    for tok in tokens:
        idx = sum(ord(c) * (i + 1) for i, c in enumerate(tok)) % dim
        vec[idx] += 1.0
    norm = float(np.linalg.norm(vec))
    return vec / norm if norm > 1e-12 else vec


@dataclass(frozen=True)
class ModelCapabilityProfile:
    provider: str
    model: str
    modalities: frozenset[Modality]
    max_context_tokens: int
    cost_per_1k_tokens: float
    configured: bool


class CapabilityAwareMoERouter:
    """Mixture-of-Experts-inspired router that never assumes every model supports every modality."""

    def __init__(self, profiles: list[ModelCapabilityProfile]) -> None:
        self.profiles = profiles

    def select_expert(self, modality: Modality, prefer_low_cost: bool = True) -> ModelCapabilityProfile:
        candidates = [p for p in self.profiles if modality in p.modalities and p.configured]
        if not candidates:
            # Always fall back to deterministic local capability
            return ModelCapabilityProfile(
                provider="deterministic_local",
                model="jarvis-rule-synthesizer-v2",
                modalities=frozenset({"text_reasoning", "structured_extraction"}),
                max_context_tokens=16000,
                cost_per_1k_tokens=0.0,
                configured=True,
            )
        if prefer_low_cost:
            candidates.sort(key=lambda p: (p.cost_per_1k_tokens, -p.max_context_tokens))
        else:
            candidates.sort(key=lambda p: (-p.max_context_tokens, p.cost_per_1k_tokens))
        return candidates[0]


@dataclass
class _CacheEntry:
    vector: np.ndarray
    response: dict[str, Any]
    expires_at: float


class SemanticCache:
    """Cosine-similarity semantic cache with explicit TTL and invalidation."""

    def __init__(self, similarity_threshold: float = 0.96, ttl_seconds: int = 300) -> None:
        self.similarity_threshold = similarity_threshold
        self.ttl_seconds = ttl_seconds
        self._entries: list[_CacheEntry] = []
        self.hits = 0
        self.misses = 0

    def get(self, query_text: str) -> dict[str, Any] | None:
        now = time.monotonic()
        self._entries = [e for e in self._entries if e.expires_at > now]
        q_vec = _embed_text(query_text)
        best_sim = -1.0
        best_resp: dict[str, Any] | None = None
        for entry in self._entries:
            sim = float(np.dot(q_vec, entry.vector))
            if sim > best_sim:
                best_sim = sim
                best_resp = entry.response
        if best_sim >= self.similarity_threshold and best_resp is not None:
            self.hits += 1
            return best_resp
        self.misses += 1
        return None

    def put(self, query_text: str, response: dict[str, Any]) -> None:
        self._entries.append(
            _CacheEntry(
                vector=_embed_text(query_text),
                response=response,
                expires_at=time.monotonic() + self.ttl_seconds,
            )
        )
        if len(self._entries) > 256:
            self._entries = self._entries[-256:]

    def invalidate_all(self) -> None:
        self._entries.clear()


@dataclass(frozen=True)
class PlaybookDocument:
    doc_id: str
    title: str
    content: str


class TradingPlaybookRAG:
    """In-memory vector RAG store over verified risk & market-structure playbooks."""

    DEFAULT_DOCS: tuple[PlaybookDocument, ...] = (
        PlaybookDocument(
            "pb_risk_01",
            "Capital Preservation & Mandatory Stop-Loss",
            "Never risk more than 2% of account equity per trade. Stop-loss is mandatory and "
            "must be placed beyond structural invalidation, never tightened arbitrarily.",
        ),
        PlaybookDocument(
            "pb_regime_02",
            "Regime-Conditioned Strategy Selection",
            "In trending regimes (Hurst > 0.55), favor pullback continuation along EMA20/EMA50 and BOS. "
            "In mean-reverting or random-walk regimes (Hurst <= 0.50), default to WAIT or range edges.",
        ),
        PlaybookDocument(
            "pb_vol_03",
            "High-Volatility Sizing Adjustment",
            "When Garman-Klass or EWMA volatility exceeds 1.25x baseline, widen ATR stops and "
            "reduce lot size proportionally so dollar risk remains strictly capped.",
        ),
        PlaybookDocument(
            "pb_evidence_04",
            "No-Trade Discipline on Ambiguity",
            "When screenshot OCR is low-resolution, cropped, missing instrument/timeframe, or "
            "indicators contradict market structure, the correct decision is WAIT or NO TRADE.",
        ),
    )

    def __init__(self, docs: tuple[PlaybookDocument, ...] = DEFAULT_DOCS) -> None:
        self._docs = list(docs)
        self._vectors = [_embed_text(f"{d.title} {d.content}") for d in self._docs]

    def retrieve(self, query: str, top_k: int = 2) -> list[dict[str, Any]]:
        q_vec = _embed_text(query)
        scored: list[tuple[float, PlaybookDocument]] = []
        for vec, doc in zip(self._vectors, self._docs, strict=True):
            sim = float(np.dot(q_vec, vec))
            scored.append((sim, doc))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [
            {
                "doc_id": d.doc_id,
                "title": d.title,
                "score": round(score, 4),
                "excerpt": d.content,
            }
            for score, d in scored[:top_k]
        ]


def verify_narrative_evidence(
    narrative: str,
    grounded_numbers: list[float],
    tolerance_pct: float = 0.015,
) -> dict[str, Any]:
    """Hallucination detector: verifies numerical prices in AI text against deterministic calculations."""
    extracted = [float(x) for x in re.findall(r"\b\d+\.\d{2,5}\b", narrative)]
    ungrounded: list[float] = []
    for num in extracted:
        matched = any(abs(num - g) <= max(abs(g) * tolerance_pct, 1e-4) for g in grounded_numbers if math.isfinite(g))
        if not matched:
            ungrounded.append(num)
    return {
        "verified": len(ungrounded) == 0,
        "checked_numbers": extracted,
        "ungrounded_numbers": ungrounded,
    }


@dataclass
class CalibrationTracker:
    """Tracks empirical Brier score across resolved predictions (no invented win rates)."""

    records: list[tuple[float, int]] = field(default_factory=list)

    def record_outcome(self, predicted_prob: float, actual_outcome: int) -> None:
        p = max(0.0, min(1.0, float(predicted_prob)))
        y = 1 if actual_outcome else 0
        self.records.append((p, y))

    def brier_score(self) -> float | None:
        if not self.records:
            return None
        return round(sum((p - y) ** 2 for p, y in self.records) / len(self.records), 4)
