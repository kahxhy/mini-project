(function () {
  "use strict";

  var toggles = document.querySelectorAll("[data-password-toggle]");

  Array.prototype.forEach.call(toggles, function (toggle) {
    var targetId = toggle.getAttribute("aria-controls");
    var input = targetId ? document.getElementById(targetId) : null;

    if (!input) {
      return;
    }

    var fieldLabel = toggle.getAttribute("data-password-label") || "password";

    function setVisible(visible) {
      input.type = visible ? "text" : "password";
      toggle.setAttribute("aria-pressed", visible ? "true" : "false");
      toggle.setAttribute(
        "aria-label",
        (visible ? "Hide " : "Show ") + fieldLabel
      );
      toggle.setAttribute("title", (visible ? "Hide " : "Show ") + fieldLabel);
    }

    toggle.addEventListener("click", function () {
      setVisible(input.type === "password");
    });

    setVisible(false);
  });
})();
