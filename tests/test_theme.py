import os
import sys
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def read_file(*parts):
    with open(os.path.join(PROJECT_ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


class ThemePersistenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.init_js = read_file("static", "js", "theme-init.js")
        cls.theme_js = read_file("static", "js", "theme.js")
        cls.theme_css = read_file("static", "css", "theme.css")

    def test_theme_key_is_shared(self):
        self.assertIn('"smartmail-theme"', self.init_js)
        self.assertIn('"smartmail-theme"', self.theme_js)

    def test_theme_is_applied_before_paint(self):
        self.assertIn('document.documentElement.setAttribute("data-theme", theme)', self.init_js)
        self.assertNotIn("DOMContentLoaded", self.init_js)
        self.assertNotIn("defer", self.init_js)

    def test_light_is_the_default_and_dark_is_explicit(self):
        self.assertIn(':root {\n  color-scheme: light;', self.theme_css)
        self.assertIn('html[data-theme="dark"]', self.theme_css)
        self.assertIn('return root.getAttribute("data-theme") === "dark" ? "dark" : "light";', self.theme_js)

    def test_storage_failures_fall_back_to_light(self):
        self.assertIn("catch (error)", self.init_js)
        self.assertIn('theme = "light"', self.init_js)
        self.assertIn("catch (error)", self.theme_js)

    def test_shared_tokens_are_present(self):
        for token in (
            "--bg-primary:",
            "--bg-secondary:",
            "--bg-tertiary:",
            "--text-primary:",
            "--text-secondary:",
            "--border-color:",
            "--card-background:",
            "--input-background:",
            "--button-background:",
        ):
            self.assertIn(token, self.theme_css)

    def test_theme_toggle_is_wired(self):
        toggle = read_file("templates", "_theme_toggle.html")
        self.assertIn('id="themeToggle"', toggle)
        self.assertIn('aria-label="Switch to dark mode"', toggle)
        self.assertIn('theme-icon-sun', toggle)
        self.assertIn('theme-icon-moon', toggle)
        self.assertIn('addEventListener("click"', self.theme_js)
        self.assertIn('localStorage.setItem', self.theme_js)


class ThemeTemplateTests(unittest.TestCase):
    def test_assistant_and_landing_apply_theme_synchronously(self):
        for path in ("templates/index.html", "templates/landing.html"):
            content = read_file(*path.split("/"))
            self.assertIn("js/theme-init.js", content)
            self.assertIn("css/theme.css", content)
            self.assertIn('_theme_toggle.html', content)
            self.assertLess(
                content.index("js/theme-init.js"),
                content.index("css/"),
            )
            self.assertIn("js/theme.js", content)

    def test_auth_pages_share_theme(self):
        base = read_file("templates", "_auth_base.html")
        self.assertIn("js/theme-init.js", base)
        self.assertIn("css/theme.css", base)
        self.assertIn('_theme_toggle.html', base)
        self.assertIn("js/theme.js", base)

    def test_both_surfaces_use_shared_tokens(self):
        assistant = read_file("static", "css", "style.css")
        landing = read_file("static", "css", "landing.css")
        for content in (assistant, landing):
            self.assertIn("var(--bg-primary)", content)
            self.assertIn("var(--text-primary)", content)
            self.assertIn("var(--card-background)", content)


if __name__ == "__main__":
    unittest.main()
