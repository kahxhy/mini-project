(function () {
  var theme = "light";
  try {
    var stored = window.localStorage.getItem("smartmail-theme");
    if (stored === "light" || stored === "dark") {
      theme = stored;
    }
  } catch (error) {
    theme = "light";
  }
  document.documentElement.setAttribute("data-theme", theme);
})();
