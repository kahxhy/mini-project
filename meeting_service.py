"""Calendar-aware handling of meeting requests found in analyzed emails.

The email pipeline extracts an optional ``meeting`` object (explicit date,
start time, and duration only). This module validates that extraction,
converts the local time to canonical UTC with a fixed offset, checks the
existing SQLite calendar for blocking events, reuses
``availability_service.suggest_alternatives`` for alternatives, and composes
safe, factual replies that never contradict the stored calendar data.

Only events stored in this application's database are considered, and the
database is touched only when the meeting details are fully verifiable.
"""

import sqlite3
from datetime import datetime, time as time_value, timedelta

import availability_service
import calendar_service
import db as db_module

STATUS_NOT_DETECTED = "not_detected"
STATUS_UNVERIFIED = "unverified"
STATUS_VERIFIED = "verified"
STATUS_CHECK_FAILED = "check_failed"

DEFAULT_UTC_OFFSET_MINUTES = 330
MIN_UTC_OFFSET_MINUTES = -720
MAX_UTC_OFFSET_MINUTES = 840
MAX_SUGGESTIONS = 3

_MONTH_NAMES = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)


def effective_utc_offset_minutes(value):
    """Return a validated fixed UTC offset in minutes, defaulting to IST."""
    if isinstance(value, bool) or not isinstance(value, int):
        return DEFAULT_UTC_OFFSET_MINUTES
    if value < MIN_UTC_OFFSET_MINUTES or value > MAX_UTC_OFFSET_MINUTES:
        return DEFAULT_UTC_OFFSET_MINUTES
    return value


def _validated_date(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return None
    if parsed.strftime("%Y-%m-%d") != value:
        return None
    return parsed


def _validated_time(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.strptime(value, "%H:%M")
    except ValueError:
        return None
    if parsed.strftime("%H:%M") != value:
        return None
    return parsed


def _validated_duration(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        digits = value.strip()
        value = int(digits) if digits.isdigit() else None
    if not isinstance(value, int):
        return None
    if value < 1 or value > availability_service.MAX_DURATION_MINUTES:
        return None
    return value


def _format_instant(instant, offset_minutes):
    local = instant + timedelta(minutes=offset_minutes)
    return (
        f"{_MONTH_NAMES[local.month - 1]} {local.day}, {local.year}, "
        f"{local.hour:02d}:{local.minute:02d}"
    )


def _format_display(start_utc, end_utc, offset_minutes):
    start_local = start_utc + timedelta(minutes=offset_minutes)
    end_local = end_utc + timedelta(minutes=offset_minutes)
    return (
        f"{_MONTH_NAMES[start_local.month - 1]} {start_local.day}, "
        f"{start_local.year}, {start_local.hour:02d}:{start_local.minute:02d} - "
        f"{end_local.hour:02d}:{end_local.minute:02d}"
    )


def _compose_conflict_reply(section):
    lines = [
        "Hello,",
        "",
        "Thanks for reaching out! Unfortunately, I'm already booked at that time.",
    ]
    if section["suggestions"]:
        lines += ["", "Would any of these alternatives work for you?", ""]
        for suggestion in section["suggestions"]:
            lines.append(f"- {suggestion['display']}")
    else:
        lines += ["", "Could you suggest another time that works for you?"]
    lines += ["", "Best regards"]
    return "\n".join(lines)


def _compose_free_reply(section):
    return "\n".join(
        [
            "Hello,",
            "",
            "Thanks for reaching out! That time should work for me. "
            "Looking forward to discussing this with you.",
            "",
            "Best regards",
        ]
    )


def _compose_clarification_reply(section):
    return "\n".join(
        [
            "Hello,",
            "",
            "Thanks for reaching out! I'd be happy to set this up - could you "
            "confirm the exact date, start time, and duration?",
            "",
            "Best regards",
        ]
    )


def _compose_check_failed_reply(section):
    return "\n".join(
        [
            "Hello,",
            "",
            "Thanks for reaching out! I need to double-check my schedule and "
            "will get back to you shortly to confirm.",
            "",
            "Best regards",
        ]
    )


def _conflict_entries(conflicts, offset_minutes):
    entries = []
    for row in conflicts:
        start = datetime.strptime(row["start_utc"], calendar_service.TIMESTAMP_FORMAT)
        end = datetime.strptime(row["end_utc"], calendar_service.TIMESTAMP_FORMAT)
        entries.append(
            {
                "id": row.get("id"),
                "title": row.get("title") or "(untitled)",
                "status": row.get("status"),
                "start_utc": row["start_utc"],
                "end_utc": row["end_utc"],
                "display": _format_display(start, end, offset_minutes),
            }
        )
    return entries


def _suggestion_entries(suggestions, offset_minutes):
    entries = []
    for item in suggestions:
        start = datetime.strptime(item["start_utc"], calendar_service.TIMESTAMP_FORMAT)
        end = datetime.strptime(item["end_utc"], calendar_service.TIMESTAMP_FORMAT)
        entries.append(
            {
                "rank": item["rank"],
                "start_utc": item["start_utc"],
                "end_utc": item["end_utc"],
                "display": _format_display(start, end, offset_minutes),
            }
        )
    return entries


def evaluate(meeting_hint, utc_offset_minutes=None, db_path_provider=None, user_id=None):
    """Evaluate the model's optional meeting extraction.

    Returns ``(section, replacement_reply)``. ``replacement_reply`` is None
    when the AI reply must be kept unchanged (no meeting request detected).
    """
    offset = effective_utc_offset_minutes(utc_offset_minutes)

    if meeting_hint is None or meeting_hint is False:
        return {"status": STATUS_NOT_DETECTED}, None

    if not isinstance(meeting_hint, dict):
        section = {
            "status": STATUS_UNVERIFIED,
            "reason": "The meeting details could not be understood.",
            "utc_offset_minutes": offset,
            "partial": {"date": None, "time": None, "duration_minutes": None},
        }
        return section, _compose_clarification_reply(section)

    date_parsed = _validated_date(meeting_hint.get("date"))
    time_parsed = _validated_time(meeting_hint.get("time"))
    duration = _validated_duration(meeting_hint.get("duration_minutes"))

    missing = []
    if date_parsed is None:
        missing.append("date")
    if time_parsed is None:
        missing.append("start time")
    if duration is None:
        missing.append("duration")

    if missing:
        section = {
            "status": STATUS_UNVERIFIED,
            "reason": "The email did not state an explicit " + ", ".join(missing) + ".",
            "utc_offset_minutes": offset,
            "partial": {
                "date": date_parsed.strftime("%Y-%m-%d") if date_parsed else None,
                "time": time_parsed.strftime("%H:%M") if time_parsed else None,
                "duration_minutes": duration,
            },
        }
        return section, _compose_clarification_reply(section)

    start_local = datetime.combine(date_parsed.date(), time_value(
        time_parsed.hour, time_parsed.minute
    ))
    start_utc = start_local - timedelta(minutes=offset)
    end_utc = start_utc + timedelta(minutes=duration)

    section = {
        "status": STATUS_VERIFIED,
        "reason": None,
        "utc_offset_minutes": offset,
        "requested": {
            "start_utc": start_utc.strftime(calendar_service.TIMESTAMP_FORMAT),
            "end_utc": end_utc.strftime(calendar_service.TIMESTAMP_FORMAT),
            "duration_minutes": duration,
            "display": _format_display(start_utc, end_utc, offset),
        },
        "has_conflicts": False,
        "conflicts": [],
        "suggestions": [],
        "message": None,
        "disclaimer": availability_service.DISCLAIMER,
    }

    db_path = db_path_provider() if db_path_provider else db_module.DB_PATH

    try:
        conflicts = calendar_service.find_conflicts(
            section["requested"]["start_utc"],
            section["requested"]["end_utc"],
            user_id=user_id,
            db_path=db_path,
        )
    except (sqlite3.Error, OSError, ValueError):
        section["status"] = STATUS_CHECK_FAILED
        section["reason"] = "The SmartMail calendar could not be checked."
        return section, _compose_check_failed_reply(section)

    section["has_conflicts"] = bool(conflicts)
    section["conflicts"] = _conflict_entries(conflicts, offset)

    if conflicts:
        result = None
        try:
            result = availability_service.suggest_alternatives(
                section["requested"]["start_utc"],
                duration,
                utc_offset_minutes=offset,
                max_suggestions=MAX_SUGGESTIONS,
                user_id=user_id,
                db_path=db_path,
            )
        except ValueError:
            result = None
        if result:
            section["suggestions"] = _suggestion_entries(
                result["suggestions"], offset
            )
            section["message"] = result["message"]
        return section, _compose_conflict_reply(section)

    return section, _compose_free_reply(section)
