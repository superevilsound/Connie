from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")


def as_ny_date(moment: datetime) -> date:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(NEW_YORK).date()


def is_business_day(day: date) -> bool:
    return day.weekday() < 5


def add_business_days(day: date, count: int) -> date:
    cursor = day
    remaining = count
    while remaining > 0:
        cursor += timedelta(days=1)
        if is_business_day(cursor):
            remaining -= 1
    return cursor


def next_business_morning(moment: datetime) -> datetime:
    """The next 9:00 America/New_York after a day that has already hit the send cap."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    local = moment.astimezone(NEW_YORK)
    if is_business_day(local.date()):
        day = add_business_days(local.date(), 1)
    else:
        day = local.date() + timedelta(days=1)
        while not is_business_day(day):
            day += timedelta(days=1)
    scheduled = datetime.combine(day, time(9, 0), tzinfo=NEW_YORK)
    return scheduled.astimezone(timezone.utc)
