(function () {
  var theme = "dark";
  try {
    var stored = window.localStorage.getItem("smartmail-theme");
    if (stored === "light" || stored === "dark") {
      theme = stored;
    }
  } catch (error) {
    theme = "dark";
  }
  document.documentElement.setAttribute("data-theme", theme);
})();
