from prometheus_client import Counter, Histogram, REGISTRY, generate_latest
from typing import Sequence, Dict, Any, Tuple


_COLLECTORS_CACHE: Dict[Tuple[int, str], Any] = {}


class SafeCounter(Counter):
    """A Counter that allows direct inc() calls using default label values
    if initialized with labels, while still supporting standard .labels() calls.
    """

    def __init__(
        self,
        name: str,
        documentation: str,
        labelnames: Sequence[str] = (),
        **kwargs: Any,
    ) -> None:
        self.configured_labelnames = tuple(labelnames)
        super().__init__(name, documentation, labelnames, **kwargs)

    def inc(self, amount: float = 1.0) -> None:
        try:
            super().inc(amount)
        except ValueError:
            if self.configured_labelnames:
                defaults = {k: "default" for k in self.configured_labelnames}
                self.labels(**defaults).inc(amount)
            else:
                raise


def get_or_create_counter(
    name: str,
    documentation: str,
    labelnames: Sequence[str] = (),
    registry=REGISTRY
) -> Counter:
    """Retrieve an existing Counter or register a new SafeCounter idempotently."""
    base_name = name[:-6] if name.endswith("_total") else name
    cache_key = (id(registry), f"counter:{base_name}")
    if cache_key in _COLLECTORS_CACHE:
        return _COLLECTORS_CACHE[cache_key]

    counter = SafeCounter(name, documentation, labelnames, registry=registry)
    _COLLECTORS_CACHE[cache_key] = counter
    return counter


def get_or_create_histogram(
    name: str,
    documentation: str,
    labelnames: Sequence[str] = (),
    buckets: Sequence[float] = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
    registry=REGISTRY
) -> Histogram:
    """Retrieve an existing Histogram or register a new one idempotently."""
    cache_key = (id(registry), f"histogram:{name}")
    if cache_key in _COLLECTORS_CACHE:
        return _COLLECTORS_CACHE[cache_key]

    histogram = Histogram(name, documentation, labelnames, buckets=buckets, registry=registry)
    _COLLECTORS_CACHE[cache_key] = histogram
    return histogram


# Metric Definitions
http_requests_total = get_or_create_counter(
    name="http_requests_total",
    documentation="Total count of HTTP requests processed by endpoint and status code",
    labelnames=("method", "endpoint", "status")
)

contract_evaluations_total = get_or_create_counter(
    name="contract_evaluations_total",
    documentation="Total count of contract evaluations completed or processed",
    labelnames=("status",)
)

audit_exports_total = get_or_create_counter(
    name="audit_exports_total",
    documentation="Total count of audit report exports downloaded by format",
    labelnames=("format",)
)

rag_search_duration_seconds = get_or_create_histogram(
    name="rag_search_duration_seconds",
    documentation="Duration of RAG clause retrieval and vector searches in seconds",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
)

# Uppercase aliases for conventional naming
HTTP_REQUESTS_TOTAL = http_requests_total
CONTRACT_EVALUATIONS_TOTAL = contract_evaluations_total
AUDIT_EXPORTS_TOTAL = audit_exports_total
RAG_SEARCH_DURATION_SECONDS = rag_search_duration_seconds


def get_metrics_content() -> bytes:
    """Generate Prometheus exposition format representation."""
    return generate_latest(REGISTRY)
