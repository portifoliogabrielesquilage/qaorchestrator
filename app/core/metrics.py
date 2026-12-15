from time import perf_counter


class Metrics:
    def __init__(self) -> None:
        self.requests_total = 0
        self.successes_total = 0
        self.failures_total = 0
        self.total_duration_seconds = 0.0

    def start(self) -> float:
        self.requests_total += 1
        return perf_counter()

    def finish(self, started_at: float, success: bool) -> None:
        self.total_duration_seconds += perf_counter() - started_at
        if success:
            self.successes_total += 1
        else:
            self.failures_total += 1

    def snapshot(self) -> dict[str, int | float]:
        average = (
            self.total_duration_seconds / self.requests_total
            if self.requests_total
            else 0.0
        )
        return {
            "analysis_requests_total": self.requests_total,
            "analysis_successes_total": self.successes_total,
            "analysis_failures_total": self.failures_total,
            "analysis_total_duration_seconds": round(self.total_duration_seconds, 3),
            "analysis_average_duration_seconds": round(average, 3),
        }


metrics = Metrics()
