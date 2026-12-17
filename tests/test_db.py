import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import db as db_module

EXPECTED_COLUMNS = {
    "id",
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
    "user_id",
    "created_at",
    "updated_at",
}


class DatabaseTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "app.db")


class InitTests(DatabaseTestCase):
    def test_init_creates_database_file_including_missing_parent(self):
        nested_path = os.path.join(self.tmp.name, "data", "app.db")
        self.assertFalse(os.path.exists(nested_path))
        db_module.init_db(nested_path)
        self.assertTrue(os.path.exists(nested_path))

    def test_user_version_is_three_after_init(self):
        version = db_module.init_db(self.db_path)
        self.assertEqual(version, 3)

    def test_repeated_init_is_safe_and_keeps_data(self):
        db_module.init_db(self.db_path)
        connection = db_module.get_connection(self.db_path)
        try:
            with connection:
                connection.execute(
                    "INSERT INTO calendar_events (title, start_utc, end_utc) "
                    "VALUES (?, ?, ?)",
                    ("Kept event", "2026-10-18T09:00:00Z", "2026-10-18T10:00:00Z"),
                )
        finally:
            connection.close()

        version = db_module.init_db(self.db_path)
        self.assertEqual(version, 3)

        connection = db_module.get_connection(self.db_path)
        try:
            count = connection.execute(
                "SELECT COUNT(*) FROM calendar_events"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(count, 1)

    def test_calendar_events_has_expected_columns(self):
        db_module.init_db(self.db_path)
        connection = db_module.get_connection(self.db_path)
        try:
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(calendar_events)")
            }
        finally:
            connection.close()
        self.assertEqual(columns, EXPECTED_COLUMNS)

    def test_users_table_exists(self):
        db_module.init_db(self.db_path)
        connection = db_module.get_connection(self.db_path)
        try:
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(users)")
            }
        finally:
            connection.close()
        self.assertEqual(
            columns,
            {"id", "full_name", "email", "password_hash", "created_at"},
        )

    def test_migration_preserves_legacy_events_as_unowned(self):
        connection = db_module.get_connection(self.db_path)
        try:
            with connection:
                db_module._migration_001_calendar_events(connection)
                connection.execute(
                    "INSERT INTO calendar_events (title, start_utc, end_utc) "
                    "VALUES (?, ?, ?)",
                    ("Legacy event", "2030-10-21T09:00:00Z", "2030-10-21T10:00:00Z"),
                )
                connection.execute("PRAGMA user_version = 1")
        finally:
            connection.close()

        self.assertEqual(db_module.init_db(self.db_path), 3)
        connection = db_module.get_connection(self.db_path)
        try:
            row = connection.execute(
                "SELECT * FROM calendar_events WHERE title = 'Legacy event'"
            ).fetchone()
        finally:
            connection.close()
        self.assertIsNone(row["user_id"])

    def test_password_reset_codes_table_exists(self):
        db_module.init_db(self.db_path)
        connection = db_module.get_connection(self.db_path)
        try:
            columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(password_reset_codes)"
                )
            }
        finally:
            connection.close()
        self.assertEqual(
            columns,
            {
                "id",
                "user_id",
                "code_hash",
                "expires_at",
                "attempts",
                "consumed_at",
                "created_at",
            },
        )

    def test_password_reset_codes_index_exists(self):
        db_module.init_db(self.db_path)
        connection = db_module.get_connection(self.db_path)
        try:
            rows = connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' "
                "AND name = 'idx_password_reset_codes_user_expires'"
            ).fetchall()
        finally:
            connection.close()
        self.assertEqual(len(rows), 1)

    def test_start_end_index_exists(self):
        db_module.init_db(self.db_path)
        connection = db_module.get_connection(self.db_path)
        try:
            rows = connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' "
                "AND name = 'idx_calendar_events_start_end'"
            ).fetchall()
        finally:
            connection.close()
        self.assertEqual(len(rows), 1)


class ConnectionTests(DatabaseTestCase):
    def test_foreign_keys_are_enabled(self):
        connection = db_module.get_connection(self.db_path)
        self.addCleanup(connection.close)
        enabled = connection.execute("PRAGMA foreign_keys").fetchone()[0]
        self.assertEqual(enabled, 1)


class ImportSafetyTests(unittest.TestCase):
    def test_import_does_not_create_database_file(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        shutil.copy(
            os.path.join(PROJECT_ROOT, "db.py"), os.path.join(tmp.name, "db.py")
        )
        result = subprocess.run(
            [sys.executable, "-c", "import db, os; print(os.path.exists(db.DB_PATH))"],
            cwd=tmp.name,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "False")
        self.assertFalse(os.path.exists(os.path.join(tmp.name, "data")))

    def test_default_path_is_inside_project(self):
        expected = os.path.join(PROJECT_ROOT, "data", "app.db")
        self.assertEqual(os.path.abspath(db_module.DB_PATH), expected)


class CalendarEventTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        db_module.init_db(self.db_path)

    def _insert_event(self, connection, **values):
        columns = ", ".join(values.keys())
        placeholders = ", ".join(f":{key}" for key in values)
        cursor = connection.execute(
            f"INSERT INTO calendar_events ({columns}) VALUES ({placeholders})",
            values,
        )
        return cursor.lastrowid

    def _expect_integrity_error(self, **values):
        connection = db_module.get_connection(self.db_path)
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                with connection:
                    self._insert_event(connection, **values)
        finally:
            connection.close()

    def test_insert_and_retrieve_event(self):
        connection = db_module.get_connection(self.db_path)
        try:
            with connection:
                event_id = self._insert_event(
                    connection,
                    title="Project meeting",
                    description="Prepare slides",
                    event_type="meeting",
                    start_utc="2026-10-19T09:00:00Z",
                    end_utc="2026-10-19T10:30:00Z",
                    timezone="Asia/Kolkata",
                    location="Room 4",
                )
            row = connection.execute(
                "SELECT * FROM calendar_events WHERE id = ?", (event_id,)
            ).fetchone()
        finally:
            connection.close()

        self.assertEqual(row["title"], "Project meeting")
        self.assertEqual(row["description"], "Prepare slides")
        self.assertEqual(row["event_type"], "meeting")
        self.assertEqual(row["start_utc"], "2026-10-19T09:00:00Z")
        self.assertEqual(row["end_utc"], "2026-10-19T10:30:00Z")
        self.assertEqual(row["timezone"], "Asia/Kolkata")
        self.assertEqual(row["location"], "Room 4")
        self.assertEqual(row["all_day"], 0)
        self.assertEqual(row["status"], "confirmed")
        self.assertIsNone(row["source_email_id"])
        self.assertTrue(row["created_at"])
        self.assertTrue(row["updated_at"])

    def test_all_day_event_defaults(self):
        connection = db_module.get_connection(self.db_path)
        try:
            with connection:
                event_id = self._insert_event(
                    connection,
                    title="Exam day",
                    event_type="exam",
                    start_utc="2026-10-20T00:00:00Z",
                    end_utc="2026-10-20T23:59:59Z",
                    all_day=1,
                )
            row = connection.execute(
                "SELECT * FROM calendar_events WHERE id = ?", (event_id,)
            ).fetchone()
        finally:
            connection.close()

        self.assertEqual(row["all_day"], 1)
        self.assertEqual(row["event_type"], "exam")

    def test_end_before_start_is_rejected(self):
        self._expect_integrity_error(
            title="Bad times",
            start_utc="2026-10-19T10:00:00Z",
            end_utc="2026-10-19T09:00:00Z",
        )

    def test_invalid_status_is_rejected(self):
        self._expect_integrity_error(
            title="Bad status",
            start_utc="2026-10-19T09:00:00Z",
            end_utc="2026-10-19T10:00:00Z",
            status="maybe",
        )

    def test_invalid_all_day_is_rejected(self):
        self._expect_integrity_error(
            title="Bad flag",
            start_utc="2026-10-19T09:00:00Z",
            end_utc="2026-10-19T10:00:00Z",
            all_day=2,
        )

    def test_empty_title_is_rejected(self):
        self._expect_integrity_error(
            title="   ",
            start_utc="2026-10-19T09:00:00Z",
            end_utc="2026-10-19T10:00:00Z",
        )


if __name__ == "__main__":
    unittest.main()
