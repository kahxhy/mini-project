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

with mock.patch.object(threading, "Thread") as _thread_patch:
    import app as app_module

import availability_service
import calendar_service
import db as db_module
import support

logging.disable(logging.CRITICAL)

DEFAULT_DB_EXISTED_AT_IMPORT = os.path.exists(db_module.DB_PATH)

DEMO_KEYS = {
    "category",
    "summary",
    "suggested_reply",
    "demo",
    "provider",
    "mode",
    "note",
    "meeting",
}
RESULT_KEYS = {
    "requested",
    "requested_is_free",
    "requested_conflicts",
    "suggestions",
    "searched_from_utc",
    "searched_until_utc",
    "message",
    "disclaimer",
}


class CalendarApiTestCase(unittest.TestCase):
    AUTHENTICATED = True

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

        self.client = app_module.app.test_client()
        if self.AUTHENTICATED:
            self.user_id = support.add_user(self.db_path)
            support.sign_in_client(self.client, self.user_id)

    def tearDown(self):
        self.assertEqual(
            os.path.exists(db_module.DB_PATH), DEFAULT_DB_EXISTED_AT_IMPORT
        )

    def seed(self, **overrides):
        db_module.init_db(self.db_path)
        values = {
            "title": "Team meeting",
            "start_utc": "2026-10-19T09:00:00Z",
            "end_utc": "2026-10-19T10:00:00Z",
            "user_id": self.user_id,
        }
        values.update(overrides)
        return calendar_service.add_event(db_path=self.db_path, **values)

    def fetch(self, event_id):
        connection = db_module.get_connection(self.db_path)
        try:
            row = connection.execute(
                "SELECT * FROM calendar_events WHERE id = ?", (event_id,)
            ).fetchone()
            return dict(row) if row is not None else None
        finally:
            connection.close()


class LazyDatabaseTests(CalendarApiTestCase):
    AUTHENTICATED = False

    def test_import_and_setup_do_not_create_database(self):
        self.assertFalse(os.path.exists(self.db_path))

    def test_public_pages_do_not_create_database(self):
        for path in ("/", "/welcome", "/login", "/register"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
        self.assertFalse(os.path.exists(self.db_path))

    def test_unauthenticated_calendar_request_does_not_create_database(self):
        response = self.client.get(
            "/api/calendar/events",
            query_string={
                "start_utc": "2026-10-19T00:00:00Z",
                "end_utc": "2026-10-20T00:00:00Z",
            },
        )
        self.assertEqual(response.status_code, 401)
        self.assertFalse(os.path.exists(self.db_path))


class GetEventsTests(CalendarApiTestCase):
    def test_returns_empty_list_for_empty_calendar(self):
        response = self.client.get(
            "/api/calendar/events",
            query_string={
                "start_utc": "2026-10-19T00:00:00Z",
                "end_utc": "2026-10-26T00:00:00Z",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"events": [], "count": 0})

    def test_returns_events_in_range_only(self):
        self.seed(title="Monday meeting")
        self.seed(
            title="Tuesday class",
            start_utc="2026-10-20T09:00:00Z",
            end_utc="2026-10-20T10:00:00Z",
        )
        self.seed(
            title="Next month",
            start_utc="2026-11-01T09:00:00Z",
            end_utc="2026-11-01T10:00:00Z",
        )
        response = self.client.get(
            "/api/calendar/events",
            query_string={
                "start_utc": "2026-10-19T00:00:00Z",
                "end_utc": "2026-10-21T00:00:00Z",
            },
        )
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["count"], 2)
        self.assertEqual(
            [event["title"] for event in data["events"]],
            ["Monday meeting", "Tuesday class"],
        )
        first = data["events"][0]
        for key in (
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
            "created_at",
            "updated_at",
        ):
            self.assertIn(key, first)

    def test_requires_start_and_end_params(self):
        self.assertEqual(self.client.get("/api/calendar/events").status_code, 400)
        response = self.client.get(
            "/api/calendar/events",
            query_string={"start_utc": "2026-10-19T00:00:00Z"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("start_utc", response.get_json()["error"])

    def test_rejects_invalid_timestamps(self):
        response = self.client.get(
            "/api/calendar/events",
            query_string={"start_utc": "not-a-date", "end_utc": "2026-10-20T00:00:00Z"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("start_utc", response.get_json()["error"])

    def test_rejects_inverted_range(self):
        response = self.client.get(
            "/api/calendar/events",
            query_string={
                "start_utc": "2026-10-19T12:00:00Z",
                "end_utc": "2026-10-19T09:00:00Z",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("end_utc", response.get_json()["error"])


class CreateEventTests(CalendarApiTestCase):
    def post(self, payload):
        return self.client.post("/api/calendar/events", json=payload)

    def test_creates_event_and_returns_201_with_id(self):
        response = self.post(
            {
                "title": "Project meeting",
                "start_utc": "2026-10-20T09:00:00Z",
                "end_utc": "2026-10-20T10:00:00Z",
            }
        )
        self.assertEqual(response.status_code, 201)
        data = response.get_json()
        self.assertIsInstance(data["id"], int)
        self.assertIsNotNone(self.fetch(data["id"]))

    def test_created_event_has_service_defaults(self):
        response = self.post(
            {
                "title": "Solo event",
                "start_utc": "2026-10-20T09:00:00Z",
                "end_utc": "2026-10-20T10:00:00Z",
            }
        )
        row = self.fetch(response.get_json()["id"])
        self.assertEqual(row["status"], "confirmed")
        self.assertEqual(row["event_type"], "other")
        self.assertEqual(row["all_day"], 0)
        self.assertEqual(row["timezone"], "UTC")
        self.assertEqual(row["description"], "")
        self.assertEqual(row["location"], "")
        self.assertIsNone(row["source_email_id"])

    def test_accepts_optional_fields(self):
        response = self.post(
            {
                "title": "Project meeting",
                "start_utc": "2026-10-20T09:00:00Z",
                "end_utc": "2026-10-20T10:00:00Z",
                "description": "Prepare slides",
                "event_type": "meeting",
                "all_day": True,
                "timezone": "Asia/Kolkata",
                "location": "Room 4",
                "status": "tentative",
                "source_email_id": 7,
            }
        )
        self.assertEqual(response.status_code, 201)
        row = self.fetch(response.get_json()["id"])
        self.assertEqual(row["description"], "Prepare slides")
        self.assertEqual(row["event_type"], "meeting")
        self.assertEqual(row["all_day"], 1)
        self.assertEqual(row["timezone"], "Asia/Kolkata")
        self.assertEqual(row["location"], "Room 4")
        self.assertEqual(row["status"], "tentative")
        self.assertEqual(row["source_email_id"], 7)

    def test_rejects_non_json_body(self):
        response = self.client.post(
            "/api/calendar/events", data="not json", content_type="text/plain"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("JSON object", response.get_json()["error"])

    def test_rejects_json_array_body(self):
        response = self.post([])
        self.assertEqual(response.status_code, 400)
        self.assertIn("JSON object", response.get_json()["error"])

    def test_rejects_missing_title(self):
        response = self.post(
            {"start_utc": "2026-10-20T09:00:00Z", "end_utc": "2026-10-20T10:00:00Z"}
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("title", response.get_json()["error"])

    def test_rejects_invalid_timestamp(self):
        response = self.post(
            {
                "title": "Bad time",
                "start_utc": "2026-10-20 09:00:00",
                "end_utc": "2026-10-20T10:00:00Z",
            }
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("start_utc", response.get_json()["error"])

    def test_rejects_end_before_start(self):
        response = self.post(
            {
                "title": "Backwards",
                "start_utc": "2026-10-20T10:00:00Z",
                "end_utc": "2026-10-20T09:00:00Z",
            }
        )
        self.assertEqual(response.status_code, 400)

    def test_rejects_invalid_event_type_and_status(self):
        base = {
            "title": "Bad enum",
            "start_utc": "2026-10-20T09:00:00Z",
            "end_utc": "2026-10-20T10:00:00Z",
        }
        response = self.post({**base, "event_type": "holiday"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("event_type", response.get_json()["error"])
        response = self.post({**base, "status": "pending"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("status", response.get_json()["error"])


class UpdateEventTests(CalendarApiTestCase):
    def put(self, event_id, payload):
        return self.client.put(f"/api/calendar/events/{event_id}", json=payload)

    def test_updates_fields(self):
        event_id = self.seed()
        response = self.put(
            event_id,
            {
                "title": "Renamed meeting",
                "end_utc": "2026-10-19T11:00:00Z",
                "location": "Room 9",
                "status": "cancelled",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"id": event_id, "updated": True})
        row = self.fetch(event_id)
        self.assertEqual(row["title"], "Renamed meeting")
        self.assertEqual(row["end_utc"], "2026-10-19T11:00:00Z")
        self.assertEqual(row["location"], "Room 9")
        self.assertEqual(row["status"], "cancelled")

    def test_returns_404_for_unknown_id(self):
        response = self.put(999, {"title": "Nobody"})
        self.assertEqual(response.status_code, 404)
        self.assertIn("999", response.get_json()["error"])

    def test_rejects_non_integer_id(self):
        response = self.put("abc", {"title": "Bad id"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("positive integer", response.get_json()["error"])

    def test_rejects_non_positive_id(self):
        response = self.put(0, {"title": "Zero"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("positive integer", response.get_json()["error"])

    def test_rejects_empty_update(self):
        event_id = self.seed()
        response = self.put(event_id, {})
        self.assertEqual(response.status_code, 400)
        self.assertIn("field", response.get_json()["error"])

    def test_rejects_invalid_merged_range(self):
        event_id = self.seed()
        response = self.put(event_id, {"start_utc": "2026-10-19T12:00:00Z"})
        self.assertEqual(response.status_code, 400)
        row = self.fetch(event_id)
        self.assertEqual(row["start_utc"], "2026-10-19T09:00:00Z")
        self.assertEqual(row["end_utc"], "2026-10-19T10:00:00Z")

    def test_rejects_non_json_body(self):
        event_id = self.seed()
        response = self.client.put(
            f"/api/calendar/events/{event_id}", data="not json", content_type="text/plain"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("JSON object", response.get_json()["error"])


class DeleteEventTests(CalendarApiTestCase):
    def test_deletes_event_then_404(self):
        event_id = self.seed()
        response = self.client.delete(f"/api/calendar/events/{event_id}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"id": event_id, "deleted": True})
        self.assertIsNone(self.fetch(event_id))
        again = self.client.delete(f"/api/calendar/events/{event_id}")
        self.assertEqual(again.status_code, 404)
        self.assertIn(str(event_id), again.get_json()["error"])

    def test_rejects_invalid_id(self):
        response = self.client.delete("/api/calendar/events/abc")
        self.assertEqual(response.status_code, 400)
        response = self.client.delete("/api/calendar/events/0")
        self.assertEqual(response.status_code, 400)
        self.assertIn("positive integer", response.get_json()["error"])


class ConflictsEndpointTests(CalendarApiTestCase):
    def post(self, payload):
        return self.client.post("/api/calendar/conflicts", json=payload)

    def test_reports_overlap(self):
        self.seed(title="Existing", status="confirmed")
        response = self.post(
            {
                "start_utc": "2026-10-19T09:30:00Z",
                "end_utc": "2026-10-19T10:30:00Z",
            }
        )
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertTrue(data["has_conflicts"])
        self.assertEqual([event["title"] for event in data["conflicts"]], ["Existing"])
        self.assertIn("database", data["disclaimer"])

    def test_touching_times_do_not_conflict(self):
        self.seed()
        for start, end in (
            ("2026-10-19T10:00:00Z", "2026-10-19T11:00:00Z"),
            ("2026-10-19T08:00:00Z", "2026-10-19T09:00:00Z"),
        ):
            response = self.post({"start_utc": start, "end_utc": end})
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.get_json()["has_conflicts"])

    def test_cancelled_events_do_not_conflict(self):
        self.seed(status="cancelled")
        response = self.post(
            {"start_utc": "2026-10-19T09:30:00Z", "end_utc": "2026-10-19T10:00:00Z"}
        )
        self.assertFalse(response.get_json()["has_conflicts"])

    def test_tentative_events_do_conflict(self):
        self.seed(status="tentative")
        response = self.post(
            {"start_utc": "2026-10-19T09:30:00Z", "end_utc": "2026-10-19T10:00:00Z"}
        )
        self.assertTrue(response.get_json()["has_conflicts"])

    def test_exclude_event_id_skips_that_event(self):
        event_id = self.seed()
        payload = {
            "start_utc": "2026-10-19T09:30:00Z",
            "end_utc": "2026-10-19T10:00:00Z",
        }
        self.assertTrue(self.post(payload).get_json()["has_conflicts"])
        response = self.post({**payload, "exclude_event_id": event_id})
        self.assertFalse(response.get_json()["has_conflicts"])

    def test_rejects_invalid_inputs(self):
        response = self.post({"end_utc": "2026-10-19T10:00:00Z"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("start_utc", response.get_json()["error"])
        response = self.post({"start_utc": "bad", "end_utc": "2026-10-19T10:00:00Z"})
        self.assertEqual(response.status_code, 400)
        response = self.post(
            {
                "start_utc": "2026-10-19T09:00:00Z",
                "end_utc": "2026-10-19T10:00:00Z",
                "exclude_event_id": "5",
            }
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("exclude_event_id", response.get_json()["error"])
        response = self.client.post(
            "/api/calendar/conflicts", data="not json", content_type="text/plain"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("JSON object", response.get_json()["error"])


class SuggestionsEndpointTests(CalendarApiTestCase):
    def post(self, payload):
        return self.client.post("/api/calendar/suggestions", json=payload)

    def test_returns_full_contract(self):
        response = self.post(
            {
                "requested_start_utc": "2026-10-19T09:00:00Z",
                "duration_minutes": 60,
                "now_utc": "2026-10-19T08:00:00Z",
            }
        )
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(set(data.keys()), RESULT_KEYS)
        self.assertEqual(data["disclaimer"], availability_service.DISCLAIMER)
        self.assertTrue(data["requested_is_free"])
        self.assertEqual(data["suggestions"][0]["start_utc"], "2026-10-19T09:30:00Z")
        self.assertEqual(
            [item["rank"] for item in data["suggestions"]], [1, 2, 3, 4, 5]
        )

    def test_busy_slot_yields_alternatives(self):
        self.seed(title="Busy")
        response = self.post(
            {
                "requested_start_utc": "2026-10-19T09:00:00Z",
                "duration_minutes": 60,
                "now_utc": "2026-10-19T08:00:00Z",
            }
        )
        data = response.get_json()
        self.assertFalse(data["requested_is_free"])
        self.assertEqual(
            [event["title"] for event in data["requested_conflicts"]], ["Busy"]
        )
        self.assertEqual(data["suggestions"][0]["start_utc"], "2026-10-19T10:00:00Z")

    def test_utc_offset_shifts_working_hours(self):
        response = self.post(
            {
                "requested_start_utc": "2026-10-19T03:30:00Z",
                "duration_minutes": 30,
                "now_utc": "2026-10-19T00:00:00Z",
                "utc_offset_minutes": 330,
                "search_days": 1,
            }
        )
        data = response.get_json()
        self.assertEqual(data["suggestions"][0]["start_utc"], "2026-10-19T04:00:00Z")
        self.assertIsNone(data["message"])

    def test_rejects_invalid_inputs(self):
        response = self.post({"duration_minutes": 30})
        self.assertEqual(response.status_code, 400)
        self.assertIn("requested_start_utc", response.get_json()["error"])
        response = self.post(
            {"requested_start_utc": "2026-10-19T09:00:00Z", "duration_minutes": 0}
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("duration_minutes", response.get_json()["error"])
        response = self.post(
            {
                "requested_start_utc": "2026-10-19T09:00:00Z",
                "duration_minutes": 30,
                "working_days": [],
            }
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("working_days", response.get_json()["error"])
        response = self.client.post(
            "/api/calendar/suggestions", data="not json", content_type="text/plain"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("JSON object", response.get_json()["error"])


class ExistingRoutesRegressionTests(CalendarApiTestCase):
    def test_home_and_assistant_pages_served(self):
        landing = self.client.get("/")
        self.assertEqual(landing.status_code, 200)
        self.assertIn(b"Your Email, Handled", landing.data)

        welcome = self.client.get("/welcome")
        self.assertEqual(welcome.status_code, 200)
        self.assertIn(b"Your Email, Handled", welcome.data)

        assistant = self.client.get("/assistant")
        self.assertEqual(assistant.status_code, 200)
        self.assertIn(b"emailInput", assistant.data)

    def test_analyze_demo_mode_still_works(self):
        response = self.client.post(
            "/analyze", json={"email": "Hello team", "provider": "demo"}
        )
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(set(data.keys()), DEMO_KEYS)
        self.assertIs(data["demo"], True)
        self.assertEqual(data["provider"], "demo")


if __name__ == "__main__":
    unittest.main()
