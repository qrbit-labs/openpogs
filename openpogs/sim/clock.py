"""Simulation clock
==================

All simulated devices read the time from one SimClock, which runs at the speed of the computer's clock but can be
shifted, so that a satellite pass in the past or future can be "flown" now.

pypogs itself reads the time with astropy's Time.now(); use SimClock.patch_astropy() to shift that too.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
from time import time as _system_time


class SimClock:
    """A clock that runs at real speed with an adjustable offset from the computer's clock."""

    def __init__(self):
        self.offset = 0.0  # seconds added to the computer's clock

    def timestamp(self):
        """float: Current simulated time as POSIX seconds."""
        return _system_time() + self.offset

    def now(self):
        """datetime.datetime: Current simulated time, timezone-aware UTC."""
        return datetime.fromtimestamp(self.timestamp(), timezone.utc)

    def set_time(self, when):
        """Shift the clock so that the current time is `when` (timezone-aware datetime, or naive UTC)."""
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        self.offset = when.timestamp() - _system_time()

    def reset(self):
        """Go back to the computer's clock."""
        self.offset = 0.0

    @contextmanager
    def patch_astropy(self):
        """Within this context, astropy.time.Time.now() returns the simulated time."""
        from astropy.time import Time
        original = Time.__dict__['now']
        Time.now = classmethod(lambda cls: cls(self.now()))
        try:
            yield self
        finally:
            Time.now = original


clock = SimClock()
"""SimClock: The clock shared by default by all simulated devices."""
