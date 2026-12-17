import os
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read_file(*parts):
    with open(os.path.join(PROJECT_ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


class PasswordToggleTemplateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.macro = read_file("templates", "_password_toggle.html")
        cls.login = read_file("templates", "login.html")
        cls.register = read_file("templates", "register.html")
        cls.base = read_file("templates", "_auth_base.html")

    def test_macro_renders_an_accessible_toggle_button(self):
        for needle in (
            "{% macro password_toggle(target, label)",
            'type="button"',
            "data-password-toggle",
            'data-password-label="{{ label }}"',
            'aria-controls="{{ target }}"',
            'aria-label="Show {{ label }}"',
            'aria-pressed="false"',
            'title="Show {{ label }}"',
            "password-icon-show",
            "password-icon-hide",
        ):
            self.assertIn(needle, self.macro)

    def test_each_password_field_gets_a_toggle(self):
        self.assertIn(
            '{{ password_toggle("password", "password") }}', self.login
        )
        self.assertIn(
            '{{ password_toggle("password", "password") }}', self.register
        )
        self.assertIn(
            '{{ password_toggle("confirm_password", "confirm password") }}',
            self.register,
        )
        self.assertEqual(self.login.count("password_toggle("), 1)
        self.assertEqual(self.register.count("password_toggle("), 2)

    def test_auth_base_loads_the_password_toggle_script(self):
        self.assertIn("js/password-toggle.js", self.base)


class PasswordToggleScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = read_file("static", "js", "password-toggle.js")

    def test_uses_aria_controls_and_starts_hidden(self):
        for needle in (
            'document.querySelectorAll("[data-password-toggle]")',
            'toggle.getAttribute("aria-controls")',
            "document.getElementById(targetId)",
            "setVisible(false)",
        ):
            self.assertIn(needle, self.js)

    def test_click_flips_between_text_and_password(self):
        for needle in (
            'toggle.addEventListener("click"',
            "setVisible(input.type === \"password\")",
            'input.type = visible ? "text" : "password"',
        ):
            self.assertIn(needle, self.js)

    def test_click_updates_accessible_label_and_pressed_state(self):
        for needle in (
            'toggle.setAttribute("aria-pressed", visible ? "true" : "false")',
            '"aria-label"',
            '(visible ? "Hide " : "Show ") + fieldLabel',
            'toggle.setAttribute("title", (visible ? "Hide " : "Show ") + fieldLabel)',
        ):
            self.assertIn(needle, self.js)

    def test_toggle_does_not_mutate_or_submit_the_password(self):
        for forbidden in (".value", ".submit(", "requestSubmit", "localStorage"):
            self.assertNotIn(forbidden, self.js)


class PasswordToggleStyleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.css = read_file("static", "css", "auth.css")

    def test_wrapper_and_button_use_shared_theme_tokens(self):
        for needle in (
            ".auth-password-control {",
            "position: relative;",
            ".auth-password-control input {",
            "padding-right: 48px;",
            ".password-toggle {",
            "position: absolute;",
            "color: var(--text-secondary);",
            "color: var(--text-primary);",
            "background: color-mix(in srgb, var(--accent) 12%, transparent);",
        ):
            self.assertIn(needle, self.css)

    def test_toggle_has_focus_and_icon_states(self):
        for needle in (
            ".password-toggle:hover",
            ".password-toggle:focus-visible",
            "outline: 2px solid var(--accent-strong);",
            '.password-toggle[aria-pressed="true"] .password-icon-show',
            '.password-toggle[aria-pressed="true"] .password-icon-hide',
        ):
            self.assertIn(needle, self.css)

    def test_toggle_respects_reduced_motion(self):
        self.assertIn("@media (prefers-reduced-motion: reduce)", self.css)
        self.assertIn("transition: none;", self.css)


if __name__ == "__main__":
    unittest.main()
