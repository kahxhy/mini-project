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
const emailEmptyState = document.getElementById("emailEmptyState");
const meetingCard = document.getElementById("meetingCard");
const meetingStatus = document.getElementById("meetingStatus");
const meetingDetails = document.getElementById("meetingDetails");
const meetingConflicts = document.getElementById("meetingConflicts");
const meetingConflictList = document.getElementById("meetingConflictList");
const meetingAlternatives = document.getElementById("meetingAlternatives");
const meetingSuggestionList = document.getElementById("meetingSuggestionList");
const meetingDisclaimer = document.getElementById("meetingDisclaimer");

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

const MEETING_EVENT_STATUS_LABELS = {
  confirmed: "Confirmed",
  tentative: "Tentative",
  cancelled: "Cancelled"
};

function currentUtcOffsetMinutes() {
  let stored = NaN;
  try {
    stored = parseInt(localStorage.getItem("calendarUtcOffsetMinutes"), 10);
  } catch (error) {
    stored = NaN;
  }
  return Number.isNaN(stored) ? 330 : stored;
}

function offsetLabel(minutes) {
  const sign = minutes < 0 ? "-" : "+";
  const absolute = Math.abs(minutes);
  const hours = String(Math.floor(absolute / 60)).padStart(2, "0");
  const mins = String(absolute % 60).padStart(2, "0");
  return `UTC${sign}${hours}:${mins}`;
}

function addMeetingDetail(text) {
  const line = document.createElement("p");
  line.className = "meeting-detail-line";
  line.textContent = text;
  meetingDetails.appendChild(line);
}

function resetMeetingCard() {
  if (!meetingCard) {
    return;
  }
  meetingCard.hidden = true;
  meetingStatus.className = "badge badge-plain";
  meetingStatus.textContent = "Not checked";
  meetingDetails.textContent = "";
  meetingConflictList.textContent = "";
  meetingSuggestionList.textContent = "";
  meetingConflicts.hidden = true;
  meetingAlternatives.hidden = true;
  meetingDisclaimer.hidden = true;
  meetingDisclaimer.textContent = "";
}

function renderMeetingCard(meeting) {
  if (!meetingCard || !meeting) {
    return;
  }

  resetMeetingCard();
  meetingCard.hidden = false;

  if (meeting.status === "not_detected") {
    meetingStatus.className = "badge badge-plain";
    meetingStatus.textContent = "No meeting request";
    addMeetingDetail("No meeting request with an explicit date and time was detected in this email.");
    return;
  }

  if (meeting.status === "unverified") {
    meetingStatus.className = "badge badge-tentative";
    meetingStatus.textContent = "Not checked";
    addMeetingDetail(
      "A meeting request was detected, but it could not be verified: " +
      (meeting.reason || "the date, time, or duration is not explicit.")
    );
    const partial = meeting.partial || {};
    const parts = [];
    if (partial.date) {
      parts.push(`date: ${partial.date}`);
    }
    if (partial.time) {
      parts.push(`time: ${partial.time}`);
    }
    if (partial.duration_minutes) {
      parts.push(`duration: ${partial.duration_minutes} minutes`);
    }
    if (parts.length) {
      addMeetingDetail(`Detected so far - ${parts.join(", ")}.`);
    }
    addMeetingDetail("The calendar was not checked for this request.");
    return;
  }

  if (meeting.status === "check_failed") {
    meetingStatus.className = "badge badge-other";
    meetingStatus.textContent = "Check failed";
    addMeetingDetail(
      "Meeting request detected, but the SmartMail calendar could not be checked: " +
      (meeting.reason || "unexpected error.")
    );
    return;
  }

  const requested = meeting.requested || {};
  const offsetMinutes = typeof meeting.utc_offset_minutes === "number"
    ? meeting.utc_offset_minutes
    : 330;

  if (meeting.has_conflicts) {
    meetingStatus.className = "badge badge-cancelled";
    meetingStatus.textContent = "Conflict found";
    addMeetingDetail("The requested time conflicts with an event in the SmartMail calendar.");
  } else {
    meetingStatus.className = "badge badge-confirmed";
    meetingStatus.textContent = "No conflict found";
    addMeetingDetail("No conflicting events were found in the SmartMail calendar database.");
  }

  if (requested.display) {
    addMeetingDetail(`Requested: ${requested.display} (${requested.duration_minutes} minutes)`);
  }
  addMeetingDetail(`Interpreted timezone: ${offsetLabel(offsetMinutes)} (fixed offset)`);

  if (meeting.has_conflicts && meeting.conflicts && meeting.conflicts.length) {
    meeting.conflicts.forEach(function (conflict) {
      const item = document.createElement("li");
      item.className = "conflict-item";
      const title = document.createElement("strong");
      title.textContent = conflict.title || "(untitled)";
      const when = document.createElement("span");
      when.textContent =
        `${conflict.display} (${MEETING_EVENT_STATUS_LABELS[conflict.status] || conflict.status || ""})`;
      item.appendChild(title);
      item.appendChild(when);
      meetingConflictList.appendChild(item);
    });
    meetingConflicts.hidden = false;
  }

  const suggestions = meeting.suggestions || [];
  if (suggestions.length) {
    suggestions.forEach(function (suggestion) {
      const card = document.createElement("div");
      card.className = "suggestion-card";
      const info = document.createElement("div");
      info.className = "suggestion-info";
      const when = document.createElement("span");
      when.className = "suggestion-time";
      when.textContent = suggestion.display;
      const badge = document.createElement("span");
      badge.className = "badge " + (suggestion.rank === 1 ? "badge-teal" : "badge-plain");
      badge.textContent = suggestion.rank === 1 ? "Best Fit" : "Open";
      info.appendChild(when);
      info.appendChild(badge);
      const useButton = document.createElement("button");
      useButton.type = "button";
      useButton.className = "btn btn-primary btn-small";
      useButton.textContent = "Use This Time";
      useButton.setAttribute("data-use-start", suggestion.start_utc);
      useButton.setAttribute("data-use-end", suggestion.end_utc);
      card.appendChild(info);
      card.appendChild(useButton);
      meetingSuggestionList.appendChild(card);
    });
    meetingAlternatives.hidden = false;
  }

  if (meeting.disclaimer) {
    meetingDisclaimer.textContent = meeting.disclaimer;
    meetingDisclaimer.hidden = false;
  }
}

function resetResults() {
  results.hidden = true;
  if (emailEmptyState) {
    emailEmptyState.hidden = false;
  }
  categoryText.textContent = "\u2014";
  summaryText.textContent = "\u2014";
  replyText.value = "";
  resetMeetingCard();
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
    const response = await window.smartmailFetch("/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        email: email,
        provider: providerSelect.value,
        utc_offset_minutes: currentUtcOffsetMinutes()
      })
    });

    const data = await response.json();

    if (!response.ok) {
      showError(data.error || "Something went wrong. Please try again.");
      return;
    }

    categoryText.textContent = data.category;
    summaryText.textContent = data.summary;
    replyText.value = data.suggested_reply;
    renderMeetingCard(data.meeting);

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
    if (emailEmptyState) {
      emailEmptyState.hidden = true;
    }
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

meetingSuggestionList.addEventListener("click", function (clickEvent) {
  const button = clickEvent.target.closest("button[data-use-start]");
  if (!button) {
    return;
  }
  document.dispatchEvent(new CustomEvent("smartmail:use-time", {
    detail: {
      start_utc: button.getAttribute("data-use-start"),
      end_utc: button.getAttribute("data-use-end"),
      note: "Selected from the email meeting card - review the details and press Save Event to book it."
    }
  }));
});

analyzeBtn.addEventListener("click", analyzeEmail);
clearBtn.addEventListener("click", clearAll);
