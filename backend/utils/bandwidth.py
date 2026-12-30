"""Thread-safe token-bucket bandwidth limiter for backup transfers."""
import threading
import time
from typing import Callable, Optional

MIB_BYTES = 1024 * 1024
MIN_BANDWIDTH_MIBPS = 1.0
MAX_BANDWIDTH_MIBPS = 10000.0


def validate_bandwidth_limit_mibps(raw) -> Optional[float]:
    """Validate optional bandwidth_limit_mibps (None/0 -> unlimited, else 1..10000)."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        raise ValueError("bandwidth_limit_mibps must be a number between 1 and 10000 (or 0/null for unlimited)")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "bandwidth_limit_mibps must be a number between 1 and 10000 (or 0/null for unlimited)"
        ) from exc
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError("bandwidth_limit_mibps must be a finite number")
    if value == 0:
        return None
    if value < MIN_BANDWIDTH_MIBPS or value > MAX_BANDWIDTH_MIBPS:
        raise ValueError("bandwidth_limit_mibps must be between 1 and 10000 (or 0/null for unlimited)")
    return value


class BandwidthLimiter:
    """Thread-safe token-bucket byte rate limiter with injectable clock/sleep."""

    def __init__(
        self,
        bytes_per_sec: Optional[float],
        burst_bytes: Optional[float] = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        rate = float(bytes_per_sec) if bytes_per_sec is not None else 0.0
        self.bytes_per_sec = rate if rate > 0 else 0.0
        if self.bytes_per_sec > 0:
            self.capacity = float(burst_bytes) if burst_bytes and burst_bytes > 0 else self.bytes_per_sec
            self._tokens = self.capacity
            self._last_time = self._clock()
        else:
            self.capacity = 0.0
            self._tokens = 0.0
            self._last_time = 0.0

    @classmethod
    def from_mibps(
        cls,
        mib_per_sec: Optional[float],
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> Optional["BandwidthLimiter"]:
        if mib_per_sec is None or float(mib_per_sec) <= 0:
            return None
        return cls(float(mib_per_sec) * MIB_BYTES, clock=clock, sleep=sleep)

    def consume(self, num_bytes: int) -> None:
        """Wait until `num_bytes` tokens are available and deduct them."""
        if self.bytes_per_sec <= 0 or num_bytes <= 0:
            return
        remaining = float(num_bytes)
        while remaining > 0:
            with self._lock:
                now = self._clock()
                elapsed = max(0.0, now - self._last_time)
                self._last_time = now
                self._tokens = min(self.capacity, self._tokens + elapsed * self.bytes_per_sec)
                if self._tokens >= remaining:
                    self._tokens -= remaining
                    return
                if self._tokens > 0:
                    remaining -= self._tokens
                    self._tokens = 0.0
                wait_seconds = min(remaining, self.capacity) / self.bytes_per_sec
            self._sleep(wait_seconds)
