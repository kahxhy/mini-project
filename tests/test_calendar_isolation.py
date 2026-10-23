import logging
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

with mock.patch.object(threading, "Thread"):
    import app as app_module

import availability_service
import calendar_service
import db as db_module
import meeting_service
import support

logging.disable(logging.CRITICAL)


class CalendarIsolationTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "app.db")

        path_patch = mock.patch.object(app_module, "CALENDAR_DB_PATH", self.db_path)
        path_patch.start()
        self.addCleanup(path_patch.stop)

        init_patch = mock.patch.object(app_module, "_initialized_databases", set())
        init_patch.start()
        self.addCleanup(init_patch.stop)

        self.user_one = support.add_user(
            self.db_path, email="one@example.com", full_name="User One"
        )
        self.user_two = support.add_user(
            self.db_path, email="two@example.com", full_name="User Two"
        )
        self.client_one = app_module.app.test_client()
        self.client_two = app_module.app.test_client()
        support.sign_in_client(self.client_one, self.user_one)
        support.sign_in_client(self.client_two, self.user_two)

    def add_event(self, user_id, title="Owned event", **overrides):
        values = {
            "title": title,
            "start_utc": "2030-10-21T09:00:00Z",
            "end_utc": "2030-10-21T10:00:00Z",
            "user_id": user_id,
        }
        values.update(overrides)
        return calendar_service.add_event(db_path=self.db_path, **values)

    def test_list_reads_only_the_signed_in_users_events(self):
        self.add_event(self.user_one, "User one event")
        self.add_event(self.user_two, "User two event")

        response_one = self.client_one.get(
            "/api/calendar/events",
            query_string={
                "start_utc": "2030-10-21T00:00:00Z",
                "end_utc": "2030-10-22T00:00:00Z",
            },
        )
        response_two = self.client_two.get(
            "/api/calendar/events",
            query_string={
                "start_utc": "2030-10-21T00:00:00Z",
                "end_utc": "2030-10-22T00:00:00Z",
            },
        )
        self.assertEqual(
            [event["title"] for event in response_one.get_json()["events"]],
            ["User one event"],
        )
        self.assertEqual(
            [event["title"] for event in response_two.get_json()["events"]],
            ["User two event"],
        )

    def test_legacy_unowned_events_are_hidden_from_authenticated_users(self):
        connection = db_module.get_connection(self.db_path)
        try:
            with connection:
                connection.execute(
                    "INSERT INTO calendar_events (title, start_utc, end_utc) "
                    "VALUES (?, ?, ?)",
                    ("Legacy", "2030-10-21T09:00:00Z", "2030-10-21T10:00:00Z"),
                )
        finally:
            connection.close()

        response = self.client_one.get(
            "/api/calendar/events",
            query_string={
                "start_utc": "2030-10-21T00:00:00Z",
                "end_utc": "2030-10-22T00:00:00Z",
            },
        )
        self.assertEqual(response.get_json()["events"], [])
        self.assertEqual(
            calendar_service.find_conflicts(
                "2030-10-21T09:00:00Z",
                "2030-10-21T10:00:00Z",
                user_id=self.user_one,
                db_path=self.db_path,
            ),
            [],
        )

    def test_created_events_are_owned_by_the_signed_in_user(self):
        response = self.client_one.post(
            "/api/calendar/events",
            json={
                "title": "Created by one",
                "start_utc": "2030-10-21T11:00:00Z",
                "end_utc": "2030-10-21T12:00:00Z",
            },
        )
        self.assertEqual(response.status_code, 201)
        event_id = response.get_json()["id"]
        connection = db_module.get_connection(self.db_path)
        try:
            row = connection.execute(
                "SELECT user_id FROM calendar_events WHERE id = ?", (event_id,)
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(row["user_id"], self.user_one)

    def test_other_users_cannot_update_or_delete_an_event(self):
        event_id = self.add_event(self.user_one)

        update = self.client_two.put(
            f"/api/calendar/events/{event_id}", json={"title": "Hijacked"}
        )
        delete = self.client_two.delete(f"/api/calendar/events/{event_id}")
        self.assertEqual(update.status_code, 404)
        self.assertEqual(delete.status_code, 404)

        connection = db_module.get_connection(self.db_path)
        try:
            row = connection.execute(
                "SELECT title FROM calendar_events WHERE id = ?", (event_id,)
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(row["title"], "Owned event")

    def test_conflicts_and_suggestions_use_only_the_users_calendar(self):
        self.add_event(self.user_one, "Busy")
        payload = {
            "start_utc": "2030-10-21T09:00:00Z",
            "end_utc": "2030-10-21T10:00:00Z",
        }
        one = self.client_one.post("/api/calendar/conflicts", json=payload).get_json()
        two = self.client_two.post("/api/calendar/conflicts", json=payload).get_json()
        self.assertTrue(one["has_conflicts"])
        self.assertFalse(two["has_conflicts"])

        suggestion_payload = {
            "requested_start_utc": payload["start_utc"],
            "duration_minutes": 60,
            "now_utc": "2030-10-21T08:00:00Z",
        }
        one_suggestions = self.client_one.post(
            "/api/calendar/suggestions", json=suggestion_payload
        ).get_json()
        two_suggestions = self.client_two.post(
            "/api/calendar/suggestions", json=suggestion_payload
        ).get_json()
        self.assertFalse(one_suggestions["requested_is_free"])
        self.assertTrue(two_suggestions["requested_is_free"])

    def test_meeting_evaluation_is_scoped_to_the_user(self):
        self.add_event(self.user_one, "Busy")
        hint = {"date": "2030-10-21", "time": "14:30", "duration_minutes": 30}

        one_section, _ = meeting_service.evaluate(
            hint,
            utc_offset_minutes=330,
            db_path_provider=lambda: self.db_path,
            user_id=self.user_one,
        )
        two_section, _ = meeting_service.evaluate(
            hint,
            utc_offset_minutes=330,
            db_path_provider=lambda: self.db_path,
            user_id=self.user_two,
        )
        self.assertTrue(one_section["has_conflicts"])
        self.assertFalse(two_section["has_conflicts"])

    def test_service_level_queries_are_scoped(self):
        event_id = self.add_event(self.user_one)
        range_args = ("2030-10-21T00:00:00Z", "2030-10-22T00:00:00Z")

        self.assertEqual(
            len(calendar_service.list_events(*range_args, user_id=self.user_one, db_path=self.db_path)),
            1,
        )
        self.assertEqual(
            calendar_service.list_events(*range_args, user_id=self.user_two, db_path=self.db_path),
            [],
        )
        self.assertFalse(
            calendar_service.update_event(
                event_id, user_id=self.user_two, db_path=self.db_path, title="No"
            )
        )
        self.assertFalse(
            calendar_service.delete_event(
                event_id, user_id=self.user_two, db_path=self.db_path
            )
        )
        self.assertEqual(
            availability_service.suggest_alternatives(
                "2030-10-21T09:00:00Z",
                60,
                now_utc="2030-10-21T08:00:00Z",
                user_id=self.user_one,
                db_path=self.db_path,
            )["suggestions"][0]["start_utc"],
            "2030-10-21T10:00:00Z",
        )


if __name__ == "__main__":
    unittest.main()
