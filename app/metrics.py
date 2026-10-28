"""Minimal in-process metrics in the Prometheus text exposition format (GET /metrics)."""
import threading
from collections import defaultdict


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._requests: dict[tuple[str, str, int], int] = defaultdict(int)
        self._duration_sum: dict[tuple[str, str], float] = defaultdict(float)
        self._duration_count: dict[tuple[str, str], int] = defaultdict(int)

    def observe(self, method: str, route: str, status: int, seconds: float) -> None:
        with self._lock:
            self._requests[(method, route, status)] += 1
            self._duration_sum[(method, route)] += seconds
            self._duration_count[(method, route)] += 1

    def render(self, extra_gauges: dict[str, float] | None = None) -> str:
        lines = [
            "# HELP http_requests_total Requests handled, by method, route template and status.",
            "# TYPE http_requests_total counter",
        ]
        with self._lock:
            for (method, route, status), count in sorted(self._requests.items()):
                lines.append(f'http_requests_total{{method="{method}",route="{route}",status="{status}"}} {count}')
            lines += [
                "# HELP http_request_duration_seconds Time spent handling requests.",
                "# TYPE http_request_duration_seconds summary",
            ]
            for (method, route), total in sorted(self._duration_sum.items()):
                labels = f'method="{method}",route="{route}"'
                lines.append(f"http_request_duration_seconds_sum{{{labels}}} {total:.6f}")
                lines.append(f"http_request_duration_seconds_count{{{labels}}} {self._duration_count[(method, route)]}")
        for name, value in (extra_gauges or {}).items():
            lines += [f"# TYPE {name} gauge", f"{name} {value}"]
        return "\n".join(lines) + "\n"
