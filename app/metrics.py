"""Deterministic Prometheus 0.0.4 text-format metrics for Mise en Place MD."""

from __future__ import annotations

from collections import Counter
from threading import Lock
from typing import Any, Protocol

_LATENCY_BUCKETS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
)
_KNOWN_METHODS: frozenset[str] = frozenset(
    {"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"}
)


class MetricsSnapshotProvider(Protocol):
    """Protocol for reading recipe counts and AI daily quota metrics."""

    def get_metrics_counts(self) -> tuple[int, int, int]:
        """Return (main_recipes_count, subrecipes_count, tested_recipes_count)."""
        ...


def _escape_label(value: str) -> str:
    """Escape backslashes, quotes, and newlines for Prometheus label values."""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _format_labels(labels: dict[str, str]) -> str:
    """Format deterministic sorted Prometheus label pairs."""
    if not labels:
        return ""
    pairs = [f'{k}="{_escape_label(v)}"' for k, v in sorted(labels.items())]
    return "{" + ",".join(pairs) + "}"


def resolve_route_label(scope: Any, raw_path: str) -> str:
    """Resolve matched FastAPI route template to avoid unbounded label cardinality."""
    route = scope.get("route") if hasattr(scope, "get") else None
    route_path = getattr(route, "path", None)
    if isinstance(route_path, str) and route_path:
        return route_path
    if raw_path.startswith("/static/"):
        return "/static/{path}"
    if raw_path.startswith("/media/"):
        return "/media/{path}"
    return "__unmatched__"


class MetricsRegistry:
    """Thread-safe in-memory Prometheus 0.0.4 metrics registry with bounded cardinality."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._http_requests: Counter[tuple[str, str, str]] = Counter()
        self._http_duration_sum: dict[tuple[str, str], float] = {}
        self._http_duration_count: Counter[tuple[str, str]] = Counter()
        self._http_duration_buckets: Counter[tuple[str, str, float]] = Counter()
        self._recipe_mutations: Counter[str] = Counter()
        self._ai_requests: Counter[str] = Counter()
        self._bundle_ops: Counter[tuple[str, str]] = Counter()
        self._allergen_filter_queries: int = 0

    def reset(self) -> None:
        """Clear all accumulated metrics (for deterministic test isolation)."""
        with self._lock:
            self._http_requests.clear()
            self._http_duration_sum.clear()
            self._http_duration_count.clear()
            self._http_duration_buckets.clear()
            self._recipe_mutations.clear()
            self._ai_requests.clear()
            self._bundle_ops.clear()
            self._allergen_filter_queries = 0

    def record_http_request(
        self,
        *,
        method: str,
        route: str,
        status_code: int,
        duration_seconds: float,
    ) -> None:
        """Record one completed HTTP request counter and latency histogram observation."""
        norm_method = method.upper() if method.upper() in _KNOWN_METHODS else "OTHER"
        safe_route = route or "__unmatched__"
        status_str = str(int(status_code))
        elapsed = max(0.0, float(duration_seconds))

        with self._lock:
            self._http_requests[(norm_method, safe_route, status_str)] += 1
            hist_key = (norm_method, safe_route)
            self._http_duration_sum[hist_key] = self._http_duration_sum.get(hist_key, 0.0) + elapsed
            self._http_duration_count[hist_key] += 1
            for bound in _LATENCY_BUCKETS:
                if elapsed <= bound:
                    self._http_duration_buckets[(norm_method, safe_route, bound)] += 1

    def record_recipe_mutation(self, operation: str) -> None:
        """Record recipe create, update, delete, tested-toggle, or import mutation."""
        with self._lock:
            self._recipe_mutations[operation] += 1

    def record_ai_request(self, outcome: str) -> None:
        """Record AI culinary improvement outcome (success, quota_exceeded, etc.)."""
        with self._lock:
            self._ai_requests[outcome] += 1

    def record_bundle_operation(self, operation: str, outcome: str) -> None:
        """Record portable zip bundle export or import outcome."""
        with self._lock:
            self._bundle_ops[(operation, outcome)] += 1

    def record_allergen_filter_query(self) -> None:
        """Record a recipe listing query using exclude_allergen filtering."""
        with self._lock:
            self._allergen_filter_queries += 1

    def _append_http_metrics(
        self,
        lines: list[str],
        http_req_snap: dict[tuple[str, str, str], int],
        hist_sum_snap: dict[tuple[str, str], float],
        hist_cnt_snap: dict[tuple[str, str], int],
        hist_bkt_snap: dict[tuple[str, str, float], int],
    ) -> None:
        """Append HTTP counter and cumulative histogram series."""
        lines.extend(
            [
                "# HELP mise_http_requests_total Total HTTP requests by method, route template, and status.",
                "# TYPE mise_http_requests_total counter",
            ]
        )
        for (method, route, status), count in sorted(http_req_snap.items()):
            lbl = _format_labels({"method": method, "route": route, "status": status})
            lines.append(f"mise_http_requests_total{lbl} {count}")

        lines.extend(
            [
                "# HELP mise_http_request_duration_seconds HTTP request latency histogram in seconds.",
                "# TYPE mise_http_request_duration_seconds histogram",
            ]
        )
        for (method, route), total_count in sorted(hist_cnt_snap.items()):
            for bound in _LATENCY_BUCKETS:
                bkt_cnt = hist_bkt_snap.get((method, route, bound), 0)
                lbl = _format_labels({"le": f"{bound:g}", "method": method, "route": route})
                lines.append(f"mise_http_request_duration_seconds_bucket{lbl} {bkt_cnt}")
            inf_lbl = _format_labels({"le": "+Inf", "method": method, "route": route})
            lines.append(f"mise_http_request_duration_seconds_bucket{inf_lbl} {total_count}")
            base_lbl = _format_labels({"method": method, "route": route})
            lines.append(
                f"mise_http_request_duration_seconds_sum{base_lbl} {hist_sum_snap.get((method, route), 0.0):.6f}"
            )
            lines.append(f"mise_http_request_duration_seconds_count{base_lbl} {total_count}")

    def render_prometheus(
        self,
        *,
        provider: MetricsSnapshotProvider,
        ai_quota_used: int,
        ai_quota_limit: int,
    ) -> str:
        """Render all gauges, counters, and histograms in Prometheus 0.0.4 text format."""
        main_count, sub_count, tested_count = provider.get_metrics_counts()

        with self._lock:
            http_req_snap = dict(self._http_requests)
            hist_sum_snap = dict(self._http_duration_sum)
            hist_cnt_snap = dict(self._http_duration_count)
            hist_bkt_snap = dict(self._http_duration_buckets)
            mutations_snap = dict(self._recipe_mutations)
            ai_snap = dict(self._ai_requests)
            bundle_snap = dict(self._bundle_ops)
            allergen_queries = self._allergen_filter_queries

        lines: list[str] = []
        self._append_http_metrics(
            lines,
            http_req_snap,
            hist_sum_snap,
            hist_cnt_snap,
            hist_bkt_snap,
        )

        lines.extend(
            [
                "# HELP mise_recipes_total Persisted recipes by kind.",
                "# TYPE mise_recipes_total gauge",
                f'mise_recipes_total{{kind="main"}} {main_count}',
                f'mise_recipes_total{{kind="subrecipe"}} {sub_count}',
                "# HELP mise_recipes_tested_total Chef-verified tested recipes.",
                "# TYPE mise_recipes_tested_total gauge",
                f"mise_recipes_tested_total {tested_count}",
                "# HELP mise_allergen_filter_queries_total Recipe queries filtering by exclude_allergen.",
                "# TYPE mise_allergen_filter_queries_total counter",
                f"mise_allergen_filter_queries_total {allergen_queries}",
                "# HELP mise_recipe_mutations_total Recipe write mutations by operation.",
                "# TYPE mise_recipe_mutations_total counter",
            ]
        )
        for op, count in sorted(mutations_snap.items()):
            lines.append(f"mise_recipe_mutations_total{_format_labels({'operation': op})} {count}")

        lines.extend(
            [
                "# HELP mise_ai_requests_total AI culinary text assistance calls by outcome.",
                "# TYPE mise_ai_requests_total counter",
            ]
        )
        for outcome, count in sorted(ai_snap.items()):
            lines.append(f"mise_ai_requests_total{_format_labels({'outcome': outcome})} {count}")

        lines.extend(
            [
                "# HELP mise_ai_daily_quota_used AI requests consumed in current UTC day.",
                "# TYPE mise_ai_daily_quota_used gauge",
                f"mise_ai_daily_quota_used {ai_quota_used}",
                "# HELP mise_ai_daily_quota_limit Configured daily AI FinOps quota limit.",
                "# TYPE mise_ai_daily_quota_limit gauge",
                f"mise_ai_daily_quota_limit {ai_quota_limit}",
                "# HELP mise_bundle_operations_total Portable zip export/import operations.",
                "# TYPE mise_bundle_operations_total counter",
            ]
        )
        for (op, outcome), count in sorted(bundle_snap.items()):
            lbl = _format_labels({"operation": op, "outcome": outcome})
            lines.append(f"mise_bundle_operations_total{lbl} {count}")

        return "\n".join(lines) + "\n"


metrics_registry = MetricsRegistry()
