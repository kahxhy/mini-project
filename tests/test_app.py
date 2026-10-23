import logging
import os
import re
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

import support

logging.disable(logging.CRITICAL)

VALID_RESULT = {
    "category": "Work",
    "summary": "A summary of the email.",
    "suggested_reply": "A polite reply.",
}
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
    "category",
    "summary",
    "suggested_reply",
    "demo",
    "provider",
    "mode",
    "meeting",
}


def _fake_provider(name, result, calls):
    def provider(email_text, allow_chunking=False):
        calls.append((name, allow_chunking))
        if isinstance(result, BaseException):
            raise result
        return dict(result)

    return provider


class ModelOutputParsingTests(unittest.TestCase):
    def test_valid_json(self):
        raw = '{"category": "Work", "summary": "Short summary", "suggested_reply": "Reply text"}'
        self.assertEqual(
            app_module._parse_model_output(raw),
            {"category": "Work", "summary": "Short summary", "suggested_reply": "Reply text"},
        )

    def test_fenced_json(self):
        raw = (
            "```json\n"
            '{"category": "Finance", "summary": "Invoice summary", "suggested_reply": "Thanks"}\n'
            "```"
        )
        self.assertEqual(
            app_module._parse_model_output(raw),
            {"category": "Finance", "summary": "Invoice summary", "suggested_reply": "Thanks"},
        )

    def test_supported_field_aliases(self):
        raw = '{"label": "Finance", "tldr": "Money stuff", "draft": "Dear X"}'
        self.assertEqual(
            app_module._parse_model_output(raw),
            {"category": "Finance", "summary": "Money stuff", "suggested_reply": "Dear X"},
        )

    def test_prose_surrounding_json(self):
        raw = (
            'Here is the result: {"category": "Work", "summary": "S", "suggested_reply": "R"} '
            "Hope that helps!"
        )
        self.assertEqual(
            app_module._parse_model_output(raw),
            {"category": "Work", "summary": "S", "suggested_reply": "R"},
        )

    def test_extra_json_keys_are_dropped(self):
        raw = (
            '{"category": "Work", "summary": "S", "suggested_reply": "R", "confidence": 0.9}'
        )
        self.assertEqual(
            app_module._parse_model_output(raw),
            {"category": "Work", "summary": "S", "suggested_reply": "R"},
        )

    def test_missing_required_field_raises(self):
        with self.assertRaises(app_module.ProviderOutputError) as ctx:
            app_module._parse_model_output('{"category": "Work", "summary": "Only two"}')
        self.assertIn("suggested_reply", str(ctx.exception))

    def test_empty_output_raises(self):
        with self.assertRaises(app_module.ProviderOutputError):
            app_module._parse_model_output("")
        with self.assertRaises(app_module.ProviderOutputError):
            app_module._parse_model_output("   \n  ")

    def test_plain_text_output_raises(self):
        with self.assertRaises(app_module.ProviderOutputError):
            app_module._parse_model_output("Not JSON at all.")

    def test_salvage_fields_without_braces(self):
        raw = '"category": "Work", "summary": "Short summary", "suggested_reply": "Reply text"'
        self.assertEqual(
            app_module._parse_model_output(raw),
            {"category": "Work", "summary": "Short summary", "suggested_reply": "Reply text"},
        )


class LongEmailTests(unittest.TestCase):
    def test_estimate_tokens(self):
        self.assertEqual(app_module._estimate_tokens(""), 1)
        self.assertEqual(app_module._estimate_tokens("abcd" * 25), 25)

    def test_split_short_text_returns_single_chunk(self):
        self.assertEqual(app_module._split_email("Short email text", 100), ["Short email text"])

    def test_split_respects_limit_and_preserves_content(self):
        text = ("Sentence one. " * 50) + "\n\n" + ("x" * 200)
        chunks = app_module._split_email(text, 100)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= 100 for chunk in chunks))
        self.assertTrue(all(chunk for chunk in chunks))
        self.assertEqual(
            re.sub(r"\s+", "", "".join(chunks)),
            re.sub(r"\s+", "", text),
        )

    def test_split_long_unbroken_text(self):
        chunks = app_module._split_email("a" * 250, 100)
        self.assertEqual([len(chunk) for chunk in chunks], [100, 100, 50])

    def test_combine_notes_within_budget(self):
        def merge(batch):
            raise AssertionError("merge should not be called within budget")

        block = app_module._combine_notes(["first", "second"], 1000, merge)
        self.assertIn("1) first", block)
        self.assertIn("2) second", block)

    def test_combine_notes_merges_when_over_budget(self):
        notes = ["word " * 80] * 4
        merged_batches = []

        def merge(batch):
            merged_batches.append(list(batch))
            return "merged"

        block = app_module._combine_notes(notes, 300, merge)
        self.assertTrue(merged_batches)
        self.assertEqual(block, "1) merged\n2) merged\n3) merged\n4) merged")

    def test_combine_notes_raises_when_still_too_long(self):
        notes = ["word " * 80] * 2

        def merge(batch):
            return batch[0]

        with self.assertRaises(app_module.ProviderSizeError):
            app_module._combine_notes(notes, 50, merge)

    def test_groq_single_budget(self):
        with mock.patch.object(app_module, "GROQ_TPM_TOKENS", 8000), \
                mock.patch.object(app_module, "GROQ_OUTPUT_TOKENS", 1024), \
                mock.patch.object(app_module, "GROQ_MAX_INPUT_TOKENS", 6800):
            self.assertEqual(app_module._groq_single_budget(), 6800)
        with mock.patch.object(app_module, "GROQ_TPM_TOKENS", 100), \
                mock.patch.object(app_module, "GROQ_OUTPUT_TOKENS", 100):
            self.assertEqual(app_module._groq_single_budget(), 500)


class ProviderFallbackTests(unittest.TestCase):
    def test_providers_registry(self):
        self.assertEqual(set(app_module.PROVIDERS.keys()), {"groq", "ollama"})

    def test_auto_tries_groq_then_ollama(self):
        calls = []
        providers = {
            "groq": _fake_provider("groq", app_module.ProviderError("groq down"), calls),
            "ollama": _fake_provider("ollama", VALID_RESULT, calls),
        }
        with mock.patch.dict(app_module.PROVIDERS, providers):
            result = app_module.analyze_email("Hello", "auto")
        self.assertEqual([name for name, _ in calls], ["groq", "ollama"])
        self.assertEqual([flag for _, flag in calls], [False, False])
        self.assertFalse(result["demo"])
        self.assertEqual(result["provider"], "ollama")
        self.assertEqual(result["mode"], "auto")
        self.assertEqual(result["category"], "Work")

    def test_auto_groq_called_without_chunking(self):
        calls = []
        providers = {"groq": _fake_provider("groq", VALID_RESULT, calls)}
        with mock.patch.dict(app_module.PROVIDERS, providers):
            result = app_module.analyze_email("Hello", "auto")
        self.assertEqual(calls, [("groq", False)])
        self.assertEqual(result["provider"], "groq")

    def test_auto_falls_back_to_demo_when_both_fail(self):
        calls = []
        providers = {
            "groq": _fake_provider("groq", app_module.ProviderError("groq down"), calls),
            "ollama": _fake_provider("ollama", app_module.ProviderError("ollama down"), calls),
        }
        with mock.patch.dict(app_module.PROVIDERS, providers):
            result = app_module.analyze_email("Hello", "auto")
        self.assertTrue(result["demo"])
        self.assertEqual(result["provider"], "demo")
        self.assertEqual(result["mode"], "auto")
        self.assertIsInstance(result["note"], str)
        self.assertTrue(result["note"])

    def test_auto_size_error_raises_too_large(self):
        calls = []
        providers = {
            "groq": _fake_provider("groq", app_module.ProviderSizeError("too big"), calls),
            "ollama": _fake_provider("ollama", app_module.ProviderSizeError("too big local"), calls),
        }
        with mock.patch.dict(app_module.PROVIDERS, providers):
            with self.assertRaises(app_module.ProviderError) as ctx:
                app_module.analyze_email("Hello", "auto")
        self.assertIn("too large", str(ctx.exception).lower())

    def test_manual_groq_does_not_fall_back(self):
        calls = []
        providers = {
            "groq": _fake_provider("groq", app_module.ProviderError("groq down"), calls),
            "ollama": _fake_provider("ollama", VALID_RESULT, calls),
        }
        with mock.patch.dict(app_module.PROVIDERS, providers):
            with self.assertRaises(app_module.ProviderError):
                app_module.analyze_email("Hello", "groq")
        self.assertEqual([name for name, _ in calls], ["groq"])

    def test_manual_ollama_does_not_fall_back(self):
        calls = []
        providers = {
            "groq": _fake_provider("groq", VALID_RESULT, calls),
            "ollama": _fake_provider("ollama", app_module.ProviderError("ollama down"), calls),
        }
        with mock.patch.dict(app_module.PROVIDERS, providers):
            with self.assertRaises(app_module.ProviderError):
                app_module.analyze_email("Hello", "ollama")
        self.assertEqual([name for name, _ in calls], ["ollama"])

    def test_manual_groq_allows_chunking(self):
        calls = []
        providers = {"groq": _fake_provider("groq", VALID_RESULT, calls)}
        with mock.patch.dict(app_module.PROVIDERS, providers):
            result = app_module.analyze_email("Hello", "groq")
        self.assertEqual(calls, [("groq", True)])
        self.assertEqual(result["provider"], "groq")
        self.assertEqual(result["mode"], "groq")


class AnalyzeRouteTests(unittest.TestCase):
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
        self.client, self.user_id = support.authenticated_client(
            app_module, self.db_path
        )

    def test_empty_email_returns_400(self):
        response = self.client.post("/analyze", json={"email": "", "provider": "demo"})
        self.assertEqual(response.status_code, 400)
        data = response.get_json()
        self.assertIn("error", data)
        self.assertIsInstance(data["error"], str)

    def test_whitespace_email_returns_400(self):
        response = self.client.post("/analyze", json={"email": "   \n  ", "provider": "demo"})
        self.assertEqual(response.status_code, 400)

    def test_missing_email_returns_400(self):
        response = self.client.post("/analyze", json={})
        self.assertEqual(response.status_code, 400)

    def test_non_json_body_returns_400(self):
        response = self.client.post("/analyze", data="not json", content_type="text/plain")
        self.assertEqual(response.status_code, 400)

    def test_invalid_provider_returns_400(self):
        response = self.client.post(
            "/analyze", json={"email": "Hello", "provider": "bogus"}
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("error", response.get_json())

    def test_demo_mode_response_shape(self):
        response = self.client.post(
            "/analyze", json={"email": "Hello team", "provider": "demo"}
        )
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(set(data.keys()), DEMO_KEYS)
        self.assertIs(data["demo"], True)
        self.assertEqual(data["provider"], "demo")
        self.assertEqual(data["mode"], "demo")
        self.assertIsInstance(data["note"], str)
        self.assertTrue(data["note"])
        for key in ("category", "summary", "suggested_reply"):
            self.assertIsInstance(data[key], str)
            self.assertTrue(data[key])
        self.assertIn("demo", data["category"].lower())

    def test_success_response_shape_with_patched_ollama(self):
        calls = []
        providers = {"ollama": _fake_provider("ollama", VALID_RESULT, calls)}
        with mock.patch.dict(app_module.PROVIDERS, providers):
            response = self.client.post(
                "/analyze", json={"email": "Hello", "provider": "ollama"}
            )
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(set(data.keys()), RESULT_KEYS)
        self.assertIs(data["demo"], False)
        self.assertEqual(data["provider"], "ollama")
        self.assertEqual(data["mode"], "ollama")
        self.assertEqual(calls, [("ollama", False)])

    def test_manual_provider_failure_returns_503(self):
        calls = []
        providers = {
            "groq": _fake_provider("groq", app_module.ProviderError("groq down"), calls),
            "ollama": _fake_provider("ollama", VALID_RESULT, calls),
        }
        with mock.patch.dict(app_module.PROVIDERS, providers):
            response = self.client.post(
                "/analyze", json={"email": "Hello", "provider": "groq"}
            )
        self.assertEqual(response.status_code, 503)
        data = response.get_json()
        self.assertIn("error", data)
        self.assertIsInstance(data["error"], str)
        self.assertTrue(data["error"])
        self.assertEqual([name for name, _ in calls], ["groq"])


class MockedProviderPipelineTests(unittest.TestCase):
    def test_groq_chunked_pipeline_without_network(self):
        email_text = "Detail sentence. " * 600
        with mock.patch.object(app_module, "GROQ_API_KEY", "test-key"), \
                mock.patch.object(app_module, "GROQ_MAX_INPUT_TOKENS", 1000), \
                mock.patch.object(app_module, "_groq_notes_call", return_value="part notes") as notes_mock, \
                mock.patch.object(
                    app_module, "_groq_final_call", return_value=dict(VALID_RESULT)
                ) as final_mock:
            result = app_module._analyze_with_groq(email_text, allow_chunking=True)
        self.assertEqual(notes_mock.call_count, 1)
        self.assertEqual(final_mock.call_count, 1)
        self.assertEqual(result, VALID_RESULT)
        messages = notes_mock.call_args[0][1]
        self.assertEqual(messages[0]["role"], "system")
        self.assertTrue(messages[1]["content"].startswith("PART 1 of 1"))

    def test_groq_size_guard_without_chunking(self):
        email_text = "Detail sentence. " * 600
        with mock.patch.object(app_module, "GROQ_API_KEY", "test-key"), \
                mock.patch.object(app_module, "GROQ_MAX_INPUT_TOKENS", 1000):
            with self.assertRaises(app_module.ProviderSizeError):
                app_module._analyze_with_groq(email_text, allow_chunking=False)

    def test_groq_missing_key_raises_config_error(self):
        with mock.patch.object(app_module, "GROQ_API_KEY", ""):
            with self.assertRaises(app_module.ProviderConfigError):
                app_module._analyze_with_groq("Hello", allow_chunking=False)

    def test_ollama_chunked_pipeline_without_network(self):
        email_text = "Detail sentence. " * 800
        expected_chunks = app_module._split_email(email_text, 1320 * 4)
        self.assertGreaterEqual(len(expected_chunks), 2)
        with mock.patch.object(app_module, "OLLAMA_NUM_CTX", 3000), \
                mock.patch.object(app_module, "_ollama_notes_call", return_value="part notes") as notes_mock, \
                mock.patch.object(
                    app_module, "_ollama_final_call", return_value=dict(VALID_RESULT)
                ) as final_mock:
            result = app_module._analyze_with_ollama(email_text)
        self.assertEqual(notes_mock.call_count, len(expected_chunks))
        self.assertEqual(final_mock.call_count, 1)
        self.assertEqual(result, VALID_RESULT)

    def test_ollama_input_size_cap(self):
        with mock.patch.object(app_module, "OLLAMA_MAX_INPUT_CHARS", 10):
            with self.assertRaises(app_module.ProviderSizeError):
                app_module._analyze_with_ollama("x" * 11)


class FrontendContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(
            os.path.join(PROJECT_ROOT, "static", "js", "script.js"), encoding="utf-8"
        ) as handle:
            cls.script_js = handle.read()
        with open(
            os.path.join(PROJECT_ROOT, "templates", "index.html"), encoding="utf-8"
        ) as handle:
            cls.index_html = handle.read()

    def test_script_js_uses_response_contract(self):
        for needle in (
            'smartmailFetch("/analyze"',
            "data.category",
            "data.summary",
            "data.suggested_reply",
            "data.demo",
            "data.provider",
            "data.mode",
            '"aiProviderMode"',
        ):
            self.assertIn(needle, self.script_js)

    def test_index_html_has_provider_options_and_controls(self):
        for needle in (
            'value="auto"',
            'value="groq"',
            'value="ollama"',
            'id="emailInput"',
            'id="providerSelect"',
            'id="analyzeBtn"',
            'id="clearBtn"',
            'id="results"',
            'id="categoryText"',
            'id="summaryText"',
            'id="replyText"',
            'id="inputError"',
        ):
            self.assertIn(needle, self.index_html)


class ImportSafetyTests(unittest.TestCase):
    def test_warmup_thread_was_intercepted_at_import(self):
        self.assertTrue(callable(threading.Thread))
        if _thread_patch.called:
            self.assertTrue(_thread_patch.return_value.start.called)


if __name__ == "__main__":
    unittest.main()
