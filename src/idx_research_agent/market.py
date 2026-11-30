from datetime import datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

JAKARTA = ZoneInfo("Asia/Jakarta")
# Post-closing ends 16:15 WIB; the margin covers the source's delay before a bar is final.
SESSION_SETTLED = time(16, 30)
POLL_FROM, POLL_UNTIL = time(8, 55), time(16, 50)

Session = Literal["pre-open", "session 1", "break", "session 2", "closing", "closed"]
# Start time of each phase. Friday has a longer midday break.
MONDAY_TO_THURSDAY: tuple[tuple[time, Session], ...] = (
    (time(8, 45), "pre-open"),
    (time(9, 0), "session 1"),
    (time(12, 0), "break"),
    (time(13, 30), "session 2"),
    (time(15, 50), "closing"),  # pre-closing auction and post-closing trades
    (time(16, 15), "closed"),
)
FRIDAY: tuple[tuple[time, Session], ...] = (
    (time(8, 45), "pre-open"),
    (time(9, 0), "session 1"),
    (time(11, 30), "break"),
    (time(14, 0), "session 2"),
    (time(15, 50), "closing"),
    (time(16, 15), "closed"),
)


def session(now: datetime) -> Session:
    """The phase the regular market is in by the clock, ignoring holidays."""
    local = now.astimezone(JAKARTA)
    if local.weekday() >= 5:
        return "closed"
    current: Session = "closed"
    for start, phase in FRIDAY if local.weekday() == 4 else MONDAY_TO_THURSDAY:
        if local.time() >= start:
            current = phase
    return current


def should_poll(now: datetime) -> bool:
    """Whether fresh quotes can appear. Runs past the close so the final prices are picked up."""
    local = now.astimezone(JAKARTA)
    return local.weekday() < 5 and POLL_FROM <= local.time() < POLL_UNTIL


def last_weekday_at(clock: time, now: datetime) -> datetime:
    """The most recent Monday-to-Friday moment, at or before `now`, when it was `clock` WIB."""
    local = now.astimezone(JAKARTA)
    moment = datetime.combine(local.date(), clock, JAKARTA)
    while moment > local or moment.weekday() >= 5:
        moment -= timedelta(days=1)
    return moment
