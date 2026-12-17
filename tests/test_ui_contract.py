"""Static contract tests for the Stage 4 frontend (offline, stdlib only).

These tests read the UI files and assert on the interface between the
frontend, the Stage 3 calendar APIs, and the design decisions taken in the
approved Stage 4 plan.
"""

import os
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DISCLAIMER_SENTENCE = (
    "Availability checks only consider events stored in this application's "
    "database, not external calendars."
)


def read_project_file(relative_path):
    with open(
        os.path.join(PROJECT_ROOT, *relative_path.split("/")), encoding="utf-8"
    ) as handle:
        return handle.read()


class IndexHtmlContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = read_project_file("templates/index.html")

    def test_sidebar_sections_and_panels(self):
        for needle in (
            'id="navEmail"',
            'id="navCalendar"',
            'id="navAvailability"',
            'id="panelEmail"',
            'id="panelCalendar"',
            'id="panelAvailability"',
        ):
            self.assertIn(needle, self.html)

    def test_email_panel_is_visible_by_default(self):
        self.assertIn('id="panelEmail" class="panel"', self.html)
        self.assertNotIn('id="panelEmail" class="panel" hidden', self.html)
        self.assertIn('id="panelCalendar" class="panel" hidden', self.html)
        self.assertIn('id="panelAvailability" class="panel" hidden', self.html)

    def test_scripts_are_loaded_in_required_order(self):
        for script in (
            "js/theme-init.js",
            "js/csrf.js",
            "js/script.js",
            "js/app.js",
            "js/theme.js",
        ):
            self.assertIn(script, self.html)
        self.assertLess(
            self.html.index("js/theme-init.js"), self.html.index("css/style.css")
        )
        self.assertLess(
            self.html.index("js/script.js"), self.html.index("js/app.js")
        )
        self.assertLess(
            self.html.index("js/app.js"), self.html.index("js/theme.js")
        )

    def test_email_extras(self):
        for needle in (
            'id="charCount"',
            'id="emailEmptyState"',
            'id="copyReplyBtn"',
            'data-sample="meeting"',
            'data-sample="urgent"',
        ):
            self.assertIn(needle, self.html)

    def test_calendar_controls(self):
        for needle in (
            'id="timezoneSelect"',
            'id="filterSearch"',
            'id="filterDate"',
            'id="filterType"',
            'id="filterStatus"',
            'id="filterResetBtn"',
            'id="addEventBtn"',
            'id="eventCountLabel"',
            'id="eventTableBody"',
            'id="calendarEmptyState"',
            'id="eventModal"',
            'id="modalTitle"',
            'id="eventForm"',
            'id="eventId"',
            'id="formTitle"',
            'id="formDate"',
            'id="formStart"',
            'id="formEnd"',
            'id="formType"',
            'id="formStatus"',
            'id="formLocation"',
            'id="formDescription"',
            'id="utcPreview"',
            'id="eventFormError"',
            'id="toast"',
            'id="toastMsg"',
        ):
            self.assertIn(needle, self.html)

    def test_timezone_option_values(self):
        for value in ("330", "0", "-300", "-480"):
            self.assertIn('value="%s"' % value, self.html)

    def test_availability_controls_and_disclaimer(self):
        for needle in (
            'id="availabilityForm"',
            'id="availDate"',
            'id="availTime"',
            'id="availDuration"',
            'id="availSubject"',
            'id="checkAvailabilityBtn"',
            'id="availStateEmpty"',
            'id="availStateSuccess"',
            'id="availStateConflict"',
            'id="availStateAlternatives"',
            'id="availConflictList"',
            'id="availSuggestionList"',
            'id="availFormError"',
            'id="availSuccessSuggestBtn"',
        ):
            self.assertIn(needle, self.html)
        self.assertIn(DISCLAIMER_SENTENCE, self.html)

    def test_dst_offset_disclaimer_sentence(self):
        self.assertIn(
            "Fixed UTC offsets are used. Daylight saving time is not "
            "automatically adjusted.",
            self.html,
        )

    def test_meeting_card_controls(self):
        for needle in (
            'id="meetingCard"',
            'id="meetingStatus"',
            'id="meetingDetails"',
            'id="meetingConflictList"',
            'id="meetingSuggestionList"',
            'id="meetingDisclaimer"',
        ):
            self.assertIn(needle, self.html)
        self.assertIn('id="meetingCard" class="card meeting-card" hidden', self.html)


class AppJsContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = read_project_file("static/js/app.js")

    def test_uses_the_stage_three_calendar_endpoints(self):
        for needle in (
            '"/api/calendar/events"',
            "/api/calendar/events/",
            '"/api/calendar/conflicts"',
            '"/api/calendar/suggestions"',
        ):
            self.assertIn(needle, self.js)

    def test_uses_post_put_and_delete_methods(self):
        for needle in ('"POST"', '"PUT"', '"DELETE"'):
            self.assertIn(needle, self.js)

    def test_fixed_timezone_offsets_and_helpers(self):
        for needle in ("330", "-300", "-480", "toUtcString", "utcToLocalParts"):
            self.assertIn(needle, self.js)

    def test_suggestions_only_prefill_the_event_form(self):
        self.assertIn("openEventModal(", self.js)
        self.assertIn('showPanel("calendar")', self.js)
        self.assertIn("press Save Event", self.js)

    def test_sample_buttons_do_not_trigger_analysis(self):
        self.assertNotIn('$("analyzeBtn").click()', self.js)

    def test_timezone_choice_is_persisted(self):
        self.assertIn("calendarUtcOffsetMinutes", self.js)
        self.assertIn("localStorage", self.js)

    def test_overnight_slots_are_rejected(self):
        self.assertIn("crossesMidnight", self.js)
        self.assertIn("would cross midnight", self.js)

    def test_availability_disclaimer_is_the_exact_sentence(self):
        self.assertIn("AVAILABILITY_DISCLAIMER", self.js)
        self.assertIn(DISCLAIMER_SENTENCE, self.js)

    def test_clear_button_refreshes_the_character_counter(self):
        self.assertIn('"clearBtn"', self.js)

    def test_meeting_card_use_time_event_is_wired_to_use_time_slot(self):
        self.assertIn('"smartmail:use-time"', self.js)
        self.assertIn("useTimeSlot(", self.js)
        self.assertIn('showPanel("calendar")', self.js)
        self.assertIn("press Save Event", self.js)


class ScriptJsExtrasTests(unittest.TestCase):
    def test_email_empty_state_is_toggled_by_script_js(self):
        script = read_project_file("static/js/script.js")
        self.assertIn("emailEmptyState", script)

    def test_script_js_sends_timezone_offset_and_renders_meeting_card(self):
        script = read_project_file("static/js/script.js")
        for needle in (
            "calendarUtcOffsetMinutes",
            "utc_offset_minutes",
            "renderMeetingCard",
            '"smartmail:use-time"',
            '"Use This Time"',
            "data-use-start",
        ):
            self.assertIn(needle, script)

    def test_meeting_card_never_sends_email_automatically(self):
        script = read_project_file("static/js/script.js")
        self.assertIn("press Save Event", script)
        self.assertNotIn('type="submit"', script)


class StyleCssContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.css = read_project_file("static/css/style.css")

    def test_design_tokens_are_present(self):
        for needle in (
            "--primary:",
            "--primary-container:",
            "--surface:",
            "--surface-high:",
            "--on-surface:",
            "--radius:",
        ):
            self.assertIn(needle, self.css)


class OfflineGuardTests(unittest.TestCase):
    def test_no_external_network_references(self):
        for path in (
            "templates/index.html",
            "static/css/style.css",
            "static/js/script.js",
            "static/js/app.js",
            "static/js/password-toggle.js",
        ):
            content = read_project_file(path)
            for forbidden in (
                "http://",
                "https://",
                "cdn.",
                "googleapis",
                "unpkg",
                "jsdelivr",
                "cdnjs",
            ):
                self.assertNotIn(
                    forbidden,
                    content,
                    "Unexpected external reference %r in %s" % (forbidden, path),
                )


if __name__ == "__main__":
    unittest.main()
