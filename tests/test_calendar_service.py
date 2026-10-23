import os
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import calendar_service
import db as db_module


class CalendarServiceTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "app.db")
        db_module.init_db(self.db_path)

    def add(self, **overrides):
        values = {
            "title": "Team meeting",
            "start_utc": "2026-10-19T09:00:00Z",
            "end_utc": "2026-10-19T10:00:00Z",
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


class AddEventTests(CalendarServiceTestCase):
    def test_add_event_returns_id_and_round_trips(self):
        event_id = self.add(
            title="Project meeting",
            description="Prepare slides",
            event_type="meeting",
            timezone="Asia/Kolkata",
            location="Room 4",
        )
        self.assertIsInstance(event_id, int)
        row = self.fetch(event_id)
        self.assertEqual(row["title"], "Project meeting")
        self.assertEqual(row["description"], "Prepare slides")
        self.assertEqual(row["event_type"], "meeting")
        self.assertEqual(row["start_utc"], "2026-10-19T09:00:00Z")
        self.assertEqual(row["end_utc"], "2026-10-19T10:00:00Z")
        self.assertEqual(row["timezone"], "Asia/Kolkata")
        self.assertEqual(row["location"], "Room 4")
        self.assertTrue(row["created_at"])
        self.assertTrue(row["updated_at"])

    def test_defaults_are_applied(self):
        row = self.fetch(self.add())
        self.assertEqual(row["status"], "confirmed")
        self.assertEqual(row["all_day"], 0)
        self.assertEqual(row["description"], "")
        self.assertEqual(row["event_type"], "other")
        self.assertEqual(row["timezone"], "UTC")
        self.assertEqual(row["location"], "")
        self.assertIsNone(row["source_email_id"])

    def test_title_is_trimmed(self):
        row = self.fetch(self.add(title="  Math class  "))
        self.assertEqual(row["title"], "Math class")

    def test_rejects_empty_title(self):
        for bad_title in ("", "   ", None, 42):
            with self.assertRaises(ValueError):
                self.add(title=bad_title)

    def test_accepts_all_whitelisted_event_types(self):
        for event_type in sorted(calendar_service.VALID_EVENT_TYPES):
            event_id = self.add(title=event_type, event_type=event_type)
            self.assertEqual(self.fetch(event_id)["event_type"], event_type)

    def test_rejects_unknown_event_type(self):
        with self.assertRaises(ValueError):
            self.add(event_type="holiday")
        with self.assertRaises(ValueError):
            self.add(event_type=123)

    def test_rejects_invalid_status(self):
        with self.assertRaises(ValueError):
            self.add(status="pending")

    def test_cancelled_event_can_be_added(self):
        row = self.fetch(self.add(status="cancelled"))
        self.assertEqual(row["status"], "cancelled")

    def test_rejects_malformed_timestamps(self):
        for bad in (
            "2026-10-19 09:00:00",
            "2026-10-19T09:00:00",
            "2026-10-19T09:00:00+05:30",
            "19-10-2026T09:00:00Z",
            "not-a-date",
            "2026-1-9T9:00:00Z",
            None,
        ):
            with self.assertRaises(ValueError):
                self.add(start_utc=bad)

    def test_rejects_impossible_dates(self):
        for bad in ("2026-13-01T00:00:00Z", "2026-02-30T10:00:00Z", "2026-10-19T25:00:00Z"):
            with self.assertRaises(ValueError):
                self.add(start_utc=bad)

    def test_rejects_end_before_start(self):
        with self.assertRaises(ValueError):
            self.add(start_utc="2026-10-19T10:00:00Z", end_utc="2026-10-19T09:00:00Z")

    def test_zero_length_event_is_allowed(self):
        event_id = self.add(
            start_utc="2026-10-19T09:00:00Z", end_utc="2026-10-19T09:00:00Z"
        )
        self.assertIsNotNone(self.fetch(event_id))

    def test_all_day_flag_is_stored_as_one(self):
        row = self.fetch(
            self.add(
                title="Exam day",
                event_type="exam",
                all_day=True,
                start_utc="2026-10-20T00:00:00Z",
                end_utc="2026-10-20T23:59:59Z",
            )
        )
        self.assertEqual(row["all_day"], 1)

    def test_rejects_invalid_all_day(self):
        for bad in (2, -1, "yes", 0.5):
            with self.assertRaises(ValueError):
                self.add(all_day=bad)


class ListEventsTests(CalendarServiceTestCase):
    def test_lists_overlapping_events_in_order(self):
        self.add(title="Touching start", start_utc="2026-10-19T08:00:00Z", end_utc="2026-10-19T09:00:00Z")
        self.add(title="Inside", start_utc="2026-10-19T09:30:00Z", end_utc="2026-10-19T10:30:00Z")
        self.add(title="Overlapping end", start_utc="2026-10-19T10:00:00Z", end_utc="2026-10-19T13:00:00Z")
        self.add(title="Touching end", start_utc="2026-10-19T12:00:00Z", end_utc="2026-10-19T13:00:00Z")
        self.add(title="Containing", start_utc="2026-10-19T07:00:00Z", end_utc="2026-10-19T14:00:00Z")

        events = calendar_service.list_events(
            "2026-10-19T09:00:00Z", "2026-10-19T12:00:00Z", db_path=self.db_path
        )
        self.assertEqual(
            [event["title"] for event in events],
            ["Containing", "Inside", "Overlapping end"],
        )

    def test_includes_cancelled_events(self):
        self.add(title="Cancelled class", status="cancelled")
        events = calendar_service.list_events(
            "2026-10-19T00:00:00Z", "2026-10-19T23:59:59Z", db_path=self.db_path
        )
        self.assertEqual([event["title"] for event in events], ["Cancelled class"])

    def test_returns_empty_list_when_no_events(self):
        events = calendar_service.list_events(
            "2026-10-19T00:00:00Z", "2026-10-19T23:59:59Z", db_path=self.db_path
        )
        self.assertEqual(events, [])

    def test_rejects_invalid_range(self):
        with self.assertRaises(ValueError):
            calendar_service.list_events(
                "2026-10-19T12:00:00Z", "2026-10-19T09:00:00Z", db_path=self.db_path
            )
        with self.assertRaises(ValueError):
            calendar_service.list_events(
                "bad-timestamp", "2026-10-19T09:00:00Z", db_path=self.db_path
            )


class UpdateEventTests(CalendarServiceTestCase):
    def test_updates_fields_and_refreshes_updated_at(self):
        event_id = self.add()
        before = self.fetch(event_id)

        updated = calendar_service.update_event(
            event_id,
            db_path=self.db_path,
            title="Renamed meeting",
            end_utc="2026-10-19T11:00:00Z",
            location="Room 9",
        )

        self.assertTrue(updated)
        after = self.fetch(event_id)
        self.assertEqual(after["title"], "Renamed meeting")
        self.assertEqual(after["end_utc"], "2026-10-19T11:00:00Z")
        self.assertEqual(after["location"], "Room 9")
        self.assertGreaterEqual(after["updated_at"], before["updated_at"])

    def test_returns_false_for_missing_id(self):
        self.assertFalse(
            calendar_service.update_event(999, db_path=self.db_path, title="Nobody")
        )

    def test_rejects_unknown_field(self):
        event_id = self.add()
        with self.assertRaises(ValueError):
            calendar_service.update_event(event_id, db_path=self.db_path, priority="high")

    def test_rejects_empty_update(self):
        event_id = self.add()
        with self.assertRaises(ValueError):
            calendar_service.update_event(event_id, db_path=self.db_path)

    def test_rejects_invalid_event_id(self):
        with self.assertRaises(ValueError):
            calendar_service.update_event("5", db_path=self.db_path, title="Bad id")

    def test_failed_update_leaves_event_unchanged(self):
        event_id = self.add()
        with self.assertRaises(ValueError):
            calendar_service.update_event(
                event_id, db_path=self.db_path, start_utc="2026-10-19T11:00:00Z"
            )
        row = self.fetch(event_id)
        self.assertEqual(row["start_utc"], "2026-10-19T09:00:00Z")
        self.assertEqual(row["end_utc"], "2026-10-19T10:00:00Z")

    def test_can_cancel_an_event(self):
        event_id = self.add()
        self.assertTrue(
            calendar_service.update_event(event_id, db_path=self.db_path, status="cancelled")
        )
        self.assertEqual(self.fetch(event_id)["status"], "cancelled")


class DeleteEventTests(CalendarServiceTestCase):
    def test_delete_removes_event(self):
        event_id = self.add()
        self.assertTrue(calendar_service.delete_event(event_id, db_path=self.db_path))
        self.assertIsNone(self.fetch(event_id))
        self.assertEqual(
            calendar_service.list_events(
                "2026-10-19T00:00:00Z", "2026-10-19T23:59:59Z", db_path=self.db_path
            ),
            [],
        )

    def test_delete_returns_false_for_missing_id(self):
        self.assertFalse(calendar_service.delete_event(999, db_path=self.db_path))

    def test_delete_rejects_invalid_event_id(self):
        with self.assertRaises(ValueError):
            calendar_service.delete_event("5", db_path=self.db_path)


class FindConflictsTests(CalendarServiceTestCase):
    def test_detects_overlapping_event(self):
        self.add(title="Existing", start_utc="2026-10-19T09:30:00Z", end_utc="2026-10-19T10:30:00Z")
        conflicts = calendar_service.find_conflicts(
            "2026-10-19T09:00:00Z", "2026-10-19T10:00:00Z", db_path=self.db_path
        )
        self.assertEqual([event["title"] for event in conflicts], ["Existing"])

    def test_detects_containing_and_contained_intervals(self):
        self.add(title="Long event", start_utc="2026-10-19T09:00:00Z", end_utc="2026-10-19T12:00:00Z")
        contained = calendar_service.find_conflicts(
            "2026-10-19T10:00:00Z", "2026-10-19T11:00:00Z", db_path=self.db_path
        )
        self.assertEqual(len(contained), 1)
        containing = calendar_service.find_conflicts(
            "2026-10-19T08:00:00Z", "2026-10-19T13:00:00Z", db_path=self.db_path
        )
        self.assertEqual(len(containing), 1)

    def test_detects_identical_interval(self):
        self.add(title="Same slot")
        conflicts = calendar_service.find_conflicts(
            "2026-10-19T09:00:00Z", "2026-10-19T10:00:00Z", db_path=self.db_path
        )
        self.assertEqual(len(conflicts), 1)

    def test_touching_and_back_to_back_intervals_do_not_conflict(self):
        self.add(title="Before", start_utc="2026-10-19T08:00:00Z", end_utc="2026-10-19T09:00:00Z")
        self.add(title="After", start_utc="2026-10-19T10:00:00Z", end_utc="2026-10-19T11:00:00Z")
        self.assertEqual(
            calendar_service.find_conflicts(
                "2026-10-19T09:00:00Z", "2026-10-19T10:00:00Z", db_path=self.db_path
            ),
            [],
        )

    def test_cancelled_events_do_not_block(self):
        self.add(title="Cancelled", status="cancelled")
        self.assertEqual(
            calendar_service.find_conflicts(
                "2026-10-19T09:00:00Z", "2026-10-19T10:00:00Z", db_path=self.db_path
            ),
            [],
        )

    def test_tentative_events_do_block(self):
        self.add(title="Tentative", status="tentative")
        conflicts = calendar_service.find_conflicts(
            "2026-10-19T09:00:00Z", "2026-10-19T10:00:00Z", db_path=self.db_path
        )
        self.assertEqual([event["title"] for event in conflicts], ["Tentative"])

    def test_exclude_event_id_skips_given_event(self):
        event_id = self.add(title="Moved meeting")
        without_exclusion = calendar_service.find_conflicts(
            "2026-10-19T09:00:00Z", "2026-10-19T10:00:00Z", db_path=self.db_path
        )
        with_exclusion = calendar_service.find_conflicts(
            "2026-10-19T09:00:00Z",
            "2026-10-19T10:00:00Z",
            exclude_event_id=event_id,
            db_path=self.db_path,
        )
        self.assertEqual(len(without_exclusion), 1)
        self.assertEqual(with_exclusion, [])

    def test_returns_empty_when_calendar_is_empty(self):
        self.assertEqual(
            calendar_service.find_conflicts(
                "2026-10-19T09:00:00Z", "2026-10-19T10:00:00Z", db_path=self.db_path
            ),
            [],
        )

    def test_rejects_invalid_input(self):
        with self.assertRaises(ValueError):
            calendar_service.find_conflicts(
                "2026-10-19T10:00:00Z", "2026-10-19T09:00:00Z", db_path=self.db_path
            )
        with self.assertRaises(ValueError):
            calendar_service.find_conflicts(
                "bad", "2026-10-19T09:00:00Z", db_path=self.db_path
            )
        with self.assertRaises(ValueError):
            calendar_service.find_conflicts(
                "2026-10-19T09:00:00Z",
                "2026-10-19T10:00:00Z",
                exclude_event_id="5",
                db_path=self.db_path,
            )


if __name__ == "__main__":
    unittest.main()
