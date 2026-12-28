"""Works out from saved readings how fast a database or disk fills up."""

from dataclasses import dataclass
from datetime import date
from typing import List, Optional

MINIMUM_DAYS = 7  # Shorter periods say little, because one busy day looks like a trend
MINIMUM_READINGS = 3


@dataclass
class Reading:
    """The size of something on one day."""
    day: date
    used: int
    total: Optional[int] = None  # Size of the disk


@dataclass
class Trend:
    """How a size changes."""
    readings: List[Reading]  # Oldest first
    per_day: Optional[float] = None  # Bytes, None if there are not enough readings yet
    days_until_full: Optional[int] = None  # None if it is not a disk, or is not filling up

    @property
    def days(self) -> int:
        """Get the period that the readings cover."""
        return (self.readings[-1].day - self.readings[0].day).days if self.readings else 0


def get_trend(readings: List[Reading]) -> Trend:
    """Fit a straight line through readings, which are sorted by day."""
    trend = Trend(readings)
    if trend.days < MINIMUM_DAYS or len(readings) < MINIMUM_READINGS:
        return trend

    days = [(reading.day - readings[0].day).days for reading in readings]
    mean_day = sum(days) / len(days)
    mean_used = sum(reading.used for reading in readings) / len(readings)
    trend.per_day = (
        sum((day - mean_day) * (reading.used - mean_used) for day, reading in zip(days, readings))
        / sum((day - mean_day) ** 2 for day in days)
    )
    last = readings[-1]
    if last.total and trend.per_day > 0:
        days_left = (last.total - last.used) / trend.per_day
        if days_left < 3650:
            trend.days_until_full = max(0, int(days_left))
    return trend
