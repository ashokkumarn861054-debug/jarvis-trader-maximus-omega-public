"""Small in-process metrics registry with Prometheus text output.

Label values are bounded per metric so that user-controlled input can never grow memory without limit.
"""

from __future__ import annotations

import bisect
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

_MAX_SERIES_PER_METRIC = 512
_DEFAULT_BUCKETS_MS = (1.0, 5.0, 10.0, 25.0, 50.0, 100.0, 250.0, 500.0, 1000.0, 2500.0, 5000.0, 10000.0, 30000.0)

LabelKey = tuple[tuple[str, str], ...]


def _label_key(labels: dict[str, str]) -> LabelKey:
    return tuple(sorted((k, str(v)[:120]) for k, v in labels.items()))


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _format_labels(key: LabelKey, extra: tuple[tuple[str, str], ...] = ()) -> str:
    items = [*key, *extra]
    if not items:
        return ""
    return "{" + ",".join(f'{k}="{_escape(v)}"' for k, v in items) + "}"


class _Histogram:
    __slots__ = ("counts", "count", "total", "maximum")

    def __init__(self, buckets: int) -> None:
        self.counts = [0] * (buckets + 1)
        self.count = 0
        self.total = 0.0
        self.maximum = 0.0


class MetricsRegistry:
    """Thread-safe counters, gauges, and latency histograms."""

    def __init__(self, buckets_ms: tuple[float, ...] = _DEFAULT_BUCKETS_MS) -> None:
        self._lock = threading.Lock()
        self._buckets = buckets_ms
        self._counters: dict[str, dict[LabelKey, float]] = {}
        self._gauges: dict[str, dict[LabelKey, float]] = {}
        self._histograms: dict[str, dict[LabelKey, _Histogram]] = {}
        self.started_at = time.time()

    @staticmethod
    def _bounded(series: dict[LabelKey, object], key: LabelKey) -> LabelKey:
        if key in series or len(series) < _MAX_SERIES_PER_METRIC:
            return key
        return (("overflow", "true"),)

    def increment(self, name: str, amount: float = 1.0, **labels: str) -> None:
        with self._lock:
            series = self._counters.setdefault(name, {})
            key = self._bounded(series, _label_key(labels))  # type: ignore[arg-type]
            series[key] = series.get(key, 0.0) + amount

    def gauge(self, name: str, value: float, **labels: str) -> None:
        with self._lock:
            series = self._gauges.setdefault(name, {})
            key = self._bounded(series, _label_key(labels))  # type: ignore[arg-type]
            series[key] = float(value)

    def observe_ms(self, name: str, value_ms: float, **labels: str) -> None:
        with self._lock:
            series = self._histograms.setdefault(name, {})
            key = self._bounded(series, _label_key(labels))  # type: ignore[arg-type]
            hist = series.get(key)
            if hist is None:
                hist = series[key] = _Histogram(len(self._buckets))
            hist.counts[bisect.bisect_left(self._buckets, value_ms)] += 1
            hist.count += 1
            hist.total += value_ms
            hist.maximum = max(hist.maximum, value_ms)

    @contextmanager
    def timer(self, name: str, **labels: str) -> Iterator[None]:
        start = time.perf_counter()
        try:
            yield
        finally:
            self.observe_ms(name, (time.perf_counter() - start) * 1000.0, **labels)

    def counter_value(self, name: str, **labels: str) -> float:
        with self._lock:
            return self._counters.get(name, {}).get(_label_key(labels), 0.0)

    def counter_total(self, name: str) -> float:
        with self._lock:
            return sum(self._counters.get(name, {}).values())

    def counter_by(self, name: str, label: str) -> dict[str, float]:
        """Totals of one counter, split by the values of one of its labels."""
        out: dict[str, float] = {}
        with self._lock:
            for key, value in self._counters.get(name, {}).items():
                found = dict(key).get(label, "")
                out[found] = out.get(found, 0.0) + value
        return out

    def quantile_ms(self, name: str, q: float, **labels: str) -> float | None:
        """Upper bucket bound that contains quantile ``q``; ``None`` when nothing was observed."""
        with self._lock:
            hist = self._histograms.get(name, {}).get(_label_key(labels))
            if hist is None or hist.count == 0:
                return None
            target = q * hist.count
            running = 0
            for index, count in enumerate(hist.counts):
                running += count
                if running >= target:
                    return self._buckets[index] if index < len(self._buckets) else hist.maximum
            return hist.maximum

    def summary(self, name: str) -> list[dict[str, object]]:
        with self._lock:
            return [
                {
                    "labels": dict(key),
                    "count": hist.count,
                    "mean_ms": round(hist.total / hist.count, 3) if hist.count else 0.0,
                    "max_ms": round(hist.maximum, 3),
                }
                for key, hist in self._histograms.get(name, {}).items()
            ]

    def render_prometheus(self) -> str:
        lines: list[str] = []
        with self._lock:
            for name, counters in sorted(self._counters.items()):
                lines.append(f"# TYPE {name} counter")
                lines += [f"{name}{_format_labels(k)} {v:g}" for k, v in sorted(counters.items())]
            for name, gauges in sorted(self._gauges.items()):
                lines.append(f"# TYPE {name} gauge")
                lines += [f"{name}{_format_labels(k)} {v:g}" for k, v in sorted(gauges.items())]
            for name, histograms in sorted(self._histograms.items()):
                lines.append(f"# TYPE {name} histogram")
                for key, hist in sorted(histograms.items()):
                    running = 0
                    for bound, count in zip(self._buckets, hist.counts, strict=False):
                        running += count
                        lines.append(f"{name}_bucket{_format_labels(key, (('le', f'{bound:g}'),))} {running}")
                    lines.append(f"{name}_bucket{_format_labels(key, (('le', '+Inf'),))} {hist.count}")
                    lines.append(f"{name}_sum{_format_labels(key)} {hist.total:g}")
                    lines.append(f"{name}_count{_format_labels(key)} {hist.count}")
            lines.append("# TYPE jarvis_uptime_seconds gauge")
            lines.append(f"jarvis_uptime_seconds {time.time() - self.started_at:.0f}")
        return "\n".join(lines) + "\n"


#: Process-wide default registry.
METRICS = MetricsRegistry()
