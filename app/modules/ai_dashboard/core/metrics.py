from __future__ import annotations

import re
import threading
from collections import defaultdict

from app.modules.ai_dashboard.core.config import settings


_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-5][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$")
_HEX24_RE = re.compile(r"^[0-9a-fA-F]{24}$")


def _normalize_path(path: str) -> str:
    parts = []
    for token in (path or "/").split("/"):
        if not token:
            continue
        if _UUID_RE.match(token):
            parts.append("{uuid}")
            continue
        if _HEX24_RE.match(token):
            parts.append("{id}")
            continue
        if token.isdigit():
            parts.append("{int}")
            continue
        parts.append(token)
    return "/" + "/".join(parts)


class MetricsRegistry:
    def __init__(self):
        self._lock = threading.Lock()
        self.http_requests_total: dict[tuple[str, str, str], int] = defaultdict(int)
        self.http_duration_sum_ms: dict[tuple[str, str], float] = defaultdict(float)
        self.http_duration_count: dict[tuple[str, str], int] = defaultdict(int)
        self.custom_counters: dict[str, float] = defaultdict(float)
        self.custom_gauges: dict[str, float] = {}

    def record_http(self, *, method: str, path: str, status_code: int, duration_ms: float) -> None:
        normalized_path = _normalize_path(path)
        status = str(status_code)
        key_total = (method.upper(), normalized_path, status)
        key_duration = (method.upper(), normalized_path)
        with self._lock:
            self.http_requests_total[key_total] += 1
            self.http_duration_sum_ms[key_duration] += float(duration_ms)
            self.http_duration_count[key_duration] += 1

    def increment(self, name: str, value: float = 1.0) -> None:
        with self._lock:
            self.custom_counters[name] += float(value)

    def set_gauge(self, name: str, value: float) -> None:
        with self._lock:
            self.custom_gauges[name] = float(value)

    def render_prometheus(self) -> str:
        ns = settings.METRICS_NAMESPACE.strip() or "kalpos"
        lines: list[str] = []
        with self._lock:
            request_items = list(self.http_requests_total.items())
            duration_sum_items = list(self.http_duration_sum_ms.items())
            duration_count_items = list(self.http_duration_count.items())
            custom_counter_items = list(self.custom_counters.items())
            custom_gauge_items = list(self.custom_gauges.items())

        lines.append(f"# HELP {ns}_http_requests_total HTTP requests count by method/path/status.")
        lines.append(f"# TYPE {ns}_http_requests_total counter")
        for (method, path, status), value in sorted(request_items):
            lines.append(
                f'{ns}_http_requests_total{{method="{method}",path="{path}",status="{status}"}} {value}'
            )

        lines.append(f"# HELP {ns}_http_request_duration_ms_sum HTTP request duration sum in milliseconds.")
        lines.append(f"# TYPE {ns}_http_request_duration_ms_sum counter")
        for (method, path), value in sorted(duration_sum_items):
            lines.append(
                f'{ns}_http_request_duration_ms_sum{{method="{method}",path="{path}"}} {value:.6f}'
            )

        lines.append(f"# HELP {ns}_http_request_duration_ms_count HTTP request duration observation count.")
        lines.append(f"# TYPE {ns}_http_request_duration_ms_count counter")
        for (method, path), value in sorted(duration_count_items):
            lines.append(
                f'{ns}_http_request_duration_ms_count{{method="{method}",path="{path}"}} {value}'
            )

        for name, value in sorted(custom_counter_items):
            metric_name = f"{ns}_{name}"
            lines.append(f"# HELP {metric_name} Custom counter metric.")
            lines.append(f"# TYPE {metric_name} counter")
            lines.append(f"{metric_name} {value}")

        for name, value in sorted(custom_gauge_items):
            metric_name = f"{ns}_{name}"
            lines.append(f"# HELP {metric_name} Custom gauge metric.")
            lines.append(f"# TYPE {metric_name} gauge")
            lines.append(f"{metric_name} {value}")

        return "\n".join(lines) + "\n"


metrics_registry = MetricsRegistry()
