/*
 * Stage 4 frontend behaviour: sidebar sections, calendar management, and the
 * availability checker. Loaded after script.js, which keeps the original
 * email-analyze flow untouched. Wrapped in an IIFE so nothing leaks into the
 * global scope shared with script.js.
 */
(function () {
  "use strict";

  function $(id) {
    return document.getElementById(id);
  }

  /* Fixed UTC offsets in minutes (no DST handling - the UI states this). */
  var TIMEZONE_OFFSETS = {
    "330": 330,
    "0": 0,
    "-300": -300,
    "-480": -480
  };

  var TIMEZONE_LABELS = {
    "330": "Active Timezone: IST (UTC+05:30)",
    "0": "Active Timezone: UTC (UTC+00:00)",
    "-300": "Active Timezone: EST (UTC-05:00)",
    "-480": "Active Timezone: PST (UTC-08:00)"
  };

  var TIMEZONE_STORAGE_KEY = "calendarUtcOffsetMinutes";

  var TYPE_LABELS = {
    class: "Class",
    meeting: "Meeting",
    exam: "Exam",
    appointment: "Appointment",
    personal: "Personal",
    other: "Other"
  };

  var STATUS_LABELS = {
    confirmed: "Confirmed",
    tentative: "Tentative",
    cancelled: "Cancelled"
  };

  var EVENTS_RANGE_START = "2000-01-01T00:00:00Z";
  var EVENTS_RANGE_END = "2100-01-01T00:00:00Z";

  var OVERNIGHT_SLOT_MESSAGE =
    "This slot would cross midnight (the end time falls on the next day). Please choose an earlier start time or a shorter duration.";

  var AVAILABILITY_DISCLAIMER =
    "Availability checks only consider events stored in this application's database, not external calendars.";

  var calendarEvents = [];
  var toastTimer = null;

  /* ------------------------------------------------------------------ */
  /* Timezone helpers (pure fixed-offset arithmetic on canonical UTC)    */
  /* ------------------------------------------------------------------ */

  function pad2(value) {
    return (value < 10 ? "0" : "") + value;
  }

  function parseUtcMs(utcStr) {
    var match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})Z$/.exec(utcStr || "");
    if (!match) {
      return null;
    }
    return Date.UTC(
      Number(match[1]),
      Number(match[2]) - 1,
      Number(match[3]),
      Number(match[4]),
      Number(match[5]),
      Number(match[6])
    );
  }

  function msToUtcString(ms) {
    return new Date(ms).toISOString().replace(".000Z", "Z");
  }

  function toUtcString(dateStr, timeStr, offsetMinutes) {
    var dateMatch = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dateStr || "");
    var timeMatch = /^(\d{2}):(\d{2})$/.exec(timeStr || "");
    if (!dateMatch || !timeMatch) {
      return null;
    }
    var ms = Date.UTC(
      Number(dateMatch[1]),
      Number(dateMatch[2]) - 1,
      Number(dateMatch[3]),
      Number(timeMatch[1]),
      Number(timeMatch[2])
    ) - offsetMinutes * 60000;
    return msToUtcString(ms);
  }

  function utcToLocalParts(utcStr, offsetMinutes) {
    var ms = parseUtcMs(utcStr);
    if (ms === null) {
      return null;
    }
    var shifted = new Date(ms + offsetMinutes * 60000);
    return {
      date:
        shifted.getUTCFullYear() +
        "-" +
        pad2(shifted.getUTCMonth() + 1) +
        "-" +
        pad2(shifted.getUTCDate()),
      time: pad2(shifted.getUTCHours()) + ":" + pad2(shifted.getUTCMinutes())
    };
  }

  function addMinutesUtc(utcStr, minutes) {
    var ms = parseUtcMs(utcStr);
    if (ms === null) {
      return null;
    }
    return msToUtcString(ms + minutes * 60000);
  }

  function formatDateDisplay(dateStr) {
    var match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dateStr || "");
    if (!match) {
      return dateStr || "";
    }
    var date = new Date(
      Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]))
    );
    return date.toLocaleDateString("en-US", {
      month: "short",
      day: "numeric",
      year: "numeric",
      timeZone: "UTC"
    });
  }

  function currentOffset() {
    var value = $("timezoneSelect").value;
    return Object.prototype.hasOwnProperty.call(TIMEZONE_OFFSETS, value)
      ? TIMEZONE_OFFSETS[value]
      : 0;
  }

  function describeRange(startUtc, endUtc, offsetMinutes) {
    var start = utcToLocalParts(startUtc, offsetMinutes);
    var end = utcToLocalParts(endUtc, offsetMinutes);
    if (!start || !end) {
      return "";
    }
    return formatDateDisplay(start.date) + ", " + start.time + " - " + end.time;
  }

  function crossesMidnight(startUtc, endUtc, offsetMinutes) {
    var start = utcToLocalParts(startUtc, offsetMinutes);
    var end = utcToLocalParts(endUtc, offsetMinutes);
    if (!start || !end) {
      return false;
    }
    return start.date !== end.date;
  }

  function readStoredTimezoneOffset() {
    try {
      return window.localStorage.getItem(TIMEZONE_STORAGE_KEY);
    } catch (error) {
      return null;
    }
  }

  function storeTimezoneOffset(value) {
    try {
      window.localStorage.setItem(TIMEZONE_STORAGE_KEY, value);
    } catch (error) {
      return;
    }
  }

  function syncTimezoneLabel() {
    var select = $("timezoneSelect");
    $("availTimezoneLabel").textContent =
      TIMEZONE_LABELS[select.value] || TIMEZONE_LABELS["0"];
  }

  /* ------------------------------------------------------------------ */
  /* Toast                                                               */
  /* ------------------------------------------------------------------ */

  function showToast(message) {
    var toast = $("toast");
    $("toastMsg").textContent = message;
    toast.hidden = false;
    window.requestAnimationFrame(function () {
      toast.classList.add("toast-visible");
    });
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(function () {
      toast.classList.remove("toast-visible");
      window.setTimeout(function () {
        toast.hidden = true;
      }, 250);
    }, 3000);
  }

  /* ------------------------------------------------------------------ */
  /* Sidebar panels                                                      */
  /* ------------------------------------------------------------------ */

  var PANELS = {
    email: { nav: "navEmail", panel: "panelEmail", title: "Email Assistant" },
    calendar: {
      nav: "navCalendar",
      panel: "panelCalendar",
      title: "Calendar Management"
    },
    availability: {
      nav: "navAvailability",
      panel: "panelAvailability",
      title: "Availability Checker"
    }
  };

  function showPanel(name) {
    Object.keys(PANELS).forEach(function (key) {
      var config = PANELS[key];
      $(config.panel).hidden = key !== name;
      $(config.nav).classList.toggle("active", key === name);
    });
    $("pageTitle").textContent = PANELS[name].title;
    if (name === "calendar") {
      refreshCalendar();
    }
  }

  /* ------------------------------------------------------------------ */
  /* Email extras (char counter, sample snippets, copy reply)            */
  /* ------------------------------------------------------------------ */

  var SAMPLES = {
    meeting:
      "Hi team,\n\nI'd like to schedule a 45-minute sync sometime next week to review our Q3 strategic alignments, resource allocations, and upcoming headcount requirements.\n\nPlease let me know what days work best for everyone.\n\nBest,\nSarah Jenkins",
    urgent:
      "URGENT: We are seeing a spike in API Gateway timeouts across the eu-west-1 region starting 14:15 UTC. Error rates are currently at 4.2% and affecting checkout flows.\n\nNeed immediate investigation from the platform reliability team.\n\nAlert Bot #prod-mon"
  };

  function initEmailExtras() {
    var input = $("emailInput");
    var counter = $("charCount");

    function updateCount() {
      counter.textContent = input.value.length + " chars";
    }

    input.addEventListener("input", updateCount);
    updateCount();

    $("clearBtn").addEventListener("click", function () {
      updateCount();
    });

    Array.prototype.forEach.call(
      document.querySelectorAll("[data-sample]"),
      function (button) {
        button.addEventListener("click", function () {
          var text = SAMPLES[button.getAttribute("data-sample")];
          if (!text) {
            return;
          }
          input.value = text;
          updateCount();
        });
      }
    );

    var copyBtn = $("copyReplyBtn");
    copyBtn.addEventListener("click", function () {
      var reply = $("replyText");

      function markCopyResult(label) {
        copyBtn.textContent = label;
        window.setTimeout(function () {
          copyBtn.textContent = "Copy Reply";
        }, 2000);
      }

      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(reply.value).then(
          function () {
            markCopyResult("Copied!");
          },
          function () {
            markCopyResult("Copy failed");
          }
        );
      } else {
        reply.select();
        try {
          document.execCommand("copy");
          markCopyResult("Copied!");
        } catch (error) {
          markCopyResult("Copy failed");
        }
      }
    });
  }

  /* ------------------------------------------------------------------ */
  /* Calendar                                                            */
  /* ------------------------------------------------------------------ */

  function refreshCalendar() {
    var query =
      "?start_utc=" +
      encodeURIComponent(EVENTS_RANGE_START) +
      "&end_utc=" +
      encodeURIComponent(EVENTS_RANGE_END);
    return window.smartmailFetch("/api/calendar/events" + query)
      .then(function (response) {
        return response
          .json()
          .catch(function () {
            return {};
          })
          .then(function (data) {
            if (!response.ok) {
              throw new Error(data.error || "Could not load events.");
            }
            calendarEvents = data.events || [];
            renderCalendar();
          });
      })
      .catch(function (error) {
        showToast(
          error.message || "Could not reach the server. Is the Flask app running?"
        );
      });
  }

  function applyFilters() {
    var search = $("filterSearch").value.trim().toLowerCase();
    var dateFilter = $("filterDate").value;
    var typeFilter = $("filterType").value;
    var statusFilter = $("filterStatus").value;
    var offset = currentOffset();

    return calendarEvents.filter(function (event) {
      var localStart = utcToLocalParts(event.start_utc, offset);
      var haystack = [event.title, event.location, event.description]
        .join(" ")
        .toLowerCase();
      if (search && haystack.indexOf(search) === -1) {
        return false;
      }
      if (dateFilter && (!localStart || localStart.date !== dateFilter)) {
        return false;
      }
      if (typeFilter && event.event_type !== typeFilter) {
        return false;
      }
      if (statusFilter && event.status !== statusFilter) {
        return false;
      }
      return true;
    });
  }

  function renderCalendar() {
    var tbody = $("eventTableBody");
    var emptyState = $("calendarEmptyState");
    var offset = currentOffset();
    var visible = applyFilters();

    tbody.textContent = "";
    $("eventCountLabel").textContent =
      "Showing " + visible.length + " of " + calendarEvents.length + " events";

    if (visible.length === 0) {
      emptyState.hidden = false;
      return;
    }
    emptyState.hidden = true;

    visible.forEach(function (event) {
      var start = utcToLocalParts(event.start_utc, offset);
      var end = utcToLocalParts(event.end_utc, offset);

      var row = document.createElement("tr");

      var titleCell = document.createElement("td");
      var title = document.createElement("div");
      title.className = "row-title";
      title.textContent = event.title || "(untitled)";
      var subtitle = document.createElement("div");
      subtitle.className = "row-sub";
      subtitle.textContent = event.description || "";
      titleCell.appendChild(title);
      titleCell.appendChild(subtitle);

      var whenCell = document.createElement("td");
      var whenDate = document.createElement("div");
      whenDate.textContent = start ? formatDateDisplay(start.date) : "";
      var whenTime = document.createElement("div");
      whenTime.className = "row-sub";
      whenTime.textContent = start && end ? start.time + " - " + end.time : "";
      whenCell.appendChild(whenDate);
      whenCell.appendChild(whenTime);

      var typeCell = document.createElement("td");
      var typeChip = document.createElement("span");
      typeChip.className = "chip";
      typeChip.textContent = TYPE_LABELS[event.event_type] || event.event_type || "-";
      typeCell.appendChild(typeChip);

      var statusCell = document.createElement("td");
      var statusBadge = document.createElement("span");
      statusBadge.className = "badge badge-" + (event.status || "other");
      statusBadge.textContent = STATUS_LABELS[event.status] || event.status || "-";
      statusCell.appendChild(statusBadge);

      var locationCell = document.createElement("td");
      locationCell.className = "row-location";
      locationCell.textContent = event.location || "-";

      var actionsCell = document.createElement("td");
      actionsCell.className = "td-right";
      var actions = document.createElement("span");
      actions.className = "row-actions";

      var editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "btn btn-chip";
      editBtn.textContent = "Edit";
      editBtn.setAttribute("data-action", "edit");
      editBtn.setAttribute("data-id", String(event.id));

      var deleteBtn = document.createElement("button");
      deleteBtn.type = "button";
      deleteBtn.className = "btn btn-chip btn-chip-danger";
      deleteBtn.textContent = "Delete";
      deleteBtn.setAttribute("data-action", "delete");
      deleteBtn.setAttribute("data-id", String(event.id));

      actions.appendChild(editBtn);
      actions.appendChild(deleteBtn);
      actionsCell.appendChild(actions);

      row.appendChild(titleCell);
      row.appendChild(whenCell);
      row.appendChild(typeCell);
      row.appendChild(statusCell);
      row.appendChild(locationCell);
      row.appendChild(actionsCell);
      tbody.appendChild(row);
    });
  }

  function eventToPrefill(event) {
    var offset = currentOffset();
    var start = utcToLocalParts(event.start_utc, offset);
    var end = utcToLocalParts(event.end_utc, offset);
    return {
      id: event.id,
      title: event.title,
      date: start ? start.date : "",
      start: start ? start.time : "",
      end: end ? end.time : "",
      event_type: event.event_type,
      status: event.status,
      location: event.location,
      description: event.description
    };
  }

  function updateUtcPreview() {
    var offset = currentOffset();
    var start = toUtcString($("formDate").value, $("formStart").value, offset);
    var end = toUtcString($("formDate").value, $("formEnd").value, offset);
    var preview = $("utcPreview");
    if (!start || !end) {
      preview.textContent = "";
      return;
    }
    preview.textContent = "Saved in UTC: " + start + " -> " + end;
  }

  function openEventModal(prefill) {
    prefill = prefill || {};
    var now = new Date();

    $("eventForm").reset();
    $("eventFormError").hidden = true;
    $("eventFormError").textContent = "";
    $("eventId").value = prefill.id ? String(prefill.id) : "";
    $("modalTitle").textContent = prefill.id ? "Edit Event" : "Add New Event";
    $("formTitle").value = prefill.title || "";
    $("formDate").value =
      prefill.date ||
      now.getFullYear() + "-" + pad2(now.getMonth() + 1) + "-" + pad2(now.getDate());
    $("formStart").value = prefill.start || "09:00";
    $("formEnd").value = prefill.end || "10:00";
    $("formType").value = prefill.event_type || "meeting";
    $("formStatus").value = prefill.status || "confirmed";
    $("formLocation").value = prefill.location || "";
    $("formDescription").value = prefill.description || "";

    updateUtcPreview();
    $("eventModal").hidden = false;
    $("formTitle").focus();
  }

  function closeEventModal() {
    $("eventModal").hidden = true;
  }

  function saveEvent(submitEvent) {
    submitEvent.preventDefault();

    var errorBox = $("eventFormError");
    errorBox.hidden = true;
    errorBox.textContent = "";

    var offset = currentOffset();
    var startUtc = toUtcString($("formDate").value, $("formStart").value, offset);
    var endUtc = toUtcString($("formDate").value, $("formEnd").value, offset);
    var eventId = $("eventId").value;

    if (!startUtc || !endUtc || !$("formTitle").value.trim()) {
      errorBox.textContent =
        "Please provide a title, date, start time, and end time.";
      errorBox.hidden = false;
      return;
    }

    var payload = {
      title: $("formTitle").value.trim(),
      start_utc: startUtc,
      end_utc: endUtc,
      event_type: $("formType").value,
      status: $("formStatus").value,
      location: $("formLocation").value.trim(),
      description: $("formDescription").value.trim()
    };

    var url = eventId
      ? "/api/calendar/events/" + encodeURIComponent(eventId)
      : "/api/calendar/events";
    var method = eventId ? "PUT" : "POST";
    var saveBtn = $("eventSaveBtn");
    saveBtn.disabled = true;

    window.smartmailFetch(url, {
      method: method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    })
      .then(function (response) {
        return response
          .json()
          .catch(function () {
            return {};
          })
          .then(function (data) {
            if (!response.ok) {
              throw new Error(data.error || "Could not save the event.");
            }
            return data;
          });
      })
      .then(function () {
        closeEventModal();
        showToast(
          eventId ? "Event updated successfully" : "Event added successfully"
        );
        return refreshCalendar();
      })
      .catch(function (error) {
        errorBox.textContent =
          error.message || "Could not reach the server. Is the Flask app running?";
        errorBox.hidden = false;
      })
      .then(function () {
        saveBtn.disabled = false;
      });
  }

  function deleteEvent(eventId) {
    if (!window.confirm("Are you sure you want to delete this event?")) {
      return;
    }
    window.smartmailFetch("/api/calendar/events/" + encodeURIComponent(eventId), {
      method: "DELETE"
    })
      .then(function (response) {
        return response
          .json()
          .catch(function () {
            return {};
          })
          .then(function (data) {
            if (!response.ok) {
              throw new Error(data.error || "Could not delete the event.");
            }
            return data;
          });
      })
      .then(function () {
        showToast("Event deleted");
        return refreshCalendar();
      })
      .catch(function (error) {
        showToast(
          error.message || "Could not reach the server. Is the Flask app running?"
        );
      });
  }

  function initCalendar() {
    var timezoneSelect = $("timezoneSelect");
    var storedOffset = readStoredTimezoneOffset();
    if (
      !storedOffset ||
      !Object.prototype.hasOwnProperty.call(TIMEZONE_OFFSETS, storedOffset)
    ) {
      storedOffset = "330";
    }
    timezoneSelect.value = storedOffset;
    syncTimezoneLabel();

    timezoneSelect.addEventListener("change", function () {
      storeTimezoneOffset(timezoneSelect.value);
      syncTimezoneLabel();
      renderCalendar();
      updateUtcPreview();
    });

    ["filterSearch", "filterDate", "filterType", "filterStatus"].forEach(
      function (id) {
        var field = $(id);
        field.addEventListener("input", renderCalendar);
        field.addEventListener("change", renderCalendar);
      }
    );

    $("filterResetBtn").addEventListener("click", function () {
      $("filterSearch").value = "";
      $("filterDate").value = "";
      $("filterType").value = "";
      $("filterStatus").value = "";
      renderCalendar();
    });

    $("addEventBtn").addEventListener("click", function () {
      openEventModal();
    });

    $("eventTableBody").addEventListener("click", function (clickEvent) {
      var button = clickEvent.target.closest("button[data-action]");
      if (!button) {
        return;
      }
      var eventId = button.getAttribute("data-id");
      var row = null;
      calendarEvents.forEach(function (item) {
        if (String(item.id) === eventId) {
          row = item;
        }
      });
      if (!row) {
        return;
      }
      if (button.getAttribute("data-action") === "edit") {
        openEventModal(eventToPrefill(row));
      } else {
        deleteEvent(eventId);
      }
    });

    $("eventForm").addEventListener("submit", saveEvent);
    $("modalCloseBtn").addEventListener("click", closeEventModal);
    $("modalCancelBtn").addEventListener("click", closeEventModal);
    $("eventModal").addEventListener("click", function (clickEvent) {
      if (clickEvent.target === $("eventModal")) {
        closeEventModal();
      }
    });
    document.addEventListener("keydown", function (keyEvent) {
      if (keyEvent.key === "Escape" && !$("eventModal").hidden) {
        closeEventModal();
      }
    });

    ["formDate", "formStart", "formEnd"].forEach(function (id) {
      var field = $(id);
      field.addEventListener("input", updateUtcPreview);
      field.addEventListener("change", updateUtcPreview);
    });
  }

  /* ------------------------------------------------------------------ */
  /* Availability Checker                                                */
  /* ------------------------------------------------------------------ */

  function showAvailabilityFormError(message) {
    var error = $("availFormError");
    error.textContent = message;
    error.hidden = false;
  }

  function clearAvailabilityFormError() {
    var error = $("availFormError");
    error.textContent = "";
    error.hidden = true;
  }

  function currentAvailabilityRequest() {
    var offset = currentOffset();
    var startUtc = toUtcString($("availDate").value, $("availTime").value, offset);
    var duration = Number($("availDuration").value) || 30;
    var endUtc = startUtc ? addMinutesUtc(startUtc, duration) : null;
    return { startUtc: startUtc, endUtc: endUtc, duration: duration, offset: offset };
  }

  function hideAvailabilityStates() {
    [
      "availStateEmpty",
      "availStateSuccess",
      "availStateConflict",
      "availStateAlternatives"
    ].forEach(function (id) {
      $(id).hidden = true;
    });
  }

  function resetAvailabilityView() {
    hideAvailabilityStates();
    $("availStateEmpty").hidden = false;
  }

  function showSuccessState(request) {
    hideAvailabilityStates();
    $("availSuccessDetail").textContent =
      "No conflicts found for " +
      describeRange(request.startUtc, request.endUtc, request.offset) +
      ".";
    $("availDisclaimer").textContent = AVAILABILITY_DISCLAIMER;
    $("availStateSuccess").hidden = false;
  }

  function showConflictState(conflicts) {
    hideAvailabilityStates();

    var list = $("availConflictList");
    list.textContent = "";
    var offset = currentOffset();

    conflicts.forEach(function (conflict) {
      var item = document.createElement("li");
      item.className = "conflict-item";

      var title = document.createElement("strong");
      title.textContent = conflict.title || "(untitled)";

      var when = document.createElement("span");
      when.textContent =
        describeRange(conflict.start_utc, conflict.end_utc, offset) +
        " (" +
        (STATUS_LABELS[conflict.status] || conflict.status || "") +
        ")";

      item.appendChild(title);
      item.appendChild(when);
      list.appendChild(item);
    });

    $("availConflictDisclaimer").textContent = AVAILABILITY_DISCLAIMER;
    $("availStateConflict").hidden = false;
  }

  function checkAvailability(submitEvent) {
    submitEvent.preventDefault();

    var request = currentAvailabilityRequest();
    if (!request.startUtc) {
      showToast("Please pick a requested date and start time.");
      return;
    }

    if (crossesMidnight(request.startUtc, request.endUtc, request.offset)) {
      showAvailabilityFormError(OVERNIGHT_SLOT_MESSAGE);
      return;
    }
    clearAvailabilityFormError();

    var button = $("checkAvailabilityBtn");
    button.disabled = true;

    window.smartmailFetch("/api/calendar/conflicts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        start_utc: request.startUtc,
        end_utc: request.endUtc
      })
    })
      .then(function (response) {
        return response
          .json()
          .catch(function () {
            return {};
          })
          .then(function (data) {
            if (!response.ok) {
              throw new Error(data.error || "Could not check availability.");
            }
            return data;
          });
      })
      .then(function (data) {
        if (data.has_conflicts) {
          showConflictState(data.conflicts || []);
        } else {
          showSuccessState(request);
        }
      })
      .catch(function (error) {
        showToast(
          error.message || "Could not reach the server. Is the Flask app running?"
        );
      })
      .then(function () {
        button.disabled = false;
      });
  }

  function loadSuggestions() {
    var request = currentAvailabilityRequest();
    if (!request.startUtc) {
      showToast("Please pick a requested date and start time.");
      return;
    }

    if (crossesMidnight(request.startUtc, request.endUtc, request.offset)) {
      showAvailabilityFormError(OVERNIGHT_SLOT_MESSAGE);
      return;
    }
    clearAvailabilityFormError();

    var rescanBtn = $("availRescanBtn");
    rescanBtn.disabled = true;

    window.smartmailFetch("/api/calendar/suggestions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        requested_start_utc: request.startUtc,
        duration_minutes: request.duration,
        utc_offset_minutes: request.offset,
        max_suggestions: 5
      })
    })
      .then(function (response) {
        return response
          .json()
          .catch(function () {
            return {};
          })
          .then(function (data) {
            if (!response.ok) {
              throw new Error(data.error || "Could not load alternative times.");
            }
            return data;
          });
      })
      .then(function (data) {
        showAlternativesState(data, request);
      })
      .catch(function (error) {
        showToast(
          error.message || "Could not reach the server. Is the Flask app running?"
        );
      })
      .then(function () {
        rescanBtn.disabled = false;
      });
  }

  function showAlternativesState(data, request) {
    hideAvailabilityStates();

    var suggestions = data.suggestions || [];
    var message = $("availSuggestionMessage");
    if (suggestions.length === 0) {
      message.textContent =
        data.message || "No free slots were found in the configured working hours.";
      message.hidden = false;
    } else {
      message.hidden = true;
    }

    var list = $("availSuggestionList");
    list.textContent = "";

    suggestions.forEach(function (suggestion) {
      var card = document.createElement("div");
      card.className = "suggestion-card";

      var info = document.createElement("span");
      info.className = "suggestion-info";

      var time = document.createElement("span");
      time.className = "suggestion-time";
      time.textContent = describeRange(
        suggestion.start_utc,
        suggestion.end_utc,
        request.offset
      );

      var badge = document.createElement("span");
      badge.className =
        "badge " + (suggestion.rank === 1 ? "badge-teal" : "badge-plain");
      badge.textContent = suggestion.rank === 1 ? "Best Fit" : "Open";

      info.appendChild(time);
      info.appendChild(badge);
      card.appendChild(info);

      if (
        crossesMidnight(suggestion.start_utc, suggestion.end_utc, request.offset)
      ) {
        var blocked = document.createElement("span");
        blocked.className = "badge badge-plain";
        blocked.textContent = "Crosses midnight - not selectable";
        card.appendChild(blocked);
      } else {
        var useButton = document.createElement("button");
        useButton.type = "button";
        useButton.className = "btn btn-primary btn-small";
        useButton.textContent = "Use This Time";
        useButton.setAttribute("data-use-start", suggestion.start_utc);
        useButton.setAttribute("data-use-end", suggestion.end_utc);
        card.appendChild(useButton);
      }
      list.appendChild(card);
    });

    $("availAlternativesDisclaimer").textContent = AVAILABILITY_DISCLAIMER;
    $("availStateAlternatives").hidden = false;
  }

  function useTimeSlot(startUtc, endUtc, note) {
    var offset = currentOffset();
    var start = utcToLocalParts(startUtc, offset);
    var end = utcToLocalParts(endUtc, offset);
    if (!start || !end) {
      return;
    }
    if (crossesMidnight(startUtc, endUtc, offset)) {
      showToast(OVERNIGHT_SLOT_MESSAGE);
      return;
    }
    showPanel("calendar");
    openEventModal({
      title: $("availSubject").value.trim() || "Meeting",
      date: start.date,
      start: start.time,
      end: end.time,
      event_type: "meeting",
      status: "tentative",
      location: "",
      description: note || ""
    });
    showToast(
      "Slot loaded into the form - review the details and press Save Event to book it."
    );
  }

  function initAvailability() {
    var now = new Date();
    $("availDate").value =
      now.getFullYear() + "-" + pad2(now.getMonth() + 1) + "-" + pad2(now.getDate());
    $("availTime").value = "14:00";

    $("availabilityForm").addEventListener("submit", checkAvailability);
    $("availSuggestionBtn").addEventListener("click", loadSuggestions);
    $("availSuccessSuggestBtn").addEventListener("click", loadSuggestions);
    $("availRescanBtn").addEventListener("click", loadSuggestions);

    ["availDate", "availTime", "availDuration"].forEach(function (id) {
      var field = $(id);
      field.addEventListener("input", clearAvailabilityFormError);
      field.addEventListener("change", clearAvailabilityFormError);
    });
    $("availModifyBtn").addEventListener("click", resetAvailabilityView);
    $("availModifyBtn2").addEventListener("click", resetAvailabilityView);
    $("availBackBtn").addEventListener("click", resetAvailabilityView);

    $("availUseBtn").addEventListener("click", function () {
      var request = currentAvailabilityRequest();
      if (request.startUtc) {
        useTimeSlot(
          request.startUtc,
          request.endUtc,
          "Requested in Availability Checker"
        );
      }
    });

    $("availSuggestionList").addEventListener("click", function (clickEvent) {
      var button = clickEvent.target.closest("button[data-use-start]");
      if (!button) {
        return;
      }
      useTimeSlot(
        button.getAttribute("data-use-start"),
        button.getAttribute("data-use-end"),
        "Selected from availability suggestions - not saved until you press Save Event."
      );
    });
  }

  /* ------------------------------------------------------------------ */
  /* Init                                                                */
  /* ------------------------------------------------------------------ */

  function init() {
    initEmailExtras();
    initCalendar();
    initAvailability();

    $("navEmail").addEventListener("click", function () {
      showPanel("email");
    });
    $("navCalendar").addEventListener("click", function () {
      showPanel("calendar");
    });
    $("navAvailability").addEventListener("click", function () {
      showPanel("availability");
    });

    document.addEventListener("smartmail:use-time", function (customEvent) {
      var detail = customEvent.detail || {};
      if (!detail.start_utc || !detail.end_utc) {
        return;
      }
      useTimeSlot(
        detail.start_utc,
        detail.end_utc,
        detail.note || "Selected from the email meeting card - review the details and press Save Event to book it."
      );
    });

    showPanel("email");
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
