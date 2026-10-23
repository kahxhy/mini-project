(function () {
  var meta = document.querySelector('meta[name="csrf-token"]');
  var token = meta ? meta.getAttribute("content") : "";

  window.SmartMail = window.SmartMail || {};
  window.SmartMail.csrfToken = token;

  window.smartmailFetch = function (url, options) {
    var requestOptions = Object.assign({}, options || {});
    var method = (requestOptions.method || "GET").toUpperCase();
    var headers = Object.assign({}, requestOptions.headers || {});

    if (method !== "GET" && method !== "HEAD" && method !== "OPTIONS") {
      headers["X-CSRF-Token"] = token;
    }
    requestOptions.headers = headers;
    requestOptions.credentials = "same-origin";
    return window.fetch(url, requestOptions);
  };
})();
