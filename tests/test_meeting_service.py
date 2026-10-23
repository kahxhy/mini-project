"""Unit tests for meeting_service: validation, UTC conversion, conflict
checking, alternative suggestions, and reply composition (stdlib only)."""

import logging
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import availability_service
import calendar_service
import db as db_module
import meeting_service

logging.disable(logging.CRITICAL)


class MeetingServiceTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "app.db")
        db_module.init_db(self.db_path)

    def db_provider(self):
        return lambda: self.db_path

    def seed(self, **overrides):
        values = {
            "title": "Existing event",
            "start_utc": "2030-10-21T09:00:00Z",
            "end_utc": "2030-10-21T10:00:00Z",
        }
        values.update(overrides)
        return calendar_service.add_event(db_path=self.db_path, **values)

    def hint(self, **overrides):
        values = {
            "date": "2030-10-21",
            "time": "14:30",
            "duration_minutes": 30,
        }
        values.update(overrides)
        return values


class ConversionTests(MeetingServiceTestCase):
    def test_verified_request_converts_to_canonical_utc(self):
        section, reply = meeting_service.evaluate(
            self.hint(), utc_offset_minutes=330, db_path_provider=self.db_provider()
        )
        self.assertEqual(section["status"], "verified")
        self.assertEqual(section["utc_offset_minutes"], 330)
        self.assertEqual(section["requested"]["start_utc"], "2030-10-21T09:00:00Z")
        self.assertEqual(section["requested"]["end_utc"], "2030-10-21T09:30:00Z")
        self.assertEqual(section["requested"]["duration_minutes"], 30)
        self.assertIn("Oct 21, 2030, 14:30 - 15:00", section["requested"]["display"])

    def test_offsets_shift_the_conversion(self):
        expected = {
            0: "2030-10-21T14:30:00Z",
            -300: "2030-10-21T19:30:00Z",
            -480: "2030-10-21T22:30:00Z",
            330: "2030-10-21T09:00:00Z",
        }
        for offset, start_utc in expected.items():
            with self.subTest(offset=offset):
                section, _ = meeting_service.evaluate(
                    self.hint(),
                    utc_offset_minutes=offset,
                    db_path_provider=self.db_provider(),
                )
                self.assertEqual(section["requested"]["start_utc"], start_utc)

    def test_near_midnight_conversion_is_correct(self):
        section, _ = meeting_service.evaluate(
            self.hint(date="2030-10-21", time="23:30", duration_minutes=45),
            utc_offset_minutes=330,
            db_path_provider=self.db_provider(),
        )
        self.assertEqual(section["requested"]["start_utc"], "2030-10-21T18:00:00Z")
        self.assertEqual(section["requested"]["end_utc"], "2030-10-21T18:45:00Z")

    def test_invalid_offsets_default_to_ist(self):
        for bad_offset in (None, "abc", True, 9999, -800, 12.5):
            with self.subTest(offset=bad_offset):
                section, _ = meeting_service.evaluate(
                    self.hint(),
                    utc_offset_minutes=bad_offset,
                    db_path_provider=self.db_provider(),
                )
                self.assertEqual(section["utc_offset_minutes"], 330)
                self.assertEqual(
                    section["requested"]["start_utc"], "2030-10-21T09:00:00Z"
                )


class ConflictTests(MeetingServiceTestCase):
    def test_conflicting_request_is_flagged_and_reply_is_safe(self):
        self.seed(title="Team sync")
        section, reply = meeting_service.evaluate(
            self.hint(), utc_offset_minutes=330, db_path_provider=self.db_provider()
        )
        self.assertEqual(section["status"], "verified")
        self.assertTrue(section["has_conflicts"])
        self.assertEqual([row["title"] for row in section["conflicts"]], ["Team sync"])
        self.assertIn("already booked", reply)
        self.assertNotIn("Team sync", reply)
        self.assertNotIn("SmartMail", reply)
        self.assertNotIn(availability_service.DISCLAIMER, reply)

    def test_free_request_reply_is_natural_and_makes_no_claims(self):
        self.seed(
            title="Other day",
            start_utc="2030-10-22T09:00:00Z",
            end_utc="2030-10-22T10:00:00Z",
        )
        section, reply = meeting_service.evaluate(
            self.hint(), utc_offset_minutes=330, db_path_provider=self.db_provider()
        )
        self.assertFalse(section["has_conflicts"])
        self.assertEqual(section["conflicts"], [])
        self.assertEqual(section["suggestions"], [])
        self.assertIn("should work for me", reply)
        self.assertNotIn("SmartMail", reply)
        self.assertNotIn(availability_service.DISCLAIMER, reply)

    def test_cancelled_events_do_not_block(self):
        self.seed(title="Cancelled event", status="cancelled")
        section, reply = meeting_service.evaluate(
            self.hint(), utc_offset_minutes=330, db_path_provider=self.db_provider()
        )
        self.assertEqual(section["status"], "verified")
        self.assertFalse(section["has_conflicts"])
        self.assertIn("should work for me", reply)

    def test_tentative_events_do_block(self):
        self.seed(title="Tentative event", status="tentative")
        section, _ = meeting_service.evaluate(
            self.hint(), utc_offset_minutes=330, db_path_provider=self.db_provider()
        )
        self.assertTrue(section["has_conflicts"])

    def test_touching_intervals_do_not_conflict(self):
        self.seed(
            title="Back to back",
            start_utc="2030-10-21T09:30:00Z",
            end_utc="2030-10-21T10:00:00Z",
        )
        section, _ = meeting_service.evaluate(
            self.hint(), utc_offset_minutes=330, db_path_provider=self.db_provider()
        )
        self.assertFalse(section["has_conflicts"])

    def test_db_failure_yields_check_failed_without_claims(self):
        with mock.patch.object(
            calendar_service,
            "find_conflicts",
            side_effect=sqlite3.OperationalError("boom"),
        ):
            section, reply = meeting_service.evaluate(
                self.hint(), utc_offset_minutes=330, db_path_provider=self.db_provider()
            )
        self.assertEqual(section["status"], "check_failed")
        self.assertIn("could not be checked", section["reason"])
        self.assertIn("get back to you", reply)
        self.assertNotIn("no conflicting events", reply)
        self.assertNotIn("is not available", reply)
        self.assertNotIn("available", reply.lower().replace("availability", ""))


class ReplyStyleTests(MeetingServiceTestCase):
    FORBIDDEN_IN_REPLIES = (
        "smartmail",
        "database",
        "calendar",
        "availability",
        "stored in this application",
    )

    def assert_reply_is_leak_free(self, reply):
        self.assertIsNotNone(reply)
        lowered = reply.lower()
        for forbidden in self.FORBIDDEN_IN_REPLIES:
            self.assertNotIn(forbidden, lowered, forbidden)
        self.assertNotIn(availability_service.DISCLAIMER, reply)

    def test_conflict_reply_hides_internal_details(self):
        self.seed(title="Team sync")
        section, reply = meeting_service.evaluate(
            self.hint(), utc_offset_minutes=330, db_path_provider=self.db_provider()
        )
        self.assert_reply_is_leak_free(reply)
        self.assertIn("already booked", reply)
        for suggestion in section["suggestions"]:
            self.assertIn(suggestion["display"], reply)

    def test_free_reply_hides_internal_details(self):
        section, reply = meeting_service.evaluate(
            self.hint(), utc_offset_minutes=330, db_path_provider=self.db_provider()
        )
        self.assert_reply_is_leak_free(reply)
        self.assertIn("should work for me", reply)

    def test_unverified_reply_hides_internal_details(self):
        section, reply = meeting_service.evaluate(
            {"date": None, "time": None, "duration_minutes": None},
            utc_offset_minutes=330,
            db_path_provider=self.db_provider(),
        )
        self.assert_reply_is_leak_free(reply)
        self.assertIn("confirm the exact date, start time, and duration", reply)

    def test_check_failed_reply_hides_internal_details(self):
        with mock.patch.object(
            calendar_service,
            "find_conflicts",
            side_effect=sqlite3.OperationalError("boom"),
        ):
            section, reply = meeting_service.evaluate(
                self.hint(), utc_offset_minutes=330, db_path_provider=self.db_provider()
            )
        self.assert_reply_is_leak_free(reply)
        self.assertIn("get back to you", reply)


class SuggestionTests(MeetingServiceTestCase):
    def test_suggestions_are_limited_ranked_and_free(self):
        self.seed(title="Busy", start_utc="2030-10-21T09:00:00Z", end_utc="2030-10-21T10:00:00Z")
        section, reply = meeting_service.evaluate(
            self.hint(), utc_offset_minutes=330, db_path_provider=self.db_provider()
        )
        suggestions = section["suggestions"]
        self.assertEqual(len(suggestions), meeting_service.MAX_SUGGESTIONS)
        self.assertEqual([item["rank"] for item in suggestions], [1, 2, 3])
        for item in suggestions:
            conflicts = calendar_service.find_conflicts(
                item["start_utc"], item["end_utc"], db_path=self.db_path
            )
            self.assertEqual(conflicts, [])
            self.assertIn(item["display"], reply)


class UnverifiedTests(MeetingServiceTestCase):
    def test_missing_details_are_unverified_without_db_access(self):
        calls = []

        def provider():
            calls.append(True)
            return self.db_path

        section, reply = meeting_service.evaluate(
            {"date": None, "time": "14:00", "duration_minutes": None},
            utc_offset_minutes=330,
            db_path_provider=provider,
        )
        self.assertEqual(section["status"], "unverified")
        self.assertEqual(calls, [])
        self.assertIn("date", section["reason"])
        self.assertIn("duration", section["reason"])
        self.assertEqual(section["partial"]["time"], "14:00")
        self.assertIsNone(section["partial"]["date"])
        self.assertIn("confirm the exact date, start time, and duration", reply)
        self.assertNotIn("conflict", reply.lower())

    def test_relative_or_invalid_details_are_unverified(self):
        cases = [
            {"date": "next Tuesday", "time": "14:00", "duration_minutes": 30},
            {"date": "2026-02-30", "time": "14:00", "duration_minutes": 30},
            {"date": "2030-10-21", "time": "25:00", "duration_minutes": 30},
            {"date": "2030-10-21", "time": "14:5", "duration_minutes": 30},
            {"date": "2030-10-21", "time": "14:00", "duration_minutes": 0},
            {"date": "2030-10-21", "time": "14:00", "duration_minutes": 1441},
            {"date": "2030-10-21", "time": "14:00", "duration_minutes": 1.5},
            {"date": "2030-10-21", "time": "14:00", "duration_minutes": True},
            {"date": "19-10-2026", "time": "14:00", "duration_minutes": 30},
        ]
        calls = []

        def provider():
            calls.append(True)
            return self.db_path

        for hint in cases:
            with self.subTest(hint=hint):
                section, reply = meeting_service.evaluate(
                    hint, utc_offset_minutes=330, db_path_provider=provider
                )
                self.assertEqual(section["status"], "unverified")
                self.assertIn("confirm the exact date, start time, and duration", reply)
        self.assertEqual(calls, [])

    def test_digit_string_duration_is_accepted(self):
        section, _ = meeting_service.evaluate(
            self.hint(duration_minutes="45"),
            utc_offset_minutes=330,
            db_path_provider=self.db_provider(),
        )
        self.assertEqual(section["status"], "verified")
        self.assertEqual(section["requested"]["duration_minutes"], 45)

    def test_missing_or_false_hint_means_not_detected(self):
        for hint in (None, False):
            with self.subTest(hint=hint):
                section, reply = meeting_service.evaluate(
                    hint, utc_offset_minutes=330, db_path_provider=self.db_provider()
                )
                self.assertEqual(section, {"status": "not_detected"})
                self.assertIsNone(reply)

    def test_non_dict_hint_is_unverified(self):
        section, reply = meeting_service.evaluate(
            "sometime next week",
            utc_offset_minutes=330,
            db_path_provider=self.db_provider(),
        )
        self.assertEqual(section["status"], "unverified")
        self.assertIn("confirm the exact date, start time, and duration", reply)


if __name__ == "__main__":
    unittest.main()
