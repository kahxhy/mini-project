import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import availability_service
import calendar_service
import db as db_module


class AvailabilityServiceTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "app.db")
        db_module.init_db(self.db_path)

    def add(self, **overrides):
        values = {
            "title": "Existing event",
            "start_utc": "2026-10-19T09:00:00Z",
            "end_utc": "2026-10-19T10:00:00Z",
        }
        values.update(overrides)
        return calendar_service.add_event(db_path=self.db_path, **values)

    def suggest(self, **overrides):
        values = {
            "requested_start_utc": "2026-10-19T09:00:00Z",
            "duration_minutes": 60,
            "now_utc": "2026-10-19T08:00:00Z",
            "db_path": self.db_path,
        }
        values.update(overrides)
        return availability_service.suggest_alternatives(**values)

    def starts(self, result):
        return [item["start_utc"] for item in result["suggestions"]]


class SuggestAlternativesTests(AvailabilityServiceTestCase):
    def test_returns_expected_structure(self):
        result = self.suggest(
            requested_start_utc="2026-10-19T09:30:00Z", duration_minutes=30
        )
        self.assertEqual(
            result["requested"],
            {
                "start_utc": "2026-10-19T09:30:00Z",
                "end_utc": "2026-10-19T10:00:00Z",
                "duration_minutes": 30,
            },
        )
        self.assertTrue(result["requested_is_free"])
        self.assertEqual(result["requested_conflicts"], [])
        self.assertIsNone(result["message"])
        self.assertEqual(result["disclaimer"], availability_service.DISCLAIMER)
        self.assertEqual(result["searched_from_utc"], "2026-10-19T00:00:00Z")
        self.assertEqual(result["searched_until_utc"], "2026-10-26T00:00:00Z")
        suggestions = result["suggestions"]
        self.assertEqual(len(suggestions), availability_service.DEFAULT_MAX_SUGGESTIONS)
        self.assertEqual([item["rank"] for item in suggestions], [1, 2, 3, 4, 5])
        for item in suggestions:
            self.assertEqual(set(item), {"start_utc", "end_utc", "rank"})
            for key in ("start_utc", "end_utc"):
                value = item[key]
                parsed = datetime.strptime(value, calendar_service.TIMESTAMP_FORMAT)
                self.assertEqual(parsed.strftime(calendar_service.TIMESTAMP_FORMAT), value)
        first_start = datetime.strptime(
            suggestions[0]["start_utc"], calendar_service.TIMESTAMP_FORMAT
        )
        first_end = datetime.strptime(
            suggestions[0]["end_utc"], calendar_service.TIMESTAMP_FORMAT
        )
        self.assertEqual(first_end - first_start, timedelta(minutes=30))

    def test_requested_free_slot_is_never_suggested(self):
        result = self.suggest(requested_start_utc="2026-10-19T09:00:00Z")
        self.assertTrue(result["requested_is_free"])
        self.assertEqual(result["requested_conflicts"], [])
        self.assertNotIn("2026-10-19T09:00:00Z", self.starts(result))
        self.assertEqual(self.starts(result)[0], "2026-10-19T09:30:00Z")


class ConflictHandlingTests(AvailabilityServiceTestCase):
    def test_reports_conflict_and_suggests_nearest_slot(self):
        self.add(
            title="Busy",
            start_utc="2026-10-19T09:00:00Z",
            end_utc="2026-10-19T10:00:00Z",
        )
        result = self.suggest(requested_start_utc="2026-10-19T09:00:00Z")
        self.assertFalse(result["requested_is_free"])
        self.assertEqual(
            [event["title"] for event in result["requested_conflicts"]], ["Busy"]
        )
        self.assertEqual(self.starts(result)[0], "2026-10-19T10:00:00Z")
        self.assertNotIn("2026-10-19T09:30:00Z", self.starts(result))

    def test_suggestions_never_overlap_blocking_events(self):
        self.add(
            title="Busy",
            start_utc="2026-10-19T09:30:00Z",
            end_utc="2026-10-19T10:30:00Z",
        )
        result = self.suggest(
            requested_start_utc="2026-10-19T10:00:00Z", duration_minutes=30
        )
        self.assertEqual(self.starts(result)[0], "2026-10-19T10:30:00Z")
        for item in result["suggestions"]:
            conflicts = calendar_service.find_conflicts(
                item["start_utc"], item["end_utc"], db_path=self.db_path
            )
            self.assertEqual(conflicts, [])

    def test_cancelled_events_do_not_block(self):
        self.add(title="Cancelled", status="cancelled")
        result = self.suggest(requested_start_utc="2026-10-19T09:00:00Z")
        self.assertTrue(result["requested_is_free"])
        self.assertEqual(result["requested_conflicts"], [])
        self.assertEqual(self.starts(result)[0], "2026-10-19T09:30:00Z")

    def test_tentative_events_do_block(self):
        self.add(title="Tentative", status="tentative")
        result = self.suggest(requested_start_utc="2026-10-19T09:00:00Z")
        self.assertFalse(result["requested_is_free"])
        self.assertEqual(len(result["requested_conflicts"]), 1)
        self.assertEqual(self.starts(result)[0], "2026-10-19T10:00:00Z")

    def test_exclude_event_id_ignores_that_event(self):
        event_id = self.add(title="Moved meeting")
        without = self.suggest(requested_start_utc="2026-10-19T09:00:00Z")
        with_exclusion = self.suggest(
            requested_start_utc="2026-10-19T09:00:00Z", exclude_event_id=event_id
        )
        self.assertFalse(without["requested_is_free"])
        self.assertEqual(self.starts(without)[0], "2026-10-19T10:00:00Z")
        self.assertTrue(with_exclusion["requested_is_free"])
        self.assertEqual(self.starts(with_exclusion)[0], "2026-10-19T09:30:00Z")


class RankingTests(AvailabilityServiceTestCase):
    def test_nearest_first_with_later_slot_winning_ties(self):
        result = self.suggest(
            requested_start_utc="2026-10-19T12:00:00Z",
            search_days=1,
        )
        self.assertEqual(
            self.starts(result),
            [
                "2026-10-19T12:30:00Z",
                "2026-10-19T11:30:00Z",
                "2026-10-19T13:00:00Z",
                "2026-10-19T11:00:00Z",
                "2026-10-19T13:30:00Z",
            ],
        )

    def test_past_slots_are_skipped(self):
        result = self.suggest(
            requested_start_utc="2026-10-19T12:30:00Z",
            duration_minutes=30,
            now_utc="2026-10-19T12:00:00Z",
            search_days=1,
        )
        starts = self.starts(result)
        self.assertEqual(starts[0], "2026-10-19T13:00:00Z")
        self.assertEqual(starts[1], "2026-10-19T12:00:00Z")
        self.assertTrue(all(start >= "2026-10-19T12:00:00Z" for start in starts))

    def test_fully_past_request_suggests_from_now_onward(self):
        result = self.suggest(
            requested_start_utc="2026-10-19T06:00:00Z",
            duration_minutes=30,
            now_utc="2026-10-19T12:00:00Z",
            search_days=1,
        )
        starts = self.starts(result)
        self.assertEqual(starts[0], "2026-10-19T12:00:00Z")
        self.assertTrue(all(start >= "2026-10-19T12:00:00Z" for start in starts))


class SearchWindowTests(AvailabilityServiceTestCase):
    def test_saturday_request_skips_weekend_to_monday(self):
        result = self.suggest(
            requested_start_utc="2026-10-24T10:00:00Z",
            now_utc="2026-10-24T00:00:00Z",
        )
        starts = self.starts(result)
        self.assertTrue(starts)
        self.assertEqual(starts[0], "2026-10-26T09:00:00Z")
        self.assertTrue(all(start >= "2026-10-26T09:00:00Z" for start in starts))
        self.assertIsNone(result["message"])

    def test_custom_working_days_can_include_saturday(self):
        result = self.suggest(
            requested_start_utc="2026-10-23T10:00:00Z",
            now_utc="2026-10-23T08:00:00Z",
            working_days=(6,),
            search_days=2,
        )
        starts = self.starts(result)
        self.assertEqual(starts[0], "2026-10-24T09:00:00Z")
        self.assertTrue(all(start.startswith("2026-10-24") for start in starts))

    def test_working_hours_boundaries(self):
        result = self.suggest(
            requested_start_utc="2026-10-19T09:00:00Z",
            duration_minutes=30,
            now_utc="2026-10-19T00:00:00Z",
            max_suggestions=100,
            search_days=1,
        )
        suggestions = result["suggestions"]
        self.assertEqual(len(suggestions), 15)
        self.assertEqual(suggestions[0]["start_utc"], "2026-10-19T09:30:00Z")
        self.assertEqual(suggestions[-1]["start_utc"], "2026-10-19T16:30:00Z")
        self.assertEqual(suggestions[-1]["end_utc"], "2026-10-19T17:00:00Z")

    def test_slot_interval_15_minutes(self):
        result = self.suggest(
            requested_start_utc="2026-10-19T09:00:00Z",
            now_utc="2026-10-19T00:00:00Z",
            slot_interval_minutes=15,
            search_days=1,
        )
        starts = self.starts(result)
        self.assertEqual(starts[0], "2026-10-19T09:15:00Z")
        for start in starts:
            minute = int(start[14:16])
            self.assertEqual(minute % 15, 0)

    def test_slot_interval_60_minutes(self):
        result = self.suggest(
            requested_start_utc="2026-10-19T09:00:00Z",
            now_utc="2026-10-19T00:00:00Z",
            slot_interval_minutes=60,
            max_suggestions=100,
            search_days=1,
        )
        starts = self.starts(result)
        self.assertEqual(len(starts), 7)
        self.assertEqual(starts[0], "2026-10-19T10:00:00Z")
        self.assertEqual(starts[-1], "2026-10-19T16:00:00Z")
        for start in starts:
            self.assertTrue(start.endswith(":00:00Z"))


class LimitsAndDurationTests(AvailabilityServiceTestCase):
    def test_max_suggestions_limit_is_honored(self):
        result = self.suggest(
            requested_start_utc="2026-10-19T12:00:00Z",
            duration_minutes=30,
            now_utc="2026-10-19T00:00:00Z",
            max_suggestions=3,
            search_days=1,
        )
        suggestions = result["suggestions"]
        self.assertEqual(len(suggestions), 3)
        self.assertEqual([item["rank"] for item in suggestions], [1, 2, 3])

    def test_default_max_suggestions_is_five(self):
        result = self.suggest(
            requested_start_utc="2026-10-19T09:00:00Z",
            now_utc="2026-10-19T00:00:00Z",
            search_days=1,
        )
        self.assertEqual(len(result["suggestions"]), 5)

    def test_duration_can_fill_the_whole_working_day(self):
        result = self.suggest(
            requested_start_utc="2026-10-19T10:00:00Z",
            duration_minutes=480,
            now_utc="2026-10-19T00:00:00Z",
            search_days=1,
        )
        self.assertEqual(self.starts(result), ["2026-10-19T09:00:00Z"])
        self.assertEqual(result["suggestions"][0]["end_utc"], "2026-10-19T17:00:00Z")
        self.assertIsNone(result["message"])

    def test_duration_longer_than_working_day_returns_message(self):
        result = self.suggest(
            requested_start_utc="2026-10-19T10:00:00Z",
            duration_minutes=481,
            now_utc="2026-10-19T00:00:00Z",
            search_days=1,
        )
        self.assertEqual(result["suggestions"], [])
        self.assertIn("longer than the daily working window", result["message"])
        self.assertIn("481 minutes", result["message"])

    def test_fully_booked_day_returns_empty_with_message(self):
        self.add(
            title="All-day meeting",
            start_utc="2026-10-19T09:00:00Z",
            end_utc="2026-10-19T17:00:00Z",
        )
        result = self.suggest(
            requested_start_utc="2026-10-19T09:30:00Z",
            duration_minutes=30,
            search_days=1,
        )
        self.assertEqual(result["suggestions"], [])
        self.assertFalse(result["requested_is_free"])
        self.assertIn("No free 30-minute slots were found", result["message"])


class TimezoneTests(AvailabilityServiceTestCase):
    def test_utc_offset_shifts_working_hours(self):
        result = self.suggest(
            requested_start_utc="2026-10-19T03:30:00Z",
            duration_minutes=30,
            now_utc="2026-10-19T00:00:00Z",
            utc_offset_minutes=330,
            search_days=1,
        )
        self.assertTrue(result["requested_is_free"])
        self.assertEqual(result["searched_from_utc"], "2026-10-18T18:30:00Z")
        self.assertEqual(result["searched_until_utc"], "2026-10-19T18:30:00Z")
        starts = self.starts(result)
        self.assertEqual(starts[0], "2026-10-19T04:00:00Z")
        self.assertEqual(result["suggestions"][0]["end_utc"], "2026-10-19T04:30:00Z")
        self.assertTrue(
            all(
                "2026-10-19T03:30:00Z" < start < "2026-10-19T11:00:00Z"
                for start in starts
            )
        )
        self.assertNotIn("2026-10-19T03:30:00Z", starts)


class ValidationTests(AvailabilityServiceTestCase):
    def test_rejects_invalid_requested_and_now_timestamps(self):
        for bad in (
            "2026-10-19 09:00:00",
            "2026-10-19T09:00:00",
            "2026-10-19T09:00:00+05:30",
            "2026-1-9T9:00:00Z",
            "not-a-date",
            None,
            42,
        ):
            with self.assertRaises(ValueError):
                self.suggest(requested_start_utc=bad)
        for bad_now in ("bad", 123, "2026-10-19T09:00:00"):
            with self.assertRaises(ValueError):
                self.suggest(now_utc=bad_now)

    def test_rejects_invalid_duration(self):
        for bad in (0, -5, 1441, 60.5, "60", None, True):
            with self.assertRaises(ValueError):
                self.suggest(duration_minutes=bad)

    def test_rejects_invalid_working_days(self):
        for bad in ([], [0], [8], ["1"], [True], 5, None, "123"):
            with self.assertRaises(ValueError):
                self.suggest(working_days=bad)

    def test_rejects_invalid_work_hours_and_interval(self):
        for bad_start in (-1, 1440, True):
            with self.assertRaises(ValueError):
                self.suggest(work_start_minutes=bad_start)
        for bad_end in (0, 1441, False):
            with self.assertRaises(ValueError):
                self.suggest(work_end_minutes=bad_end)
        with self.assertRaises(ValueError):
            self.suggest(work_start_minutes=600, work_end_minutes=600)
        with self.assertRaises(ValueError):
            self.suggest(work_start_minutes=700, work_end_minutes=600)
        for bad_interval in (0, 1441, "30"):
            with self.assertRaises(ValueError):
                self.suggest(slot_interval_minutes=bad_interval)

    def test_rejects_invalid_limits_and_offset(self):
        for bad_limit in (0, 101, True):
            with self.assertRaises(ValueError):
                self.suggest(max_suggestions=bad_limit)
        for bad_days in (0, 91):
            with self.assertRaises(ValueError):
                self.suggest(search_days=bad_days)
        for bad_offset in (-721, 841, 1.5):
            with self.assertRaises(ValueError):
                self.suggest(utc_offset_minutes=bad_offset)

    def test_rejects_invalid_exclude_event_id(self):
        for bad in (0, -1, "5", True):
            with self.assertRaises(ValueError):
                self.suggest(exclude_event_id=bad)


if __name__ == "__main__":
    unittest.main()
