import time


class TTLCache:
    def __init__(self, ttl_seconds: float = 60.0):
        self.ttl = ttl_seconds
        self._data: dict[str, tuple[float, object]] = {}

    def set(self, key: str, value: object) -> None:
        self._data[key] = (time.monotonic(), value)

    def purge_expired(self) -> int:
        now = time.monotonic()
        removed = 0
        for key, (stamp, _value) in self._data.items():
            if now - stamp > self.ttl:
                del self._data[key]
                removed += 1
        return removed
