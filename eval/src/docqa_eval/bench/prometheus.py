"""Server-side latency from Prometheus, read through Grafana's datasource proxy.

The services export ``docqa.retrieval.duration`` (seconds) as a histogram; quantiles over a
benchmark's own time window give the retrieval latency the user did not see directly.
"""

import math

import httpx

PROXY = "/api/datasources/proxy/uid/prometheus/api/v1/query"


def retrieval_quantile(
    grafana: str, quantile: float, *, window_s: float, at: float
) -> float | None:
    """The ``quantile`` of retrieval latency (ms) over the ``window_s`` seconds before ``at``."""
    window = f"{max(math.ceil(window_s), 15)}s"
    query = (
        f"histogram_quantile({quantile}, sum by (le) ("
        f'increase(docqa_retrieval_duration_seconds_bucket{{service_name="docqa-ai-api"}}[{window}])))'
    )
    response = httpx.get(f"{grafana}{PROXY}", params={"query": query, "time": at}, timeout=30)
    if response.status_code != 200:  # noqa: PLR2004 - HTTP OK
        return None
    result = response.json().get("data", {}).get("result", [])
    if not result:
        return None
    value = float(result[0]["value"][1])
    return None if math.isnan(value) else round(value * 1000, 1)
