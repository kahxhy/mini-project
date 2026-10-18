const emailInput = document.getElementById("emailInput");
const analyzeBtn = document.getElementById("analyzeBtn");
const clearBtn = document.getElementById("clearBtn");
const inputError = document.getElementById("inputError");
const results = document.getElementById("results");
const categoryText = document.getElementById("categoryText");
const summaryText = document.getElementById("summaryText");
const replyText = document.getElementById("replyText");
const demoBanner = document.querySelector(".demo-banner");
const defaultBannerText = demoBanner.textContent;
const providerSelect = document.getElementById("providerSelect");

const MODE_LABELS = {
  auto: "Automatic",
  groq: "Groq",
  ollama: "Ollama (Local)"
};
const PROVIDER_LABELS = {
  groq: "Groq",
  ollama: "Ollama (Local)"
};
const PROVIDER_STORAGE_KEY = "aiProviderMode";

const savedProvider = localStorage.getItem(PROVIDER_STORAGE_KEY);
if (savedProvider && providerSelect.querySelector(`option[value="${savedProvider}"]`)) {
  providerSelect.value = savedProvider;
}

providerSelect.addEventListener("change", function () {
  localStorage.setItem(PROVIDER_STORAGE_KEY, providerSelect.value);
});

function showError(message) {
  inputError.textContent = message;
  inputError.hidden = false;
}

function hideError() {
  inputError.textContent = "";
  inputError.hidden = true;
}

function resetResults() {
  results.hidden = true;
  categoryText.textContent = "\u2014";
  summaryText.textContent = "\u2014";
  replyText.value = "";
}

async function analyzeEmail() {
  const email = emailInput.value.trim();

  if (email === "") {
    showError("Please paste an email before analyzing.");
    emailInput.focus();
    return;
  }

  hideError();
  analyzeBtn.disabled = true;
  analyzeBtn.textContent = "Analyzing...";

  try {
    const response = await fetch("/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email: email, provider: providerSelect.value })
    });

    const data = await response.json();

    if (!response.ok) {
      showError(data.error || "Something went wrong. Please try again.");
      return;
    }

    categoryText.textContent = data.category;
    summaryText.textContent = data.summary;
    replyText.value = data.suggested_reply;

    const modeLabel = MODE_LABELS[data.mode] || data.mode;
    const providerLabel = PROVIDER_LABELS[data.provider] || "Unknown";

    if (data.demo) {
      demoBanner.textContent =
        `Mode: ${modeLabel} | Answered by: Demo - ` +
        (data.note || "AI unavailable, showing demo results.");
    } else {
      demoBanner.textContent = `Mode: ${modeLabel} | Answered by: ${providerLabel}`;
    }

    results.hidden = false;
  } catch (error) {
    showError("Could not reach the server. Is the Flask app running?");
  } finally {
    analyzeBtn.disabled = false;
    analyzeBtn.textContent = "Analyze Email";
  }
}

function clearAll() {
  emailInput.value = "";
  hideError();
  resetResults();
  demoBanner.textContent = defaultBannerText;
  emailInput.focus();
}

analyzeBtn.addEventListener("click", analyzeEmail);
clearBtn.addEventListener("click", clearAll);
