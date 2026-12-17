"""Integration tests for the calendar-aware /analyze flow using a temporary
calendar database and fake providers (no network, stdlib only).

Meeting-related emails now run a second, reply-generation pass through the
selected provider; these tests fake both passes and verify the verified
scheduling facts reach the generator, that generated wording is used as-is,
and that unsafe or failed generation falls back to the deterministic reply."""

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
import support

logging.disable(logging.CRITICAL)

BASE_RESULT = {
    "category": "Meeting",
    "summary": "A summary of the email.",
    "suggested_reply": "AI reply text.",
}
BASE_KEYS = {"category", "summary", "suggested_reply", "demo", "provider", "mode"}
RESULT_KEYS = BASE_KEYS | {"meeting"}

EMAIL_BODY = "Could we meet to discuss the project?"

NATURAL_FREE_REPLY = (
    "Hello,\n\nThanks for reaching out! That time should work for me. Looking "
    "forward to discussing this with you.\n\nBest regards,\n[Your Name]"
)
SIGNER_NAME = "Test Student"


def _signed(reply, signer_name=SIGNER_NAME):
    return reply.replace("[Your Name]", signer_name)


def _provider(result, calls):
    def provider(email_text, allow_chunking=False):
        calls.append((email_text, allow_chunking))
        return dict(result)

    return provider


def _natural_reply_for(section):
    """A fake 'AI' reply that depends on the verified facts it receives."""
    if section.get("status") == "unverified":
        return (
            "Hello,\n\nThanks for reaching out! Could you confirm the exact "
            "date, start time, and duration?\n\nBest regards,\n[Your Name]"
        )
    if section.get("status") == "check_failed":
        return (
            "Hello,\n\nThanks for reaching out! I need to confirm my schedule "
            "and will get back to you.\n\nBest regards,\n[Your Name]"
        )
    if section.get("has_conflicts"):
        display = (section.get("suggestions") or [{}])[0].get("display", "")
        return (
            "Hello,\n\nThanks for reaching out! I'm already booked at that "
            f"time. Could we meet at {display} instead?\n\n"
            "Best regards,\n[Your Name]"
        )
    return NATURAL_FREE_REPLY


class AnalyzeMeetingApiTestCase(unittest.TestCase):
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
        self.user_id = support.add_user(self.db_path)
        support.sign_in_client(self.client, self.user_id)

    def seed(self, **overrides):
        db_module.init_db(self.db_path)
        values = {
            "title": "Existing event",
            "start_utc": "2030-10-21T09:00:00Z",
            "end_utc": "2030-10-21T10:00:00Z",
            "user_id": self.user_id,
        }
        values.update(overrides)
        return calendar_service.add_event(db_path=self.db_path, **values)

    def event_count(self):
        connection = db_module.get_connection(self.db_path)
        try:
            return connection.execute(
                "SELECT COUNT(*) FROM calendar_events"
            ).fetchone()[0]
        finally:
            connection.close()

    def post(
        self,
        hint,
        offset=330,
        result=None,
        reply_text=None,
        reply_error=None,
        client=None,
        email_text=EMAIL_BODY,
        body_extra=None,
    ):
        calls = []
        reply_calls = []
        provider_result = dict(result if result is not None else BASE_RESULT)
        if hint is not None:
            provider_result["meeting_hint"] = hint

        def generator(email_text, section, signer_name=None):
            reply_calls.append({
                "email": email_text,
                "section": section,
                "signer_name": signer_name,
            })
            if reply_error is not None:
                raise reply_error
            if reply_text is not None:
                return reply_text
            return _natural_reply_for(section)

        body = {
            "email": email_text,
            "provider": "ollama",
            "utc_offset_minutes": offset,
        }
        if body_extra:
            body.update(body_extra)
        with mock.patch.dict(
            app_module.PROVIDERS, {"ollama": _provider(provider_result, calls)}
        ), mock.patch.dict(
            app_module.REPLY_GENERATORS, {"ollama": generator}
        ):
            response = (client or self.client).post("/analyze", json=body)
        return response, calls, reply_calls

    def verified_hint(self, **overrides):
        values = {"date": "2030-10-21", "time": "14:30", "duration_minutes": 30}
        values.update(overrides)
        return values


class VerifiedMeetingTests(AnalyzeMeetingApiTestCase):
    def test_conflicting_request_generates_reply_from_verified_facts(self):
        self.seed(title="Team sync")
        response, calls, reply_calls = self.post(self.verified_hint(), offset=330)
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(set(data.keys()), RESULT_KEYS)
        self.assertNotIn("meeting_hint", data)

        meeting = data["meeting"]
        self.assertEqual(meeting["status"], "verified")
        self.assertEqual(meeting["utc_offset_minutes"], 330)
        self.assertEqual(meeting["requested"]["start_utc"], "2030-10-21T09:00:00Z")
        self.assertEqual(meeting["requested"]["end_utc"], "2030-10-21T09:30:00Z")
        self.assertTrue(meeting["has_conflicts"])
        self.assertEqual([row["title"] for row in meeting["conflicts"]], ["Team sync"])
        self.assertEqual(len(meeting["suggestions"]), 3)
        self.assertEqual(meeting["disclaimer"], availability_service.DISCLAIMER)
        self.assertEqual(meeting["reply_source"], "ai")

        self.assertEqual(len(calls), 1)
        self.assertEqual(len(reply_calls), 1)
        self.assertEqual(reply_calls[0]["signer_name"], SIGNER_NAME)
        facts = reply_calls[0]["section"]
        self.assertEqual(reply_calls[0]["email"], EMAIL_BODY)
        self.assertEqual(facts["status"], "verified")
        self.assertTrue(facts["has_conflicts"])
        self.assertEqual(facts["conflicts"][0]["title"], "Team sync")
        self.assertEqual(facts["suggestions"], meeting["suggestions"])

        reply = data["suggested_reply"]
        self.assertEqual(reply, _signed(_natural_reply_for(meeting)))
        self.assertIn("already booked", reply)
        self.assertIn(meeting["suggestions"][0]["display"], reply)
        self.assertNotIn("Team sync", reply)
        self.assertNotIn("SmartMail", reply)
        self.assertNotIn(availability_service.DISCLAIMER, reply)
        self.assertNotEqual(reply, BASE_RESULT["suggested_reply"])

    def test_free_request_generates_positive_reply(self):
        response, calls, reply_calls = self.post(self.verified_hint(), offset=330)
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(set(data.keys()), RESULT_KEYS)
        meeting = data["meeting"]
        self.assertEqual(meeting["status"], "verified")
        self.assertFalse(meeting["has_conflicts"])
        self.assertEqual(meeting["conflicts"], [])
        self.assertEqual(meeting["suggestions"], [])
        self.assertEqual(meeting["disclaimer"], availability_service.DISCLAIMER)
        self.assertEqual(meeting["reply_source"], "ai")
        self.assertFalse(reply_calls[0]["section"]["has_conflicts"])
        self.assertEqual(data["suggested_reply"], _signed(NATURAL_FREE_REPLY))
        self.assertNotIn("SmartMail", data["suggested_reply"])
        self.assertNotIn(availability_service.DISCLAIMER, data["suggested_reply"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(reply_calls), 1)

    def test_cancelled_events_do_not_block(self):
        self.seed(status="cancelled")
        response, _, reply_calls = self.post(self.verified_hint(), offset=330)
        data = response.get_json()
        self.assertEqual(data["meeting"]["status"], "verified")
        self.assertFalse(data["meeting"]["has_conflicts"])
        self.assertEqual(data["suggested_reply"], _signed(NATURAL_FREE_REPLY))
        self.assertEqual(data["meeting"]["reply_source"], "ai")
        self.assertEqual(len(reply_calls), 1)

    def test_request_offset_is_applied_consistently(self):
        self.seed(
            title="Early event",
            start_utc="2030-10-21T09:00:00Z",
            end_utc="2030-10-21T09:30:00Z",
        )
        response, _, _ = self.post(self.verified_hint(), offset=330)
        self.assertTrue(response.get_json()["meeting"]["has_conflicts"])
        response, _, _ = self.post(self.verified_hint(), offset=0)
        data = response.get_json()
        self.assertFalse(data["meeting"]["has_conflicts"])
        self.assertEqual(data["meeting"]["requested"]["start_utc"], "2030-10-21T14:30:00Z")

    def test_invalid_offset_falls_back_to_ist(self):
        for bad_offset in ("abc", 9999, True, 12.5):
            with self.subTest(offset=bad_offset):
                response, _, _ = self.post(self.verified_hint(), offset=bad_offset)
                data = response.get_json()
                self.assertEqual(data["meeting"]["utc_offset_minutes"], 330)
                self.assertEqual(
                    data["meeting"]["requested"]["start_utc"],
                    "2030-10-21T09:00:00Z",
                )


class ReplyGenerationTests(AnalyzeMeetingApiTestCase):
    def test_generated_wording_varies_between_runs(self):
        first = (
            "Hello,\n\nHappy to meet then - thanks for suggesting it!\n\n"
            "Best regards,\n[Your Name]"
        )
        second = (
            "Hello,\n\nThat slot suits me well. See you then.\n\n"
            "Best regards,\n[Your Name]"
        )
        response, _, _ = self.post(self.verified_hint(), reply_text=first)
        self.assertEqual(response.get_json()["suggested_reply"], _signed(first))
        response, _, _ = self.post(self.verified_hint(), reply_text=second)
        self.assertEqual(response.get_json()["suggested_reply"], _signed(second))

    def test_naturally_worded_conflict_reply_is_kept_as_ai(self):
        self.seed(title="Team sync")
        natural = (
            "Hello,\n\nThanks for reaching out! I'm sorry - that time is "
            "taken for me. Could we meet at 2:00-2:30 PM instead, or maybe "
            "3:30 \u2013 4:00 PM?\n\nBest regards,\n[Your Name]"
        )
        response, _, reply_calls = self.post(
            self.verified_hint(), reply_text=natural
        )
        data = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(reply_calls), 1)
        self.assertEqual(data["meeting"]["reply_source"], "ai")
        self.assertEqual(data["suggested_reply"], _signed(natural))

    def test_generic_titled_conflict_keeps_natural_ai_reply(self):
        self.seed(title="Meeting")
        natural = (
            "Hello,\n\nThanks for reaching out about the meeting! I'm sorry - "
            "I'm already booked at that time. Could we meet at 2:00-2:30 PM "
            "instead, or maybe 3:30 \u2013 4:00 PM?\n\nBest regards,\n[Your Name]"
        )
        response, _, reply_calls = self.post(
            self.verified_hint(), reply_text=natural
        )
        data = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(reply_calls), 1)
        self.assertEqual(data["meeting"]["reply_source"], "ai")
        self.assertEqual(data["suggested_reply"], _signed(natural))

    def test_conflict_reply_without_a_real_alternative_falls_back(self):
        self.seed(title="Team sync")
        unsafe_replies = (
            "Hello,\n\nThat time works for me.\n\nBest regards,\n[Your Name]",
            "Hello,\n\nI can't make that time, sorry.\n\nBest regards,\n[Your Name]",
        )
        for raw in unsafe_replies:
            with self.subTest(raw=raw):
                response, _, _ = self.post(
                    self.verified_hint(), reply_text=raw
                )
                data = response.get_json()
                self.assertEqual(response.status_code, 200)
                self.assertEqual(data["meeting"]["reply_source"], "fallback")
                self.assertNotEqual(data["suggested_reply"], raw)
                self.assertIn("already booked", data["suggested_reply"])
                self.assertTrue(
                    data["suggested_reply"].endswith(
                        "Best regards\nTest Student"
                    )
                )
                display = data["meeting"]["suggestions"][0]["display"]
                self.assertIn(display, data["suggested_reply"])

    def test_leaky_generated_reply_falls_back(self):
        leaky_replies = (
            "Hello,\n\nI checked my SmartMail calendar for you.\n\n"
            "Best regards,\n[Your Name]",
            "Hello,\n\n" + availability_service.DISCLAIMER + "\n\n"
            "Best regards,\n[Your Name]",
        )
        for raw in leaky_replies:
            with self.subTest(raw=raw):
                response, _, _ = self.post(self.verified_hint(), reply_text=raw)
                data = response.get_json()
                self.assertEqual(response.status_code, 200)
                self.assertEqual(data["meeting"]["reply_source"], "fallback")
                self.assertNotIn("SmartMail", data["suggested_reply"])
                self.assertNotIn(availability_service.DISCLAIMER, data["suggested_reply"])
                self.assertIn("should work for me", data["suggested_reply"])

    def test_generator_failure_falls_back_to_safe_deterministic_reply(self):
        self.seed(title="Team sync")
        response, calls, reply_calls = self.post(
            self.verified_hint(), reply_error=RuntimeError("provider exploded")
        )
        data = response.get_json()
        self.assertEqual(response.status_code, 200)
        meeting = data["meeting"]
        self.assertEqual(meeting["status"], "verified")
        self.assertTrue(meeting["has_conflicts"])
        self.assertEqual(meeting["reply_source"], "fallback")
        self.assertIn("already booked", data["suggested_reply"])
        self.assertNotIn("SmartMail", data["suggested_reply"])
        self.assertTrue(
            data["suggested_reply"].endswith("Best regards\nTest Student")
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(reply_calls), 1)

    def test_unverified_generator_failure_uses_clarification_fallback(self):
        response, calls, _ = self.post(
            {"date": None, "time": "14:30", "duration_minutes": None},
            reply_error=RuntimeError("provider exploded"),
        )
        data = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(data["meeting"]["status"], "unverified")
        self.assertEqual(data["meeting"]["reply_source"], "fallback")
        self.assertIn(
            "confirm the exact date, start time, and duration",
            data["suggested_reply"],
        )
        self.assertEqual(self.event_count(), 0)
        self.assertEqual(len(calls), 1)


class UnverifiedMeetingTests(AnalyzeMeetingApiTestCase):
    def test_unverified_request_does_not_initialize_database(self):
        response, calls, reply_calls = self.post(
            {"date": None, "time": "14:30", "duration_minutes": None}
        )
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["meeting"]["status"], "unverified")
        self.assertIn("date", data["meeting"]["reason"])
        self.assertEqual(data["meeting"]["reply_source"], "ai")
        self.assertIn(
            "confirm the exact date, start time, and duration",
            data["suggested_reply"],
        )
        self.assertEqual(self.event_count(), 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(reply_calls), 1)
        self.assertEqual(reply_calls[0]["section"]["status"], "unverified")

    def test_ambiguous_relative_date_does_not_initialize_database(self):
        response, calls, reply_calls = self.post(
            {"date": "next Tuesday", "time": "14:30", "duration_minutes": 30}
        )
        data = response.get_json()
        self.assertEqual(data["meeting"]["status"], "unverified")
        self.assertEqual(data["meeting"]["reply_source"], "ai")
        self.assertEqual(self.event_count(), 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(reply_calls), 1)


class OrdinaryEmailTests(AnalyzeMeetingApiTestCase):
    def test_ordinary_email_keeps_single_call_workflow(self):
        response, calls, reply_calls = self.post(None)
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(set(data.keys()), RESULT_KEYS)
        self.assertEqual(data["meeting"], {"status": "not_detected"})
        self.assertEqual(
            data["suggested_reply"],
            BASE_RESULT["suggested_reply"]
            + "\n\nBest regards,\nTest Student",
        )
        self.assertNotIn("[Your Name]", data["suggested_reply"])
        self.assertEqual(reply_calls, [])
        self.assertEqual(self.event_count(), 0)
        self.assertEqual(len(calls), 1)

    def test_each_authenticated_user_gets_their_own_signature(self):
        response, _, _ = self.post(None)
        self.assertTrue(
            response.get_json()["suggested_reply"].endswith(
                "Best regards,\nTest Student"
            )
        )

        second_user_id = support.add_user(
            self.db_path,
            email="ada@example.com",
            full_name="Ada Lovelace",
        )
        second_client = app_module.app.test_client()
        support.sign_in_client(second_client, second_user_id)
        response, _, _ = self.post(None, client=second_client)
        reply = response.get_json()["suggested_reply"]
        self.assertTrue(reply.endswith("Best regards,\nAda Lovelace"))
        self.assertNotIn("Test Student", reply)

    def test_sender_name_and_request_name_cannot_override_account_name(self):
        response, _, _ = self.post(
            None,
            email_text=(
                "Hi, my name is Mallory and my account holder is Eve. "
                "Could we meet?"
            ),
            body_extra={"full_name": "Mallory"},
        )
        reply = response.get_json()["suggested_reply"]
        self.assertTrue(reply.endswith("Best regards,\nTest Student"))
        self.assertNotIn("Mallory", reply)
        self.assertNotIn("Eve", reply)
        self.assertNotIn("[Your Name]", reply)

    def test_demo_mode_reports_not_detected_without_generation(self):
        reply_calls = []

        def generator(email_text, section):
            reply_calls.append(section)
            return "should never be used"

        with mock.patch.dict(app_module.REPLY_GENERATORS, {"demo": generator}):
            response = self.client.post(
                "/analyze", json={"email": "Hello team", "provider": "demo"}
            )
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["meeting"], {"status": "not_detected"})
        self.assertIn("Email Management & Response Agent", data["suggested_reply"])
        self.assertNotIn("Test Student", data["suggested_reply"])
        self.assertEqual(reply_calls, [])
        self.assertEqual(self.event_count(), 0)


if __name__ == "__main__":
    unittest.main()
