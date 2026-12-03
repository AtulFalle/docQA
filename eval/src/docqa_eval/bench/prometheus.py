"""Server-side latency from Prometheus, read through Grafana's datasource proxy.

The services export histograms in seconds, for example ``docqa.retrieval.duration``; quantiles
over a benchmark's own time window give latencies the user did not see directly.
"""

import math

import httpx

PROXY = "/api/datasources/proxy/uid/prometheus/api/v1/query"


def quantile_ms(
    grafana: str, metric: str, quantile: float, *, window_s: float, at: float
) -> float | None:
    """The ``quantile`` of ai-api histogram ``metric`` (ms) over ``window_s`` before ``at``."""
    window = f"{max(math.ceil(window_s), 15)}s"
    query = (
        f"histogram_quantile({quantile}, sum by (le) ("
        f'increase({metric}_bucket{{service_name="docqa-ai-api"}}[{window}])))'
    )
    response = httpx.get(f"{grafana}{PROXY}", params={"query": query, "time": at}, timeout=30)
    if response.status_code != 200:  # noqa: PLR2004 - HTTP OK
        return None
    result = response.json().get("data", {}).get("result", [])
    if not result:
        return None
    value = float(result[0]["value"][1])
    return None if math.isnan(value) else round(value * 1000, 3)


def retrieval_quantile(
    grafana: str, quantile: float, *, window_s: float, at: float
) -> float | None:
    """The ``quantile`` of retrieval latency (ms) over the ``window_s`` seconds before ``at``."""
    value = quantile_ms(
        grafana, "docqa_retrieval_duration_seconds", quantile, window_s=window_s, at=at
    )
    return None if value is None else round(value, 1)


def instant(grafana: str, query: str, *, at: float) -> float | None:
    """The value of an instant PromQL ``query`` at ``at`` (first series), or None."""
    response = httpx.get(f"{grafana}{PROXY}", params={"query": query, "time": at}, timeout=30)
    if response.status_code != 200:  # noqa: PLR2004 - HTTP OK
        return None
    result = response.json().get("data", {}).get("result", [])
    if not result:
        return None
    value = float(result[0]["value"][1])
    return None if math.isnan(value) else value


def window(seconds: float) -> str:
    """A PromQL range of at least 15 s covering ``seconds``."""
    return f"{max(math.ceil(seconds), 15)}s"


def increase(grafana: str, series: str, *, window_s: float, at: float) -> float:
    """How much counter ``series`` (``name{labels}``) grew over ``window_s`` before ``at``."""
    value = instant(grafana, f"sum(increase({series}[{window(window_s)}]))", at=at)
    return value or 0.0


def histogram_ms(
    grafana: str, metric: str, quantile: float, *, window_s: float, at: float, labels: str = ""
) -> float | None:
    """The ``quantile`` (ms) of any service's histogram ``metric`` (base name, seconds)."""
    query = (
        f"histogram_quantile({quantile}, sum by (le) "
        f"(increase({metric}_bucket{{{labels}}}[{window(window_s)}])))"
    )
    value = instant(grafana, query, at=at)
    return None if value is None else round(value * 1000, 3)
