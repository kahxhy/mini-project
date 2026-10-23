"""Alternative meeting-time suggestions built on the local calendar database.

Working hours are interpreted in a fixed UTC offset (``utc_offset_minutes``).
Fixed offsets do not model daylight-saving transitions, so users in DST
regions should pass their current offset. Only events stored in this
application's database can be checked; suggestions never guarantee that a
time is free in the user's real-world calendar.
"""

from datetime import datetime, timedelta, timezone

import calendar_service
import db as db_module

DEFAULT_WORKING_DAYS = (1, 2, 3, 4, 5)
DEFAULT_WORK_START_MINUTES = 9 * 60
DEFAULT_WORK_END_MINUTES = 17 * 60
DEFAULT_SLOT_INTERVAL_MINUTES = 30
DEFAULT_MAX_SUGGESTIONS = 5
DEFAULT_SEARCH_DAYS = 7
MAX_SEARCH_DAYS = 90
MAX_DURATION_MINUTES = 24 * 60
MAX_SUGGESTIONS_LIMIT = 100

DISCLAIMER = (
    "Only events stored in this application's database were checked; a "
    "suggested time is not guaranteed to be free in your real-world calendar."
)


def _require_int(value, name, minimum, maximum):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    if value < minimum or value > maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def _validate_working_days(working_days):
    try:
        raw_days = list(working_days)
    except TypeError:
        raise ValueError(
            "working_days must be an iterable of ISO weekday numbers 1..7"
        ) from None
    if not raw_days:
        raise ValueError("working_days must contain at least one ISO weekday number")
    normalized = set()
    for day in raw_days:
        if isinstance(day, bool) or not isinstance(day, int) or not 1 <= day <= 7:
            raise ValueError(
                "working_days must contain ISO weekday numbers between 1 and 7"
            )
        normalized.add(day)
    return normalized


def _format(value):
    return value.strftime(calendar_service.TIMESTAMP_FORMAT)


def suggest_alternatives(
    requested_start_utc,
    duration_minutes,
    *,
    now_utc=None,
    working_days=DEFAULT_WORKING_DAYS,
    work_start_minutes=DEFAULT_WORK_START_MINUTES,
    work_end_minutes=DEFAULT_WORK_END_MINUTES,
    slot_interval_minutes=DEFAULT_SLOT_INTERVAL_MINUTES,
    max_suggestions=DEFAULT_MAX_SUGGESTIONS,
    search_days=DEFAULT_SEARCH_DAYS,
    utc_offset_minutes=0,
    exclude_event_id=None,
    user_id=None,
    db_path=db_module.DB_PATH,
):
    """Return ranked alternative slots for a requested meeting time.

    All times are canonical UTC strings. Suggestions are ordered nearest-first
    by absolute distance from the requested start; equal distances prefer the
    later slot. Past slots and the exact requested slot are never suggested.
    """
    requested_start = calendar_service._validate_timestamp(
        requested_start_utc, "requested_start_utc"
    )
    duration = _require_int(duration_minutes, "duration_minutes", 1, MAX_DURATION_MINUTES)
    days = _validate_working_days(working_days)
    work_start = _require_int(work_start_minutes, "work_start_minutes", 0, 1439)
    work_end = _require_int(work_end_minutes, "work_end_minutes", 1, 1440)
    if work_start >= work_end:
        raise ValueError("work_start_minutes must be earlier than work_end_minutes")
    interval = _require_int(slot_interval_minutes, "slot_interval_minutes", 1, 1440)
    limit = _require_int(max_suggestions, "max_suggestions", 1, MAX_SUGGESTIONS_LIMIT)
    window_days = _require_int(search_days, "search_days", 1, MAX_SEARCH_DAYS)
    offset = _require_int(utc_offset_minutes, "utc_offset_minutes", -720, 840)
    if exclude_event_id is not None:
        calendar_service._validate_event_id(exclude_event_id, "exclude_event_id")
    if now_utc is None:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
    else:
        now = calendar_service._validate_timestamp(now_utc, "now_utc")

    requested_end = requested_start + timedelta(minutes=duration)
    requested_conflicts = calendar_service.find_conflicts(
        requested_start_utc,
        _format(requested_end),
        exclude_event_id=exclude_event_id,
        user_id=user_id,
        db_path=db_path,
    )

    shift = timedelta(minutes=offset)
    first_local_day = (requested_start + shift).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    searched_from = first_local_day - shift
    searched_until = first_local_day + timedelta(days=window_days) - shift

    found = []
    for day_index in range(window_days):
        local_day = first_local_day + timedelta(days=day_index)
        if local_day.isoweekday() not in days:
            continue
        day_end_local = local_day + timedelta(minutes=work_end)
        slot_local = local_day + timedelta(minutes=work_start)
        while slot_local + timedelta(minutes=duration) <= day_end_local:
            slot_start_utc = slot_local - shift
            slot_end_utc = slot_start_utc + timedelta(minutes=duration)
            if slot_start_utc >= now and slot_start_utc != requested_start:
                conflicts = calendar_service.find_conflicts(
                    _format(slot_start_utc),
                    _format(slot_end_utc),
                    exclude_event_id=exclude_event_id,
                    user_id=user_id,
                    db_path=db_path,
                )
                if not conflicts:
                    found.append(
                        {
                            "start": slot_start_utc,
                            "end": slot_end_utc,
                            "distance": abs(
                                (slot_start_utc - requested_start).total_seconds()
                            ),
                        }
                    )
            slot_local += timedelta(minutes=interval)

    found.sort(key=lambda item: item["start"], reverse=True)
    found.sort(key=lambda item: item["distance"])
    suggestions = [
        {
            "start_utc": _format(item["start"]),
            "end_utc": _format(item["end"]),
            "rank": index + 1,
        }
        for index, item in enumerate(found[:limit])
    ]

    window_minutes = work_end - work_start
    if suggestions:
        message = None
    elif duration > window_minutes:
        message = (
            f"The meeting length ({duration} minutes) is longer than the daily "
            f"working window ({window_minutes} minutes), so no slot can fit."
        )
    else:
        message = (
            f"No free {duration}-minute slots were found between "
            f"{_format(searched_from)} and {_format(searched_until)} in the "
            "configured working hours."
        )

    return {
        "requested": {
            "start_utc": requested_start_utc,
            "end_utc": _format(requested_end),
            "duration_minutes": duration,
        },
        "requested_is_free": not requested_conflicts,
        "requested_conflicts": requested_conflicts,
        "suggestions": suggestions,
        "searched_from_utc": _format(searched_from),
        "searched_until_utc": _format(searched_until),
        "message": message,
        "disclaimer": DISCLAIMER,
    }
