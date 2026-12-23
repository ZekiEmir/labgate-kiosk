"""Per-card consecutive failure rate limiter for LabGate kiosk."""
import time
from storage import normalize_uid


class AttemptTracker:
    def __init__(self, max_failures=3, lockout_seconds=60, clock=time.monotonic):
        self._max_failures = max(1, int(max_failures))
        self._lockout_seconds = max(1, int(lockout_seconds))
        self._clock = clock
        self._failures = {}
        self._locked_until = {}

    def configure(self, max_failures, lockout_seconds):
        self._max_failures = max(1, int(max_failures))
        self._lockout_seconds = max(1, int(lockout_seconds))

    def _key(self, uid):
        try:
            return normalize_uid(uid)
        except ValueError:
            return str(uid).strip().upper()

    def remaining_lockout(self, uid):
        key = self._key(uid)
        until = self._locked_until.get(key)
        if until is None:
            return 0.0
        rem = until - self._clock()
        if rem <= 0:
            self._locked_until.pop(key, None)
            self._failures.pop(key, None)
            return 0.0
        return rem

    def record_failure(self, uid):
        key = self._key(uid)
        rem = self.remaining_lockout(key)
        if rem > 0:
            return True, rem
        count = self._failures.get(key, 0) + 1
        if count >= self._max_failures:
            self._failures[key] = 0
            self._locked_until[key] = self._clock() + self._lockout_seconds
            return True, float(self._lockout_seconds)
        self._failures[key] = count
        return False, 0.0

    def record_success(self, uid):
        key = self._key(uid)
        self._failures.pop(key, None)
        self._locked_until.pop(key, None)

    def reset(self, uid=None):
        if uid is None:
            self._failures.clear()
            self._locked_until.clear()
        else:
            self.record_success(uid)
