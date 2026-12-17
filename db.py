import os
import sqlite3

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(PROJECT_ROOT, "data", "app.db")


def get_connection(db_path=DB_PATH):
    """Open a short-lived SQLite connection with foreign keys enforced."""
    directory = os.path.dirname(os.path.abspath(db_path))
    os.makedirs(directory, exist_ok=True)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _migration_001_calendar_events(connection):
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS calendar_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL CHECK (length(trim(title)) > 0),
            description TEXT NOT NULL DEFAULT '',
            event_type TEXT NOT NULL DEFAULT 'other',
            start_utc TEXT NOT NULL,
            end_utc TEXT NOT NULL,
            all_day INTEGER NOT NULL DEFAULT 0 CHECK (all_day IN (0, 1)),
            timezone TEXT NOT NULL DEFAULT 'UTC',
            location TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'confirmed'
                CHECK (status IN ('confirmed', 'tentative', 'cancelled')),
            source_email_id INTEGER,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            CHECK (end_utc >= start_utc)
        )
        """
    )
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_calendar_events_start_end
            ON calendar_events (start_utc, end_utc)
        """
    )


def _migration_002_users_and_event_ownership(connection):
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            full_name TEXT NOT NULL CHECK (length(trim(full_name)) > 0),
            email TEXT NOT NULL COLLATE NOCASE UNIQUE
                CHECK (length(trim(email)) > 0),
            password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        )
        """
    )
    columns = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(calendar_events)")
    }
    if "user_id" not in columns:
        connection.execute(
            "ALTER TABLE calendar_events ADD COLUMN user_id INTEGER "
            "REFERENCES users(id)"
        )
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_calendar_events_user_start_end
            ON calendar_events (user_id, start_utc, end_utc)
        """
    )


def _migration_003_password_reset_codes(connection):
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS password_reset_codes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            code_hash TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            consumed_at TEXT,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        )
        """
    )
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_password_reset_codes_user_expires
            ON password_reset_codes (user_id, expires_at)
        """
    )


MIGRATIONS = [
    _migration_001_calendar_events,
    _migration_002_users_and_event_ownership,
    _migration_003_password_reset_codes,
]


def init_db(db_path=DB_PATH):
    """Create or upgrade the database, applying only missing migrations."""
    connection = get_connection(db_path)
    try:
        connection.execute("PRAGMA journal_mode = WAL")
        current_version = connection.execute("PRAGMA user_version").fetchone()[0]
        for version, migration in enumerate(MIGRATIONS, start=1):
            if version <= current_version:
                continue
            with connection:
                migration(connection)
                connection.execute(f"PRAGMA user_version = {version}")
        return connection.execute("PRAGMA user_version").fetchone()[0]
    finally:
        connection.close()
