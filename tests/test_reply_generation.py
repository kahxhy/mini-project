"""Unit tests for the AI reply-generation helpers in app.py: prompt building,
output parsing, and the safety validation of generated replies (stdlib only)."""

import logging
import os
import sys
import threading
import unittest
from unittest import mock

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

with mock.patch.object(threading, "Thread"):
    import app as app_module

import availability_service

logging.disable(logging.CRITICAL)


def verified_conflict_section(title="Team sync"):
    return {
        "status": "verified",
        "requested": {
            "display": "Oct 19, 2026, 14:30 - 15:00",
            "duration_minutes": 30,
        },
        "has_conflicts": True,
        "conflicts": [
            {
                "id": 1,
                "title": title,
                "status": "confirmed",
                "display": "Oct 19, 2026, 14:30 - 15:30",
            }
        ],
        "suggestions": [
            {"rank": 1, "display": "Oct 19, 2026, 15:30 - 16:00"},
            {"rank": 2, "display": "Oct 19, 2026, 16:00 - 16:30"},
        ],
        "disclaimer": availability_service.DISCLAIMER,
    }


def free_section():
    return {
        "status": "verified",
        "requested": {
            "display": "Oct 19, 2026, 14:30 - 15:00",
            "duration_minutes": 30,
        },
        "has_conflicts": False,
        "conflicts": [],
        "suggestions": [],
        "disclaimer": availability_service.DISCLAIMER,
    }


class ReplyPromptTests(unittest.TestCase):
    def test_prompt_includes_email_and_verified_conflict_facts(self):
        prompt = app_module._reply_prompt(
            "Please can we meet tomorrow?", verified_conflict_section()
        )
        self.assertIn("Please can we meet tomorrow?", prompt)
        self.assertIn("Oct 19, 2026, 14:30 - 15:00", prompt)
        self.assertIn("Oct 19, 2026, 15:30 - 16:00", prompt)
        self.assertIn('"has_conflict": true', prompt)
        self.assertIn('"requested_duration_minutes": 30', prompt)

    def test_prompt_truncates_very_long_emails(self):
        prompt = app_module._reply_prompt("x" * 2500, free_section())
        self.assertIn("[email truncated]", prompt)
        self.assertEqual(prompt.count("x"), app_module.REPLY_EMAIL_EXCERPT_CHARS)

    def test_prompt_for_unverified_request_includes_missing_details(self):
        section = {
            "status": "unverified",
            "reason": "The email did not state an explicit duration.",
            "partial": {"date": "2026-10-19", "time": "14:00", "duration_minutes": None},
        }
        prompt = app_module._reply_prompt("Can we meet?", section)
        self.assertIn('"status": "unverified"', prompt)
        self.assertIn("did not state an explicit duration", prompt)
        self.assertIn('"partial_details"', prompt)

    def test_prompt_for_failed_check_has_no_conflict_or_alternative_flags(self):
        section = {
            "status": "check_failed",
            "requested": {
                "display": "Oct 19, 2026, 14:30 - 15:00",
                "duration_minutes": 30,
            },
        }
        prompt = app_module._reply_prompt("Can we meet?", section)
        self.assertIn('"status": "check_failed"', prompt)
        self.assertNotIn('"has_conflict"', prompt)
        self.assertNotIn('"alternatives"', prompt)

    def test_prompt_includes_trusted_account_holder_name(self):
        prompt = app_module._reply_prompt(
            "Can we meet?", free_section(), "Test Student"
        )
        self.assertIn(
            "ACCOUNT HOLDER NAME (trusted, for the signature): Test Student",
            prompt,
        )

    def test_prompt_marks_missing_account_holder_name(self):
        prompt = app_module._reply_prompt("Can we meet?", free_section())
        self.assertIn("ACCOUNT HOLDER NAME: unavailable", prompt)

    def test_system_prompt_rejects_sender_names_and_invented_details(self):
        self.assertIn(
            "Never use a name from the original email",
            app_module.REPLY_SYSTEM_PROMPT,
        )
        self.assertIn(
            "Do not invent a title, team, company",
            app_module.REPLY_SYSTEM_PROMPT,
        )


class ReplyOutputParsingTests(unittest.TestCase):
    def test_plain_json_object(self):
        self.assertEqual(
            app_module._parse_reply_output('{"reply": "Hello there"}'),
            "Hello there",
        )

    def test_fenced_json_and_surrounding_prose(self):
        raw = 'Here is the reply:\n```json\n{"reply": "Hi, sounds good."}\n```'
        self.assertEqual(
            app_module._parse_reply_output(raw), "Hi, sounds good."
        )

    def test_missing_or_empty_reply_raises(self):
        for raw in ('{"other": 1}', '{"reply": "   "}', "no json at all", ""):
            with self.subTest(raw=raw):
                with self.assertRaises(app_module.ProviderOutputError):
                    app_module._parse_reply_output(raw)


class FinalizeAiReplyTests(unittest.TestCase):
    def test_valid_varied_reply_passes_through_unchanged(self):
        reply = (
            "Hello,\n\nI'll check my calendar right away and confirm.\n\n"
            "Best regards,\n[Your Name]"
        )
        self.assertEqual(
            app_module._finalize_ai_reply(reply, free_section()), reply
        )

    def test_missing_envelope_is_added(self):
        result = app_module._finalize_ai_reply("Sounds good, see you then.", free_section())
        self.assertTrue(result.startswith("Hello,\n\n"))
        self.assertIn("Best regards,", result)
        self.assertTrue(result.endswith("[Your Name]"))

    def test_missing_signature_placeholder_is_added(self):
        result = app_module._finalize_ai_reply(
            "Hello,\n\nHappy to meet then.\n\nBest regards", free_section()
        )
        self.assertTrue(result.endswith("[Your Name]"))

    def test_leaky_replies_are_rejected(self):
        leaks = (
            "Hello,\n\nI checked my SmartMail calendar.\n\nBest regards,\n[Your Name]",
            "Hello,\n\nThe database shows no events.\n\nBest regards,\n[Your Name]",
            "Hello,\n\nEvents stored in this application were checked.\n\n"
            "Best regards,\n[Your Name]",
            "Hello,\n\n" + availability_service.DISCLAIMER + "\n\nBest regards,\n[Your Name]",
        )
        for raw in leaks:
            with self.subTest(raw=raw):
                self.assertIsNone(app_module._finalize_ai_reply(raw, free_section()))

    def test_conflict_event_titles_are_rejected(self):
        raw = (
            "Hello,\n\nI'm booked because of Team sync. Could we pick another "
            "time?\n\nBest regards,\n[Your Name]"
        )
        self.assertIsNone(
            app_module._finalize_ai_reply(raw, verified_conflict_section())
        )

    def test_generic_event_titles_do_not_reject_natural_mentions(self):
        sentences = {
            "Meeting": "Thanks for reaching out about the meeting - I'm already booked then.",
            "Class": "Sorry, I have a class at that time.",
            "Exam": "Unfortunately that clashes with an exam.",
            "Appointment": "I'm booked for an appointment then.",
            "Event": "I have another event at that time.",
            "Personal": "I have a personal commitment then.",
            "Call": "I'm on a call at that time.",
            "Lunch": "That overlaps with my lunch.",
            "Interview": "I have an interview then.",
            "Standup": "I'm in standup at that time.",
            "Stand-up": "I'm in stand-up at that time.",
            "Sync": "I have a sync then.",
            "Training": "I'm in training at that time.",
            "Workshop": "I have a workshop then.",
            "Review": "That clashes with a review.",
            "Session": "I have a session at that time.",
            "Deadline": "I have a deadline then.",
            "Reminder": "I have a reminder for that slot.",
            "Holiday": "I'm away on holiday then.",
            "Vacation": "I'm on vacation at that time.",
        }
        for title, sentence in sentences.items():
            with self.subTest(title=title):
                raw = (
                    f"Hello,\n\n{sentence} Would 3:30 to 4:00 PM work "
                    "instead?\n\nBest regards,\n[Your Name]"
                )
                self.assertIsNotNone(
                    app_module._finalize_ai_reply(
                        raw, verified_conflict_section(title=title)
                    )
                )

    def test_phrase_matching_does_not_match_substrings(self):
        raw = (
            "Hello,\n\nThanks for the meeting request - I'm booked then. "
            "Could we do 3:30 to 4:00 PM?\n\nBest regards,\n[Your Name]"
        )
        self.assertIsNotNone(
            app_module._finalize_ai_reply(
                raw, verified_conflict_section(title="Meet")
            )
        )

    def test_specific_multi_word_titles_are_still_rejected(self):
        raw = (
            "Hello,\n\nI can't - I'm in the Project Team Meeting. Could we do "
            "3:30 to 4:00 PM?\n\nBest regards,\n[Your Name]"
        )
        logging.disable(logging.NOTSET)
        try:
            with self.assertLogs(app_module.app.logger, level="WARNING") as captured:
                result = app_module._finalize_ai_reply(
                    raw, verified_conflict_section(title="Project Team Meeting")
                )
        finally:
            logging.disable(logging.CRITICAL)
        self.assertIsNone(result)
        self.assertIn("conflict_title", "\n".join(captured.output))
        case_mixed = raw.replace("Project Team Meeting", "project team meeting")
        self.assertIsNone(
            app_module._finalize_ai_reply(
                case_mixed, verified_conflict_section(title="Project Team Meeting")
            )
        )

    def test_single_word_specific_titles_are_still_rejected(self):
        raw = (
            "Hello,\n\nI have onboarding at that time - could we do "
            "3:30 to 4:00 PM instead?\n\nBest regards,\n[Your Name]"
        )
        self.assertIsNone(
            app_module._finalize_ai_reply(
                raw, verified_conflict_section(title="Onboarding")
            )
        )

    def test_affirmative_claim_is_rejected_when_a_conflict_exists(self):
        for phrase in ("That works for me.", "That time should work for me.", "I'm free then."):
            with self.subTest(phrase=phrase):
                raw = f"Hello,\n\n{phrase}\n\nBest regards,\n[Your Name]"
                self.assertIsNone(
                    app_module._finalize_ai_reply(raw, verified_conflict_section())
                )

    def test_conflict_reply_must_quote_a_real_alternative(self):
        declined = (
            "Hello,\n\nI can't make that time. Could we try another slot?\n\n"
            "Best regards,\n[Your Name]"
        )
        self.assertIsNone(
            app_module._finalize_ai_reply(declined, verified_conflict_section())
        )
        offered = (
            "Hello,\n\nI can't make that time - could we meet at "
            "Oct 19, 2026, 16:00 - 16:30 instead?\n\nBest regards,\n[Your Name]"
        )
        self.assertEqual(
            app_module._finalize_ai_reply(offered, verified_conflict_section()),
            offered,
        )

    def test_naturally_formatted_alternatives_are_accepted(self):
        replies = (
            "Hello,\n\nI can't make that time - could we meet at "
            "Oct 19, 2026, 15:30 - 16:00 instead?\n\nBest regards,\n[Your Name]",
            "Hello,\n\nI'm already booked then. Would 3:30-4:00 PM work "
            "instead?\n\nBest regards,\n[Your Name]",
            "Hello,\n\nAfraid that clashes - how about 3:30 \u2013 4:00 PM?\n\n"
            "Best regards,\n[Your Name]",
            "Hello,\n\nThat slot is taken. Could we do 3:30 \u2014 4:00 PM "
            "instead?\n\nBest regards,\n[Your Name]",
            "Hello,\n\nI'm tied up then - would 3:30 to 4:00 PM suit you?\n\n"
            "Best regards,\n[Your Name]",
            "Hello,\n\nI have a clash there. 15:30 or 16:00 would both work "
            "for me.\n\nBest regards,\n[Your Name]",
            "Hello,\n\nBooked at that time, sorry. Maybe 3:30 or 4:00 PM?\n\n"
            "Best regards,\n[Your Name]",
            "Hello,\n\nI'm booked at 2:30 PM, but 15:30 to 16:00 works.\n\n"
            "Best regards,\n[Your Name]",
        )
        for raw in replies:
            with self.subTest(raw=raw):
                self.assertIsNotNone(
                    app_module._finalize_ai_reply(raw, verified_conflict_section())
                )

    def test_invented_or_mis_combined_ranges_are_rejected(self):
        replies = (
            "Hello,\n\nCould we do 9:30 - 11:30 instead?\n\nBest regards,\n[Your Name]",
            "Hello,\n\nCould we do 15:30 - 16:30 instead?\n\nBest regards,\n[Your Name]",
            "Hello,\n\nCould we do 15:45 - 16:00 instead?\n\nBest regards,\n[Your Name]",
            "Hello,\n\nCould we do 15:30 - 16:15 instead?\n\nBest regards,\n[Your Name]",
            "Hello,\n\nCould we do 9:45 or 16:00 instead?\n\nBest regards,\n[Your Name]",
        )
        for raw in replies:
            with self.subTest(raw=raw):
                self.assertIsNone(
                    app_module._finalize_ai_reply(raw, verified_conflict_section())
                )

    def test_alternative_on_a_wrong_date_is_rejected(self):
        replies = (
            "Hello,\n\nCould we meet Oct 21, 2026, 15:30 - 16:00 instead?\n\n"
            "Best regards,\n[Your Name]",
            "Hello,\n\nCould we meet September 19, 2026, 15:30 - 16:00 instead?\n\n"
            "Best regards,\n[Your Name]",
        )
        for raw in replies:
            with self.subTest(raw=raw):
                self.assertIsNone(
                    app_module._finalize_ai_reply(raw, verified_conflict_section())
                )

    def test_mentions_without_a_real_alternative_are_rejected(self):
        replies = (
            "Hello,\n\nSorry, I'm booked at 14:30.\n\nBest regards,\n[Your Name]",
            "Hello,\n\nThat clashes with my 2:30 PM meeting.\n\n"
            "Best regards,\n[Your Name]",
        )
        for raw in replies:
            with self.subTest(raw=raw):
                self.assertIsNone(
                    app_module._finalize_ai_reply(raw, verified_conflict_section())
                )

    def test_rejection_logging_names_the_rule_without_reply_content(self):
        raw = (
            "Hello,\n\nI checked my SmartMail calendar for Team sync.\n\n"
            "Best regards,\n[Your Name]"
        )
        logging.disable(logging.NOTSET)
        try:
            with self.assertLogs(app_module.app.logger, level="WARNING") as captured:
                result = app_module._finalize_ai_reply(
                    raw, verified_conflict_section()
                )
        finally:
            logging.disable(logging.CRITICAL)
        self.assertIsNone(result)
        messages = "\n".join(captured.output)
        self.assertIn("leaky_term", messages)
        self.assertIn("chars=", messages)
        self.assertNotIn("SmartMail", messages)
        self.assertNotIn("Team sync", messages)
        self.assertNotIn("Hello,", messages)

    def test_free_reply_may_accept_the_time(self):
        raw = (
            "Hello,\n\nThanks for reaching out! That time should work for me.\n\n"
            "Best regards,\n[Your Name]"
        )
        self.assertEqual(app_module._finalize_ai_reply(raw, free_section()), raw)


class SignaturePersonalizationTests(unittest.TestCase):
    def test_signer_name_is_normalized_from_the_user_record(self):
        self.assertEqual(
            app_module._signer_name_from_user(
                {"full_name": "  Test \n Student  "}
            ),
            "Test Student",
        )
        self.assertEqual(app_module._signer_name_from_user(None), "")
        self.assertEqual(app_module._signer_name_from_user({"full_name": ""}), "")

    def test_common_name_placeholders_use_the_authenticated_name(self):
        placeholders = (
            "[Your Name]",
            "[your name]",
            "[Your Full Name]",
            "[Name]",
            "<Your Name>",
            "{Your Name}",
        )
        for placeholder in placeholders:
            with self.subTest(placeholder=placeholder):
                raw = (
                    "Hello,\n\nThanks for reaching out.\n\n"
                    f"Best regards,\n{placeholder}"
                )
                result = app_module._finalize_ai_reply(
                    raw, free_section(), "Test Student"
                )
                self.assertTrue(result.endswith("Test Student"))
                self.assertNotIn(placeholder, result)

    def test_role_and_team_placeholders_are_preserved(self):
        raw = (
            "Hello,\n\nThanks for reaching out.\n\n"
            "Best regards,\n[Your Name]\n[Your Role]\n[Your Team]"
        )
        result = app_module._finalize_ai_reply(raw, free_section(), "Test Student")
        self.assertIn("Test Student\n[Your Role]\n[Your Team]", result)
        self.assertNotIn("[Your Name]", result)

    def test_name_is_inserted_after_an_existing_signoff(self):
        raw = (
            "Hello,\n\nThanks for reaching out.\n\n"
            "Best regards,\n[Your Role]"
        )
        result = app_module._finalize_ai_reply(raw, free_section(), "Test Student")
        self.assertIn("Best regards,\nTest Student\n[Your Role]", result)

    def test_standard_signoff_is_added_when_none_exists(self):
        result = app_module._finalize_ai_reply(
            "Sounds good, see you then.", free_section(), "Test Student"
        )
        self.assertTrue(result.endswith("Best regards,\nTest Student"))

    def test_existing_non_placeholder_signature_name_is_not_overridden(self):
        raw = (
            "Hello,\n\nThanks for reaching out.\n\n"
            "Best regards,\nExisting Name"
        )
        result = app_module._finalize_ai_reply(raw, free_section(), "Test Student")
        self.assertIn("Existing Name", result)
        self.assertNotIn("Test Student", result)

    def test_missing_name_does_not_create_a_fabricated_signature(self):
        raw = (
            "Hello,\n\nThanks for reaching out.\n\n"
            "Best regards,\n[Your Name]"
        )
        self.assertEqual(
            app_module._finalize_ai_reply(raw, free_section()), raw
        )
        self.assertEqual(
            app_module._personalize_reply_signature(raw, ""), raw
        )

    def test_personalization_is_idempotent(self):
        raw = (
            "Hello,\n\nThanks for reaching out.\n\n"
            "Best regards,\n[Your Name]"
        )
        once = app_module._personalize_reply_signature(raw, "Test Student")
        twice = app_module._personalize_reply_signature(once, "Test Student")
        self.assertEqual(once, twice)


if __name__ == "__main__":
    unittest.main()
