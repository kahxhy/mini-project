from datetime import datetime

import db as db_module

TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

VALID_EVENT_TYPES = {"class", "meeting", "exam", "appointment", "personal", "other"}
VALID_STATUSES = {"confirmed", "tentative", "cancelled"}
BLOCKING_STATUSES = ("confirmed", "tentative")

EDITABLE_FIELDS = (
    "title",
    "description",
    "event_type",
    "start_utc",
    "end_utc",
    "all_day",
    "timezone",
    "location",
    "status",
    "source_email_id",
)

_TIMESTAMP_MESSAGE = (
    "{field} must be a UTC timestamp in YYYY-MM-DDTHH:MM:SSZ format "
    "(for example 2026-10-19T09:00:00Z)"
)


def _validate_timestamp(value, field_name):
    if not isinstance(value, str):
        raise ValueError(_TIMESTAMP_MESSAGE.format(field=field_name))
    try:
        parsed = datetime.strptime(value, TIMESTAMP_FORMAT)
    except ValueError:
        raise ValueError(_TIMESTAMP_MESSAGE.format(field=field_name)) from None
    if parsed.strftime(TIMESTAMP_FORMAT) != value:
        raise ValueError(_TIMESTAMP_MESSAGE.format(field=field_name))
    return parsed


def _validate_range(start_utc, end_utc):
    start = _validate_timestamp(start_utc, "start_utc")
    end = _validate_timestamp(end_utc, "end_utc")
    if end < start:
        raise ValueError("end_utc must be the same as or later than start_utc")
    return start, end


def _validate_all_day(value):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int) and value in (0, 1):
        return value
    raise ValueError("all_day must be True, False, 0, or 1")


def _validate_user_id(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("user_id must be None or a positive integer")
    return value


def _validate_source_email_id(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("source_email_id must be None or a positive integer")
    return value


def _validate_event_id(value, field_name="event_id"):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{field_name} must be a positive integer")
    return value


def _validated_event_values(
    title,
    start_utc,
    end_utc,
    description,
    event_type,
    all_day,
    timezone,
    location,
    status,
    source_email_id,
):
    if not isinstance(title, str) or not title.strip():
        raise ValueError("title must be a non-empty string")
    _validate_range(start_utc, end_utc)
    if not isinstance(description, str):
        raise ValueError("description must be a string")
    if not isinstance(location, str):
        raise ValueError("location must be a string")
    if not isinstance(timezone, str) or not timezone.strip():
        raise ValueError("timezone must be a non-empty string")
    if not isinstance(event_type, str) or event_type.strip().lower() not in VALID_EVENT_TYPES:
        raise ValueError(
            "event_type must be one of: " + ", ".join(sorted(VALID_EVENT_TYPES))
        )
    if not isinstance(status, str) or status.strip().lower() not in VALID_STATUSES:
        raise ValueError("status must be one of: " + ", ".join(sorted(VALID_STATUSES)))
    return {
        "title": title.strip(),
        "description": description,
        "event_type": event_type.strip().lower(),
        "start_utc": start_utc,
        "end_utc": end_utc,
        "all_day": _validate_all_day(all_day),
        "timezone": timezone,
        "location": location,
        "status": status.strip().lower(),
        "source_email_id": _validate_source_email_id(source_email_id),
    }


def add_event(
    title,
    start_utc,
    end_utc,
    description="",
    event_type="other",
    all_day=False,
    timezone="UTC",
    location="",
    status="confirmed",
    source_email_id=None,
    user_id=None,
    db_path=db_module.DB_PATH,
):
    """Insert one calendar event and return its new id."""
    user_id = _validate_user_id(user_id)
    values = _validated_event_values(
        title,
        start_utc,
        end_utc,
        description,
        event_type,
        all_day,
        timezone,
        location,
        status,
        source_email_id,
    )
    connection = db_module.get_connection(db_path)
    try:
        with connection:
            cursor = connection.execute(
                """
                INSERT INTO calendar_events
                    (title, description, event_type, start_utc, end_utc, all_day,
                     timezone, location, status, source_email_id, user_id)
                VALUES
                    (:title, :description, :event_type, :start_utc, :end_utc,
                     :all_day, :timezone, :location, :status, :source_email_id,
                     :user_id)
                """,
                {**values, "user_id": user_id},
            )
            return cursor.lastrowid
    finally:
        connection.close()


def list_events(start_utc, end_utc, user_id=None, db_path=db_module.DB_PATH):
    """Return the user's events overlapping the range, ordered by start time."""
    _validate_range(start_utc, end_utc)
    user_id = _validate_user_id(user_id)
    connection = db_module.get_connection(db_path)
    try:
        rows = connection.execute(
            """
            SELECT * FROM calendar_events
            WHERE user_id IS ? AND start_utc < ? AND end_utc > ?
            ORDER BY start_utc, id
            """,
            (user_id, end_utc, start_utc),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        connection.close()


def update_event(event_id, user_id=None, db_path=db_module.DB_PATH, **fields):
    """Update fields on one owned event; False when it is not found."""
    _validate_event_id(event_id)
    user_id = _validate_user_id(user_id)
    if not fields:
        raise ValueError("update_event needs at least one field to change")
    unknown = sorted(set(fields) - set(EDITABLE_FIELDS))
    if unknown:
        raise ValueError("unexpected field(s): " + ", ".join(unknown))

    connection = db_module.get_connection(db_path)
    try:
        row = connection.execute(
            "SELECT * FROM calendar_events WHERE id = ? AND user_id IS ?",
            (event_id, user_id),
        ).fetchone()
        if row is None:
            return False
        current = dict(row)
        current.update(fields)
        values = _validated_event_values(
            current["title"],
            current["start_utc"],
            current["end_utc"],
            current["description"],
            current["event_type"],
            current["all_day"],
            current["timezone"],
            current["location"],
            current["status"],
            current["source_email_id"],
        )
        with connection:
            connection.execute(
                """
                UPDATE calendar_events SET
                    title = :title,
                    description = :description,
                    event_type = :event_type,
                    start_utc = :start_utc,
                    end_utc = :end_utc,
                    all_day = :all_day,
                    timezone = :timezone,
                    location = :location,
                    status = :status,
                    source_email_id = :source_email_id,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                WHERE id = :id AND user_id IS :user_id
                """,
                {**values, "id": event_id, "user_id": user_id},
            )
        return True
    finally:
        connection.close()


def delete_event(event_id, user_id=None, db_path=db_module.DB_PATH):
    """Delete one owned event; True when a row was removed."""
    _validate_event_id(event_id)
    user_id = _validate_user_id(user_id)
    connection = db_module.get_connection(db_path)
    try:
        with connection:
            cursor = connection.execute(
                "DELETE FROM calendar_events WHERE id = ? AND user_id IS ?",
                (event_id, user_id),
            )
            return cursor.rowcount > 0
    finally:
        connection.close()


def find_conflicts(
    start_utc, end_utc, exclude_event_id=None, user_id=None,
    db_path=db_module.DB_PATH,
):
    """Return the user's blocking events overlapping the given time."""
    _validate_range(start_utc, end_utc)
    user_id = _validate_user_id(user_id)
    if exclude_event_id is not None:
        _validate_event_id(exclude_event_id, "exclude_event_id")

    placeholders = ", ".join("?" for _ in BLOCKING_STATUSES)
    query = (
        f"SELECT * FROM calendar_events WHERE user_id IS ? "
        f"AND status IN ({placeholders}) AND start_utc < ? AND end_utc > ?"
    )
    parameters = [user_id, *BLOCKING_STATUSES, end_utc, start_utc]
    if exclude_event_id is not None:
        query += " AND id != ?"
        parameters.append(exclude_event_id)
    query += " ORDER BY start_utc, id"

    connection = db_module.get_connection(db_path)
    try:
        rows = connection.execute(query, parameters).fetchall()
        return [dict(row) for row in rows]
    finally:
        connection.close()
