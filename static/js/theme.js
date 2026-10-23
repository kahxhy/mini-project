(function () {
  var STORAGE_KEY = "smartmail-theme";
  var root = document.documentElement;
  var toggle = document.getElementById("themeToggle");

  function currentTheme() {
    return root.getAttribute("data-theme") === "light" ? "light" : "dark";
  }

  function updateToggle(theme) {
    if (!toggle) {
      return;
    }
    var nextTheme = theme === "light" ? "dark" : "light";
    toggle.setAttribute("aria-label", "Switch to " + nextTheme + " mode");
    toggle.setAttribute("title", "Switch to " + nextTheme + " mode");
    toggle.setAttribute("aria-pressed", theme === "light" ? "true" : "false");
  }

  function applyTheme(theme) {
    root.setAttribute("data-theme", theme);
    updateToggle(theme);
    try {
      window.localStorage.setItem(STORAGE_KEY, theme);
    } catch (error) {
      /* The theme still applies when storage is unavailable. */
    }
  }

  if (toggle) {
    updateToggle(currentTheme());
    toggle.addEventListener("click", function () {
      applyTheme(currentTheme() === "light" ? "dark" : "light");
    });
  }
})();
