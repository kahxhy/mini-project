import json
import math
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from datetime import timedelta
from functools import wraps
from urllib.parse import urlparse

from dotenv import dotenv_values, load_dotenv
from flask import (
    Flask,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from openai import (
    APIConnectionError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    InternalServerError,
    NotFoundError,
    OpenAI,
    PermissionDeniedError,
    RateLimitError,
)

import availability_service
import auth_service
import calendar_service
import db as db_module
import email_service
import meeting_service

load_dotenv()

app = Flask(__name__)
app.config.update(
    SECRET_KEY=(
        os.environ.get("SMARTMAIL_SECRET_KEY")
        or os.environ.get("SECRET_KEY")
        or secrets.token_hex(32)
    ),
    SESSION_COOKIE_NAME="smartmail_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
)
if not (os.environ.get("SMARTMAIL_SECRET_KEY") or os.environ.get("SECRET_KEY")):
    app.logger.warning(
        "SMARTMAIL_SECRET_KEY is not configured; using an ephemeral session key."
    )

GROQ_BASE_URL = "https://api.groq.com/openai/v1"

VALID_MODES = {"auto", "groq", "ollama", "demo"}

GROQ_TIMEOUT_SECONDS = 20
OLLAMA_TIMEOUT_SECONDS = 240

OUTPUT_TOKEN_RESERVE = 1024
OLLAMA_SAFETY_TOKENS = 256
OLLAMA_MAX_INPUT_CHARS = 2_000_000

GROQ_PART_OUTPUT_TOKENS = 1024
GROQ_MAX_PARTS = 8
GROQ_WAIT_CAP = 90
GROQ_MAX_RETRIES = 3

ENV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")

_CONFIG_DEFAULTS = {
    "GROQ_API_KEY": "",
    "GROQ_MODEL": "openai/gpt-oss-120b",
    "GROQ_MAX_INPUT_TOKENS": "6800",
    "GROQ_TPM_TOKENS": "8000",
    "GROQ_OUTPUT_TOKENS": "1024",
    "OLLAMA_BASE_URL": "http://127.0.0.1:11434/v1",
    "OLLAMA_MODEL": "qwen2.5:7b",
    "OLLAMA_NUM_CTX": "16384",
    "AI_PROVIDER": "auto",
}


def _int_setting(values, key, minimum):
    raw = (values.get(key) or _CONFIG_DEFAULTS[key]).strip()
    try:
        value = int(raw)
    except ValueError:
        value = int(_CONFIG_DEFAULTS[key])
    return max(minimum, value)

_env_signature = object()


def _refresh_config():
    """Load the AI configuration from .env. Runs once at startup and again
    whenever the file's mtime/size changes, so edits (like restoring an API
    key) take effect on the next request without restarting Flask."""
    global _env_signature, GROQ_API_KEY, GROQ_MODEL
    global OLLAMA_BASE_URL, OLLAMA_MODEL, AI_PROVIDER
    global OLLAMA_NUM_CTX, GROQ_MAX_INPUT_TOKENS
    global GROQ_TPM_TOKENS, GROQ_OUTPUT_TOKENS

    try:
        stat = os.stat(ENV_PATH)
        signature = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        signature = None

    if signature == _env_signature:
        return

    _env_signature = signature

    values = dotenv_values(ENV_PATH) or {}
    GROQ_API_KEY = (values.get("GROQ_API_KEY") or _CONFIG_DEFAULTS["GROQ_API_KEY"]).strip()
    GROQ_MODEL = (values.get("GROQ_MODEL") or _CONFIG_DEFAULTS["GROQ_MODEL"]).strip()
    OLLAMA_BASE_URL = (values.get("OLLAMA_BASE_URL") or _CONFIG_DEFAULTS["OLLAMA_BASE_URL"]).strip()
    OLLAMA_MODEL = (values.get("OLLAMA_MODEL") or _CONFIG_DEFAULTS["OLLAMA_MODEL"]).strip()
    AI_PROVIDER = (values.get("AI_PROVIDER") or _CONFIG_DEFAULTS["AI_PROVIDER"]).strip().lower()
    OLLAMA_NUM_CTX = _int_setting(values, "OLLAMA_NUM_CTX", 2048)
    GROQ_MAX_INPUT_TOKENS = _int_setting(values, "GROQ_MAX_INPUT_TOKENS", 1000)
    GROQ_TPM_TOKENS = _int_setting(values, "GROQ_TPM_TOKENS", 1000)
    GROQ_OUTPUT_TOKENS = _int_setting(values, "GROQ_OUTPUT_TOKENS", 128)

    app.logger.info(
        "Configuration loaded (Groq key configured: %s | Groq model: %s | "
        "Groq input budget: %s tokens | Ollama model: %s | Ollama num_ctx: %s | "
        "default mode: %s)",
        bool(GROQ_API_KEY),
        GROQ_MODEL,
        GROQ_MAX_INPUT_TOKENS,
        OLLAMA_MODEL,
        OLLAMA_NUM_CTX,
        AI_PROVIDER,
    )


_refresh_config()

SYSTEM_PROMPT = (
    "You are an email management and response assistant. Analyze the email the "
    "user pastes. Respond with ONLY a JSON object (no markdown, no extra text) "
    "with these keys:\n"
    '- "category": one short label, for example "Work", "Personal", "Finance", '
    '"Support Request", "Complaint", "Meeting", "Marketing", "Spam", or '
    '"General Inquiry".\n'
    '- "summary": a clear 2-4 sentence summary of what the email says and what '
    "the sender wants.\n"
    '- "suggested_reply": a polite, professional draft reply in plain text, '
    "starting with a greeting and ending with a sign-off. It must answer the "
    "sender's questions or request. Do not include placeholders the user must "
    "manually fill in unless the information is truly unknown.\n"
    '- "meeting": null when the email does not explicitly request a meeting at '
    "a specific time. Otherwise an object with:\n"
    '  - "date": the requested date as YYYY-MM-DD, only when the email states '
    "an explicit calendar date. Never resolve or guess relative wording such "
    'as "next week" or "Tuesday" - use null instead.\n'
    '  - "time": the requested start time as HH:MM (24-hour clock), only when '
    "the email states an explicit clock time; otherwise null.\n"
    '  - "duration_minutes": the meeting length as an integer number of '
    "minutes, only when the email states it explicitly; otherwise null.\n"
    "If a meeting is requested but the date, time, or duration is not explicit, "
    "leave those values as null and keep the suggested_reply polite, asking the "
    "sender to confirm the exact date, start time, and duration instead of "
    "confirming or declining the proposed time."
)

DEMO_CATEGORY = "Sample: General Inquiry (demo data - not generated by AI)"

DEMO_SUMMARY = (
    "Sample summary (demo data - not generated by AI):\n"
    "The sender has written an email and expects a reply. This summary is "
    "placeholder text used for testing the interface. When an AI mode is "
    "selected, a real summary of the pasted email will appear here."
)

DEMO_REPLY = (
    "Dear Sender,\n\n"
    "Thank you for your email. This is a sample suggested reply (demo data - "
    "not generated by AI). You can edit this text in the box before copying "
    "or using it.\n\n"
    "When an AI mode is selected, a personalized reply based on your email "
    "will be generated here.\n\n"
    "Best regards,\n"
    "Email Management & Response Agent"
)


class ProviderError(Exception):
    """Raised when an AI provider cannot produce a valid analysis."""

    stage = "request"

    def __init__(self, message, stage=None):
        super().__init__(message)
        if stage is not None:
            self.stage = stage


class ProviderConfigError(ProviderError):
    stage = "config"


class ProviderSizeError(ProviderError):
    stage = "size"


class ProviderOutputError(ProviderError):
    stage = "validation"


_ERROR_CATEGORIES = (
    (AuthenticationError, "authentication failed - the API key was rejected"),
    (PermissionDeniedError, "permission denied - the key cannot access this model"),
    (NotFoundError, "model not found - check the configured model name"),
    (RateLimitError, "rate limit reached - too many requests or quota exhausted"),
    (APITimeoutError, "request timed out"),
    (APIConnectionError, "could not connect - check internet or that the local server is running"),
    (BadRequestError, "bad request - possibly an invalid model name or oversized input"),
    (InternalServerError, "provider server error (5xx)"),
)


def _classify_error(exc):
    if isinstance(exc, ProviderError):
        return str(exc)
    if isinstance(exc, BadRequestError):
        text = str(exc).lower()
        if (
            "json_validate_failed" in text
            or "failed to generate json" in text
            or "failed_generation" in text
        ):
            return (
                "the model ran out of tokens while formatting its JSON answer "
                "- try again or shorten the email"
            )
    if isinstance(exc, BadRequestError) and "too large" in str(exc).lower():
        return "request too large for this provider - shorten the email"
    if isinstance(exc, RateLimitError) and (
        "tokens per day" in str(exc).lower() or "tpd" in str(exc).lower()
    ):
        return (
            "daily token limit reached (free-tier tokens-per-day limit) - "
            "try again after the limit resets, or use Ollama (Local) mode"
        )
    if isinstance(exc, RateLimitError) and (
        "tokens per minute" in str(exc).lower() or "tpm" in str(exc).lower()
    ):
        return (
            "rate limit reached (free-tier tokens-per-minute limit) - "
            "wait a moment or shorten the email"
        )
    for exc_type, label in _ERROR_CATEGORIES:
        if isinstance(exc, exc_type):
            return label
    return "unexpected error"


def _error_stage(exc):
    stage = getattr(exc, "stage", None)
    if stage is not None:
        return stage
    if isinstance(exc, tuple(exc_type for exc_type, _ in _ERROR_CATEGORIES)):
        return "request"
    return "unexpected"


def _friendly_error(name, exc):
    label = "Groq" if name == "groq" else "Ollama"
    stage = _error_stage(exc)
    category = _classify_error(exc)

    if stage == "config":
        core = (
            "configuration missing - GROQ_API_KEY is empty in .env. Add a free "
            "key from console.groq.com/keys to enable Groq"
        )
    elif stage == "size":
        if name == "groq":
            core = (
                f"Groq cannot accept this email ({category}). Use Automatic or "
                "Ollama (Local) mode for long emails"
            )
        else:
            core = (
                f"Ollama cannot accept this email ({category}). Please split it "
                "into smaller parts"
            )
    elif stage in ("generation", "parsing", "validation"):
        core = (
            f"{label} answered, but the model's response was incomplete or "
            f"unreadable ({category}). This is a model-output problem, not a "
            "connection problem - try again, or shorten the email if it keeps "
            "happening"
        )
    elif stage == "unexpected":
        core = (
            f"an unexpected application error occurred while calling {label} "
            f"({category}). Check the Flask terminal log for details"
        )
    else:
        if name == "groq":
            hint = "Check your internet connection and that GROQ_API_KEY in .env is valid."
        else:
            hint = (
                "Make sure the Ollama app is running and the model is downloaded "
                f"(for example: ollama pull {OLLAMA_MODEL})."
            )
        core = f"{label} is unavailable right now ({category}). {hint}"

    core = core.rstrip(" .")
    return (
        f"{core}. You can switch the AI mode dropdown to Automatic to allow "
        f"fallback. (No fallback was used because you selected {label}.)"
    )


def _estimate_tokens(text):
    return max(1, math.ceil(len(text) / 4))


_FIELD_ALIASES = {
    "category": "category",
    "classification": "category",
    "label": "category",
    "summary": "summary",
    "overview": "summary",
    "tldr": "summary",
    "suggested_reply": "suggested_reply",
    "suggestedreply": "suggested_reply",
    "reply": "suggested_reply",
    "response": "suggested_reply",
    "draft": "suggested_reply",
    "draft_reply": "suggested_reply",
}

REQUIRED_FIELDS = ("category", "summary", "suggested_reply")


def _clean_text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)):
        return " ".join(str(item).strip() for item in value if str(item).strip()).strip()
    if isinstance(value, dict):
        return " ".join(str(item).strip() for item in value.values() if str(item).strip()).strip()
    return str(value).strip()


def _extract_fields(data):
    fields = {}
    if not isinstance(data, dict):
        return fields
    for key, value in data.items():
        target = _FIELD_ALIASES.get(str(key).strip().lower().replace(" ", "_"))
        if target and target not in fields:
            fields[target] = _clean_text(value)
    return fields


def _salvage_fields(text):
    fields = {}
    for field in REQUIRED_FIELDS:
        for alias, target in _FIELD_ALIASES.items():
            if target != field:
                continue
            pattern = r'"' + re.escape(alias) + r'"\s*:\s*"((?:[^"\\]|\\.)*)"'
            match = re.search(pattern, text, flags=re.IGNORECASE)
            if match:
                value = match.group(1)
                try:
                    value = json.loads('"' + value + '"')
                except json.JSONDecodeError:
                    pass
                value = value.strip()
                if value:
                    fields[field] = value
                    break
    return fields


def _parse_model_output(raw):
    text = raw.strip()
    if "```" in text:
        text = "\n".join(
            line for line in text.splitlines() if not line.strip().startswith("```")
        ).strip()

    fields = {}
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            fields = _extract_fields(json.loads(text[start:end + 1]))
        except json.JSONDecodeError:
            fields = {}

    if not all(fields.get(field) for field in REQUIRED_FIELDS):
        for field, value in _salvage_fields(text).items():
            if not fields.get(field):
                fields[field] = value

    missing = [field for field in REQUIRED_FIELDS if not fields.get(field)]
    if missing:
        raise ProviderOutputError("missing required fields: " + ", ".join(missing))

    return {field: fields[field] for field in REQUIRED_FIELDS}


def _parse_meeting_hint(raw):
    """Best-effort extraction of the optional 'meeting' key from the model
    output. Never raises: malformed output simply means 'not detected'."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if "```" in text:
        text = "\n".join(
            line for line in text.splitlines() if not line.strip().startswith("```")
        ).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        payload = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    hint = payload.get("meeting")
    if hint is False:
        return None
    return hint


def _groq_retry_wait(exc):
    """Seconds to wait before retrying a Groq rate-limit error, or None when
    the error must not be retried (for example a daily token limit)."""
    message = str(exc).lower()
    if "tokens per day" in message or "tpd" in message:
        return None
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is not None:
        raw = headers.get("retry-after")
        if raw:
            try:
                return max(1.0, float(raw))
            except (TypeError, ValueError):
                pass
    match = re.search(r"try again in (?:(\d+)m)?([\d.]+)s", str(exc))
    if match:
        minutes = float(match.group(1) or 0)
        return max(1.0, minutes * 60 + float(match.group(2)))
    return 60.0


def _groq_chat(client, messages, max_tokens, label):
    """One Groq request, with paced retries for per-minute rate limits.
    Daily-token-limit errors are never retried."""
    attempt = 0
    while True:
        attempt += 1
        request_args = {
            "model": GROQ_MODEL,
            "messages": messages,
            "response_format": {"type": "json_object"},
            "temperature": 0.3,
            "timeout": GROQ_TIMEOUT_SECONDS,
            "max_tokens": max_tokens,
        }
        if "gpt-oss" in GROQ_MODEL.lower():
            request_args["reasoning_effort"] = "low"
        try:
            completion = client.chat.completions.create(**request_args)
        except RateLimitError as exc:
            wait = _groq_retry_wait(exc)
            if wait is None or wait > GROQ_WAIT_CAP or attempt > GROQ_MAX_RETRIES:
                raise
            app.logger.info(
                "Groq rate limit: waiting %ss before retry %s/%s (free-tier "
                "tokens-per-minute limit)",
                round(wait + 2),
                attempt,
                GROQ_MAX_RETRIES,
            )
            time.sleep(wait + 2)
            continue
        usage = getattr(completion, "usage", None)
        app.logger.info(
            "Groq %s complete (input tokens: %s, output tokens: %s)",
            label,
            getattr(usage, "prompt_tokens", "?"),
            getattr(usage, "completion_tokens", "?"),
        )
        raw = completion.choices[0].message.content or ""
        if not raw.strip():
            raise ProviderOutputError("model returned an empty response", stage="generation")
        return raw


def _groq_final_call(client, messages, label):
    raw = _groq_chat(client, messages, GROQ_OUTPUT_TOKENS, label)
    result = _parse_model_output(raw)
    hint = _parse_meeting_hint(raw)
    if hint is not None:
        result["meeting_hint"] = hint
    return result


def _groq_notes_call(client, messages, label):
    raw = _groq_chat(client, messages, GROQ_PART_OUTPUT_TOKENS, label)
    try:
        notes = str(json.loads(raw).get("part_notes") or "").strip()
    except json.JSONDecodeError:
        notes = raw
    return notes or raw


def _groq_single_budget():
    derived = GROQ_TPM_TOKENS - GROQ_OUTPUT_TOKENS - 100
    if derived < GROQ_MAX_INPUT_TOKENS:
        app.logger.info(
            "Groq single-request budget reduced to %s tokens "
            "(TPM %s - output reserve %s - safety 100)",
            derived,
            GROQ_TPM_TOKENS,
            GROQ_OUTPUT_TOKENS,
        )
    return max(500, min(GROQ_MAX_INPUT_TOKENS, derived))


def _analyze_with_groq(email_text, allow_chunking=False):
    if not GROQ_API_KEY:
        raise ProviderConfigError("configuration missing - GROQ_API_KEY is empty in .env")

    single_budget = _groq_single_budget()
    estimated = _estimate_tokens(SYSTEM_PROMPT) + _estimate_tokens(email_text)

    if estimated <= single_budget:
        client = OpenAI(api_key=GROQ_API_KEY, base_url=GROQ_BASE_URL, max_retries=0)
        return _groq_final_call(
            client,
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": email_text},
            ],
            "call",
        )

    if not allow_chunking:
        raise ProviderSizeError(
            f"email needs about {estimated} tokens but Groq's configured "
            f"per-request budget is {single_budget} tokens "
            f"(free-tier limit: about {GROQ_TPM_TOKENS} tokens per minute)"
        )

    return _analyze_with_groq_chunked(email_text, estimated, single_budget)


def _analyze_with_groq_chunked(email_text, estimated, single_budget):
    part_budget = max(512, GROQ_TPM_TOKENS - GROQ_PART_OUTPUT_TOKENS - 250)
    chunks = _split_email(email_text, part_budget * 4)
    if len(chunks) > GROQ_MAX_PARTS:
        raise ProviderSizeError(
            f"email would need {len(chunks)} parts on Groq, above the free-tier "
            f"limit of {GROQ_MAX_PARTS} parts - use Ollama (Local) or Automatic "
            "mode for very long emails"
        )
    app.logger.info(
        "Long email on Groq (%s chars, about %s tokens): chunked processing "
        "with %s parts (free-tier TPM: %s, per-part budget: %s tokens)",
        len(email_text), estimated, len(chunks), GROQ_TPM_TOKENS, part_budget,
    )

    client = OpenAI(api_key=GROQ_API_KEY, base_url=GROQ_BASE_URL, max_retries=0)

    notes = []
    for index, chunk in enumerate(chunks, start=1):
        notes.append(_groq_notes_call(
            client,
            [
                {"role": "system", "content": PART_PROMPT},
                {"role": "user", "content": f"PART {index} of {len(chunks)}:\n\n{chunk}"},
            ],
            f"part {index}/{len(chunks)}",
        ))

    merge_budget = max(1000, single_budget - 700)
    notes_block = _combine_notes(
        notes,
        merge_budget,
        lambda batch: _groq_notes_call(
            client,
            [
                {"role": "system", "content": MERGE_PROMPT},
                {"role": "user", "content": "\n".join(batch)},
            ],
            "notes merged",
        ),
    )

    final_user = _long_email_final_prompt(email_text, len(chunks), notes_block)
    return _groq_final_call(
        client,
        [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": final_user},
        ],
        "final pass",
    )


PART_PROMPT = (
    "You are extracting facts from ONE PART of a longer email. Respond with ONLY "
    'a JSON object: {"part_notes": "..."} where part_notes is a dense list '
    "covering: the sender's goals and requests, every question asked, names, "
    "dates, amounts, reference codes, deadlines, and the tone. Start part_notes "
    "with a line listing every code, amount, and explicit request verbatim, "
    "then add the rest. Do not omit any concrete detail. Keep it under 150 words."
)

MERGE_PROMPT = (
    "You are merging notes from several parts of one long email. Respond with "
    'ONLY a JSON object: {"part_notes": "..."} preserving ALL facts, questions, '
    "codes, amounts and deadlines from the input notes, starting with a verbatim "
    "list of every code, amount and explicit request. Keep it under 150 words."
)


def _ollama_native_url():
    base = OLLAMA_BASE_URL.rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3].rstrip("/")
    return base + "/api/chat"


def _ollama_chat(messages, max_predict, timeout):
    payload = {
        "model": OLLAMA_MODEL,
        "messages": messages,
        "format": "json",
        "stream": False,
        "options": {
            "num_ctx": OLLAMA_NUM_CTX,
            "num_predict": max_predict,
            "temperature": 0.3,
        },
    }
    request_obj = urllib.request.Request(
        _ollama_native_url(),
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request_obj, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            body = json.loads(exc.read().decode("utf-8", "replace"))
            detail = str(body.get("error") or "").strip()
        except Exception:
            detail = ""
        if "context" in detail.lower() or "too large" in detail.lower():
            raise ProviderSizeError(f"Ollama rejected the input: {detail[:200]}") from exc
        raise ProviderError(
            f"Ollama request failed (HTTP {exc.code}{': ' + detail[:160] if detail else ''})"
        ) from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise ProviderError("request timed out") from exc
        raise ProviderError(
            f"could not connect to Ollama ({exc.reason}) - check that the Ollama app is running"
        ) from exc
    except TimeoutError as exc:
        raise ProviderError("request timed out") from exc


def _ollama_response_content(response):
    message = response.get("message")
    raw = message.get("content") if isinstance(message, dict) else ""
    return (raw or "").strip()


def _ollama_final_call(messages, label):
    response = _ollama_chat(messages, OUTPUT_TOKEN_RESERVE, OLLAMA_TIMEOUT_SECONDS)
    app.logger.info(
        "%s (input tokens: %s, output tokens: %s)",
        label,
        response.get("prompt_eval_count"),
        response.get("eval_count"),
    )
    raw = _ollama_response_content(response)
    if not raw:
        raise ProviderOutputError("model returned an empty response", stage="generation")
    result = _parse_model_output(raw)
    hint = _parse_meeting_hint(raw)
    if hint is not None:
        result["meeting_hint"] = hint
    return result


def _ollama_notes_call(messages, label):
    response = _ollama_chat(messages, 300, OLLAMA_TIMEOUT_SECONDS)
    app.logger.info(
        "%s (input tokens: %s, output tokens: %s)",
        label,
        response.get("prompt_eval_count"),
        response.get("eval_count"),
    )
    raw = _ollama_response_content(response)
    if not raw:
        raise ProviderOutputError("model returned an empty response", stage="generation")
    try:
        notes = str(json.loads(raw).get("part_notes") or "").strip()
    except json.JSONDecodeError:
        notes = raw
    return notes or raw


def _split_email(email_text, max_chars):
    if len(email_text) <= max_chars:
        return [email_text]
    chunks = []
    current = ""
    for paragraph in email_text.split("\n\n"):
        candidate = (current + "\n\n" + paragraph) if current else paragraph
        if len(candidate) <= max_chars:
            current = candidate
            continue
        if current:
            chunks.append(current)
            current = ""
        if len(paragraph) <= max_chars:
            current = paragraph
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", paragraph):
            candidate = (current + " " + sentence) if current else sentence
            if len(candidate) <= max_chars:
                current = candidate
                continue
            if current:
                chunks.append(current)
            while len(sentence) > max_chars:
                chunks.append(sentence[:max_chars])
                sentence = sentence[max_chars:]
            current = sentence
    if current:
        chunks.append(current)
    return chunks


def _combine_notes(notes, budget_tokens, merge_call):
    block = "\n".join(f"{i}) {note}" for i, note in enumerate(notes, start=1))
    if _estimate_tokens(block) <= budget_tokens:
        return block

    combined = []
    batch = []
    for note in notes:
        trial = "\n".join(batch + [note])
        if batch and _estimate_tokens(trial) > budget_tokens // 2:
            combined.append(merge_call(batch))
            batch = [note]
        else:
            batch.append(note)
    if batch:
        combined.append(merge_call(batch))

    block = "\n".join(f"{i}) {note}" for i, note in enumerate(combined, start=1))
    if _estimate_tokens(block) > budget_tokens:
        raise ProviderSizeError("email is too long to process even when split into parts")
    return block


def _long_email_final_prompt(email_text, chunk_count, notes_block):
    header = email_text[:600].strip()
    footer = email_text[-400:].strip()
    return (
        f"The email was too long for one request, so it was processed in "
        f"{chunk_count} parts. The PART NOTES below cover the ENTIRE email in "
        "order, including its beginning, middle, and end. Use ALL of it to "
        "produce the final category, a summary of the whole email, and the "
        "suggested reply.\n\n"
        "REQUIREMENTS: the suggested_reply must explicitly answer every "
        "question and request in the notes, and must include every confirmation "
        "code, reference code, and amount exactly as written in the notes. "
        "Do not omit any of them.\n\n"
        f"ORIGINAL EMAIL - BEGINNING:\n{header}\n\n"
        f"ORIGINAL EMAIL - END:\n{footer}\n\n"
        f"PART NOTES:\n{notes_block}"
    )


def _analyze_with_ollama(email_text):
    if len(email_text) > OLLAMA_MAX_INPUT_CHARS:
        raise ProviderSizeError(
            f"email is {len(email_text)} characters, above the local processing "
            f"limit of {OLLAMA_MAX_INPUT_CHARS} characters"
        )

    budget_tokens = OLLAMA_NUM_CTX - OUTPUT_TOKEN_RESERVE - OLLAMA_SAFETY_TOKENS
    estimated = _estimate_tokens(SYSTEM_PROMPT) + _estimate_tokens(email_text)

    if estimated <= budget_tokens:
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": email_text},
        ]
        return _ollama_final_call(messages, "Ollama call complete")

    app.logger.info(
        "Long email (%s chars, about %s tokens): using chunked processing "
        "(num_ctx: %s, per-chunk budget: %s tokens)",
        len(email_text), estimated, OLLAMA_NUM_CTX, budget_tokens,
    )
    chunk_tokens = max(512, budget_tokens - 400)
    chunks = _split_email(email_text, chunk_tokens * 4)
    app.logger.info("Long email: split into %s parts", len(chunks))
    if len(chunks) > 50:
        raise ProviderSizeError(
            f"email would need {len(chunks)} parts to process locally"
        )

    notes = []
    for index, chunk in enumerate(chunks, start=1):
        notes.append(_ollama_notes_call(
            [
                {"role": "system", "content": PART_PROMPT},
                {"role": "user", "content": f"PART {index} of {len(chunks)}:\n\n{chunk}"},
            ],
            f"Ollama part {index}/{len(chunks)} processed",
        ))

    def merge_call(batch):
        return _ollama_notes_call(
            [
                {"role": "system", "content": MERGE_PROMPT},
                {"role": "user", "content": "\n".join(batch)},
            ],
            "Ollama notes merged",
        )

    notes_block = _combine_notes(notes, chunk_tokens, merge_call)
    final_user = _long_email_final_prompt(email_text, len(chunks), notes_block)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": final_user},
    ]
    return _ollama_final_call(messages, "Ollama final pass complete")


REPLY_SYSTEM_PROMPT = (
    "You are drafting a suggested email reply on behalf of the recipient. The "
    "meeting request in the sender's email was already checked against the "
    "recipient's stored calendar, and the verified scheduling facts are given "
    "to you. Write ONLY the reply email, treating those facts as the single "
    "source of truth.\n"
    "Rules:\n"
    '- Respond with ONLY a JSON object: {"reply": "<the full reply email text>"}.\n'
    '- Start the reply with "Hello," on its own line and end with "Best regards," '
    "followed by the account holder's full name on the next line. The account "
    "holder's name is supplied in the request; use it exactly.\n"
    "- Never use a name from the original email as the account holder's name, "
    "and never invent a name when the account holder's name is unavailable.\n"
    "- If role or team signature placeholders are supplied, preserve them. Do "
    "not invent a title, team, company, or other signature detail.\n"
    "- Write fresh, natural, professional wording that matches the sender's "
    "tone; vary vocabulary and sentence structure.\n"
    "- Never mention SmartMail, databases, internal calendar checks, or any "
    "implementation details, and never include a technical disclaimer.\n"
    "- If the facts say the requested time conflicts: politely decline exactly "
    "that time and offer ONLY the listed alternative times, quoting each one "
    "exactly as given. Never invent, round, or shift times.\n"
    "- If no conflict was found: write a positive reply about the requested "
    "time, but do not claim that the whole real-world schedule was verified.\n"
    "- If the facts say the request is unverified: politely ask the sender to "
    "confirm the missing details and make no scheduling commitments.\n"
    "- If the facts say the calendar check failed: say the schedule needs to "
    "be confirmed and that you will get back to them; make no availability "
    "claims."
)

REPLY_EMAIL_EXCERPT_CHARS = 2000

_LEAKY_REPLY_TERMS = ("smartmail", "database", "this application")

_AFFIRMATIVE_CONFLICT_PHRASES = (
    "should work for me",
    "works for me",
    "will work for me",
    "would work for me",
    "i'm free",
    "i am free",
    "that time is available",
    "no conflicts",
    "no conflict",
)

_GENERIC_SINGLE_WORD_TITLES = frozenset(
    {
        "meeting",
        "class",
        "exam",
        "appointment",
        "event",
        "personal",
        "call",
        "lunch",
        "interview",
        "standup",
        "stand-up",
        "sync",
        "training",
        "workshop",
        "review",
        "session",
        "deadline",
        "reminder",
        "holiday",
        "vacation",
    }
)

_SIGNATURE_NAME_PLACEHOLDER_RE = re.compile(
    r"[\[<{]\s*(?:your\s*)?(?:full\s*)?name\s*[\]>}]",
    re.IGNORECASE,
)
_SIGNOFF_LINE_RE = re.compile(
    r"^(?:(?:best|kind|warm|with\s+best)\s+regards"
    r"|sincerely|yours\s+sincerely|regards|best|all\s+the\s+best"
    r"|thanks|thank\s+you)[,.!]?$",
    re.IGNORECASE,
)
_SIGNOFF_WITH_CONTENT_RE = re.compile(
    r"^(?:(?:best|kind|warm|with\s+best)\s+regards"
    r"|sincerely|yours\s+sincerely|regards|best|all\s+the\s+best"
    r"|thanks|thank\s+you)\s*[,:\-]\s*\S",
    re.IGNORECASE,
)
_SIGNATURE_DETAIL_PLACEHOLDER_RE = re.compile(r"^\s*[\[<{][^\]>}]+\s*[\]>}]\s*$")


def _normalize_signer_name(value):
    if not isinstance(value, str):
        return ""
    value = re.sub(r"[\x00-\x1f\x7f]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def _signer_name_from_user(user):
    if not isinstance(user, dict):
        return ""
    return _normalize_signer_name(user.get("full_name"))


def _text_contains_name(text, signer_name):
    if not text or not signer_name:
        return False
    pattern = r"(?<!\w)" + re.escape(signer_name) + r"(?!\w)"
    return re.search(pattern, text, re.IGNORECASE) is not None


def _personalize_reply_signature(reply, signer_name):
    """Use the authenticated account holder's name in a reply signature."""
    if not isinstance(reply, str) or not reply.strip():
        return reply

    signer_name = _normalize_signer_name(signer_name)
    if not signer_name:
        return reply

    reply = _SIGNATURE_NAME_PLACEHOLDER_RE.sub(lambda _match: signer_name, reply)
    lines = reply.splitlines()

    signoff_index = None
    for index, line in enumerate(lines):
        if _SIGNOFF_LINE_RE.match(line.strip()):
            signoff_index = index

    if signoff_index is not None:
        following = [
            line.strip() for line in lines[signoff_index + 1:] if line.strip()
        ]
        if any(_text_contains_name(line, signer_name) for line in following):
            return reply
        if following and not all(
            _SIGNATURE_DETAIL_PLACEHOLDER_RE.match(line) for line in following
        ):
            return reply
        lines.insert(signoff_index + 1, signer_name)
        return "\n".join(lines)

    nonempty = [line.strip() for line in lines if line.strip()]
    if any(_text_contains_name(line, signer_name) for line in nonempty[-4:]):
        return reply
    if any(_SIGNOFF_WITH_CONTENT_RE.match(line.strip()) for line in lines):
        return reply
    return reply.rstrip() + "\n\nBest regards,\n" + signer_name


def _conflict_title_disclosed(title, collapsed_reply):
    """True only when the reply discloses a distinctive event title.

    Generic single-word titles ("Meeting", "Class", ...) never reject a
    reply for containing the ordinary word itself. Other titles must
    appear as a whole phrase (token-neighbour guarded), so "Meet" does
    not match "meeting" and punctuation-edged titles still match."""
    normalized = re.sub(r"\s+", " ", str(title or "").strip().lower())
    cleaned = re.sub(r"^[^a-z0-9]+|[^a-z0-9]+$", "", normalized)
    if not cleaned:
        return False
    words = cleaned.split(" ")
    if len(words) == 1 and (
        words[0] in _GENERIC_SINGLE_WORD_TITLES
        or words[0].replace("-", "") in _GENERIC_SINGLE_WORD_TITLES
    ):
        return False
    pattern = r"(?<![a-z0-9])" + re.escape(cleaned) + r"(?![a-z0-9])"
    return re.search(pattern, collapsed_reply) is not None


def _reply_prompt(email_text, section, signer_name=None):
    excerpt = email_text
    if len(excerpt) > REPLY_EMAIL_EXCERPT_CHARS:
        excerpt = excerpt[:REPLY_EMAIL_EXCERPT_CHARS] + "\n[email truncated]"

    facts = {"status": section.get("status")}
    requested = section.get("requested")
    if requested:
        facts["requested_time"] = requested.get("display")
        facts["requested_duration_minutes"] = requested.get("duration_minutes")

    if section.get("status") == meeting_service.STATUS_VERIFIED:
        facts["has_conflict"] = bool(section.get("has_conflicts"))
        facts["alternatives"] = [
            {"rank": item["rank"], "time": item["display"]}
            for item in section.get("suggestions") or []
        ]

    if section.get("status") == meeting_service.STATUS_UNVERIFIED:
        facts["detail"] = section.get("reason")
        facts["partial_details"] = section.get("partial")

    name = _normalize_signer_name(signer_name)
    identity = (
        "ACCOUNT HOLDER NAME (trusted, for the signature): " + name + "\n\n"
        if name
        else "ACCOUNT HOLDER NAME: unavailable; do not invent one.\n\n"
    )
    return (
        identity
        + "ORIGINAL EMAIL:\n" + excerpt + "\n\n"
        "VERIFIED SCHEDULING FACTS (JSON):\n" + json.dumps(facts, indent=2)
    )


def _parse_reply_output(raw):
    text = raw.strip()
    if "```" in text:
        text = "\n".join(
            line for line in text.splitlines() if not line.strip().startswith("```")
        ).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            payload = json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            reply = payload.get("reply")
            if isinstance(reply, str) and reply.strip():
                return reply.strip()
    raise ProviderOutputError("missing reply text in model output", stage="validation")


def _reply_with_groq(email_text, section, signer_name=None):
    if not GROQ_API_KEY:
        raise ProviderConfigError("configuration missing - GROQ_API_KEY is empty in .env")

    client = OpenAI(api_key=GROQ_API_KEY, base_url=GROQ_BASE_URL, max_retries=0)
    raw = _groq_chat(
        client,
        [
            {"role": "system", "content": REPLY_SYSTEM_PROMPT},
            {"role": "user", "content": _reply_prompt(email_text, section, signer_name)},
        ],
        GROQ_OUTPUT_TOKENS,
        "reply generation",
    )
    return _parse_reply_output(raw)


def _reply_with_ollama(email_text, section, signer_name=None):
    response = _ollama_chat(
        [
            {"role": "system", "content": REPLY_SYSTEM_PROMPT},
            {"role": "user", "content": _reply_prompt(email_text, section, signer_name)},
        ],
        OUTPUT_TOKEN_RESERVE,
        OLLAMA_TIMEOUT_SECONDS,
    )
    app.logger.info(
        "Ollama reply generation complete (input tokens: %s, output tokens: %s)",
        response.get("prompt_eval_count"),
        response.get("eval_count"),
    )
    raw = _ollama_response_content(response)
    if not raw:
        raise ProviderOutputError("model returned an empty response", stage="generation")
    return _parse_reply_output(raw)


REPLY_GENERATORS = {
    "groq": _reply_with_groq,
    "ollama": _reply_with_ollama,
}


_DASH_TRANSLATION = str.maketrans({"\u2013": "-", "\u2014": "-", "\u2212": "-"})

_TIME_MENTION_RE = re.compile(
    r"\b(\d{1,2}):(\d{2})(?:\s*([ap])\.?m\.?)?\b"
    r"|\b(\d{1,2})\s*([ap])\.?m\.?\b",
    re.IGNORECASE,
)

_DATE_MENTION_RE = re.compile(
    r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may"
    r"|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember|t)?"
    r"|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?\s+(\d{1,2})\b",
    re.IGNORECASE,
)

_RANGE_SEPARATOR_RE = re.compile(r"(?:-|to|until|till|through)", re.IGNORECASE)


def _reject_reply(rule, reply):
    app.logger.warning(
        "Generated reply rejected by %s check (chars=%s)", rule, len(reply)
    )
    return None


def _mention_components(match):
    hour = int(match.group(1) or match.group(4))
    minute_text = match.group(2)
    minute = int(minute_text) if minute_text else 0
    meridiem = (match.group(3) or match.group(5) or "").lower()
    return hour, minute, meridiem


def _components_to_minutes(hour, minute, meridiem):
    if minute > 59:
        return None
    if meridiem:
        if hour < 1 or hour > 12:
            return None
        hour = hour % 12
        if meridiem == "p":
            hour += 12
    elif hour > 23:
        return None
    return hour * 60 + minute


def _resolve_meridiem_mentions(mentions, normalized):
    """Let adjacent times share one AM/PM marker ('3:30-4:00 PM')."""
    rounds = 0
    changed = True
    while changed and rounds <= len(mentions):
        changed = False
        rounds += 1
        for index in range(len(mentions) - 1):
            first = mentions[index]
            second = mentions[index + 1]
            between = normalized[first["span"][1]:second["span"][0]]
            if len(between) > 20 or any(char in between for char in ".!?;"):
                continue
            if not first["meridiem"] and second["meridiem"]:
                resolved = _components_to_minutes(
                    first["hour"], first["minute"], second["meridiem"]
                )
                if resolved is not None:
                    first["meridiem"] = second["meridiem"]
                    first["value"] = resolved
                    changed = True
            elif first["meridiem"] and not second["meridiem"]:
                resolved = _components_to_minutes(
                    second["hour"], second["minute"], first["meridiem"]
                )
                if resolved is not None:
                    second["meridiem"] = first["meridiem"]
                    second["value"] = resolved
                    changed = True
    return mentions


def _extract_reply_time_mentions(reply):
    normalized = reply.lower().translate(_DASH_TRANSLATION)
    mentions = []
    for match in _TIME_MENTION_RE.finditer(normalized):
        hour, minute, meridiem = _mention_components(match)
        value = _components_to_minutes(hour, minute, meridiem)
        if value is None:
            continue
        mentions.append(
            {
                "span": match.span(),
                "hour": hour,
                "minute": minute,
                "meridiem": meridiem,
                "value": value,
            }
        )

    _resolve_meridiem_mentions(mentions, normalized)

    ranges = set()
    consumed = set()
    for index in range(len(mentions) - 1):
        if index in consumed or index + 1 in consumed:
            continue
        first = mentions[index]
        second = mentions[index + 1]
        between = normalized[first["span"][1]:second["span"][0]].strip()
        if not _RANGE_SEPARATOR_RE.fullmatch(between):
            continue
        ranges.add((first["value"], second["value"]))
        consumed.add(index)
        consumed.add(index + 1)

    standalone = {
        mention["value"]
        for index, mention in enumerate(mentions)
        if index not in consumed
    }
    dates = {
        (match.group(1).lower()[:3], int(match.group(2)))
        for match in _DATE_MENTION_RE.finditer(normalized)
    }
    return ranges, standalone, dates


def _display_time_facts(display):
    normalized = (display or "").lower().translate(_DASH_TRANSLATION)
    values = []
    for match in _TIME_MENTION_RE.finditer(normalized):
        hour, minute, meridiem = _mention_components(match)
        value = _components_to_minutes(hour, minute, meridiem)
        if value is not None:
            values.append(value)
    date_match = _DATE_MENTION_RE.search(normalized)
    date_value = (
        (date_match.group(1).lower()[:3], int(date_match.group(2)))
        if date_match
        else None
    )
    return values, date_value


def _allowed_time_facts(section):
    allowed_ranges = set()
    allowed_times = set()
    allowed_dates = set()
    suggestion_ranges = set()
    suggestion_times = set()

    requested = section.get("requested") or {}
    if requested.get("display"):
        values, date_value = _display_time_facts(requested["display"])
        allowed_times.update(values)
        if len(values) == 2:
            allowed_ranges.add((values[0], values[1]))
        if date_value:
            allowed_dates.add(date_value)

    for item in section.get("suggestions") or []:
        values, date_value = _display_time_facts(item.get("display") or "")
        allowed_times.update(values)
        if len(values) == 2:
            allowed_ranges.add((values[0], values[1]))
            suggestion_ranges.add((values[0], values[1]))
        if values:
            suggestion_times.add(values[0])
        if date_value:
            allowed_dates.add(date_value)

    return allowed_ranges, allowed_times, allowed_dates, suggestion_ranges, suggestion_times


def _finalize_ai_reply(raw, section, signer_name=None):
    """Validate and normalize an AI-generated reply. Returns the reply text
    ready for display, or None when it must not be used (the caller then
    keeps the deterministic fallback)."""
    if not isinstance(raw, str) or not raw.strip():
        return _reject_reply("empty_reply", raw if isinstance(raw, str) else "")

    reply = raw.replace("\r\n", "\n").strip()
    lowered = reply.lower()

    for term in _LEAKY_REPLY_TERMS:
        if term in lowered:
            return _reject_reply("leaky_term", reply)
    if availability_service.DISCLAIMER.lower() in lowered:
        return _reject_reply("disclaimer", reply)

    if section.get("has_conflicts"):
        collapsed = re.sub(r"\s+", " ", lowered)
        for conflict in section.get("conflicts") or []:
            if _conflict_title_disclosed(conflict.get("title"), collapsed):
                return _reject_reply("conflict_title", reply)
        for phrase in _AFFIRMATIVE_CONFLICT_PHRASES:
            if phrase in lowered:
                return _reject_reply("affirmative_claim", reply)

        suggestions = section.get("suggestions") or []
        if suggestions:
            (
                allowed_ranges,
                allowed_times,
                allowed_dates,
                suggestion_ranges,
                suggestion_times,
            ) = _allowed_time_facts(section)
            ranges, standalone, dates = _extract_reply_time_mentions(reply)

            if any(pair not in allowed_ranges for pair in ranges):
                return _reject_reply("invented_time", reply)
            if any(value not in allowed_times for value in standalone):
                return _reject_reply("invented_time", reply)
            if allowed_dates and any(value not in allowed_dates for value in dates):
                return _reject_reply("invented_time", reply)

            offers_real_alternative = any(
                pair in suggestion_ranges for pair in ranges
            ) or any(value in suggestion_times for value in standalone)
            if not offers_real_alternative:
                return _reject_reply("missing_alternative", reply)

    if not reply.startswith("Hello,"):
        reply = "Hello,\n\n" + reply

    signer_name = _normalize_signer_name(signer_name)
    if signer_name:
        return _personalize_reply_signature(reply, signer_name)
    if "[Your Name]" not in reply:
        if "Best regards" in reply:
            reply = reply.rstrip() + "\n[Your Name]"
        else:
            reply = reply.rstrip() + "\n\nBest regards,\n[Your Name]"
    return reply


PROVIDERS = {
    "groq": _analyze_with_groq,
    "ollama": _analyze_with_ollama,
}


def _warm_ollama():
    try:
        _ollama_chat([{"role": "user", "content": "hi"}], 1, OLLAMA_TIMEOUT_SECONDS)
        app.logger.info(
            "Ollama warm-up complete (model: %s, num_ctx: %s)",
            OLLAMA_MODEL,
            OLLAMA_NUM_CTX,
        )
    except Exception as exc:
        app.logger.info("Ollama warm-up skipped: %s", _classify_error(exc))


if AI_PROVIDER in ("auto", "ollama"):
    threading.Thread(target=_warm_ollama, daemon=True).start()


def _demo_payload(mode, note):
    return {
        "category": DEMO_CATEGORY,
        "summary": DEMO_SUMMARY,
        "suggested_reply": DEMO_REPLY,
        "demo": True,
        "provider": "demo",
        "mode": mode,
        "note": note,
    }


def analyze_email(email_text, mode="auto"):
    if mode == "demo":
        return _demo_payload(
            "demo",
            "Demo mode selected: sample results only, no AI provider was called.",
        )

    if mode in PROVIDERS:
        order = [mode]
    else:
        order = ["groq", "ollama"]

    last_error = None
    for index, name in enumerate(order):
        try:
            if name == "groq":
                result = PROVIDERS[name](
                    email_text, allow_chunking=(mode == "groq")
                )
            else:
                result = PROVIDERS[name](email_text)
            result["demo"] = False
            result["provider"] = name
            result["mode"] = mode
            if index > 0:
                app.logger.info(
                    "Automatic mode: fallback succeeded - '%s' answered", name
                )
            return result
        except Exception as exc:
            last_error = exc
            stage = _error_stage(exc)
            model = GROQ_MODEL if name == "groq" else OLLAMA_MODEL
            details = f"stage: {stage}, model: {model}"
            if name == "groq":
                details = f"key configured: {bool(GROQ_API_KEY)}, {details}"
            status = getattr(exc, "status_code", None)
            if status is not None:
                details += f", status: {status}"
            if stage == "unexpected":
                app.logger.exception(
                    "Unexpected error while calling AI provider '%s' (%s)", name, details
                )
            else:
                app.logger.warning(
                    "AI provider '%s' failed (%s): %s",
                    name,
                    details,
                    _classify_error(exc),
                )
            if index + 1 < len(order):
                app.logger.info(
                    "Automatic mode: falling back to '%s' after '%s' failure",
                    order[index + 1],
                    name,
                )

    if mode in PROVIDERS:
        raise ProviderError(_friendly_error(mode, last_error))

    if getattr(last_error, "stage", None) == "size":
        raise ProviderError(
            "This email is too large to process: "
            f"{_classify_error(last_error)}. Please split it into smaller parts "
            "before analyzing."
        )

    return _demo_payload(
        "auto",
        "AI is currently unavailable (no Groq key, no internet, or Groq limit "
        "reached, and Ollama is not running). Showing demo results.",
    )


SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}
CSRF_SESSION_KEY = "_csrf_token"
CSRF_ERROR_MESSAGE = "Your session expired or the security token was invalid. Please try again."


def get_csrf_token():
    token = session.get(CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        session[CSRF_SESSION_KEY] = token
    return token


def _wants_json_response():
    return (
        request.path == "/analyze"
        or request.path.startswith("/api/")
        or request.is_json
        or request.headers.get("X-CSRF-Token") is not None
    )


def _csrf_error():
    if _wants_json_response():
        return jsonify({"error": CSRF_ERROR_MESSAGE}), 403
    abort(403, description=CSRF_ERROR_MESSAGE)


def csrf_protect(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if request.method not in SAFE_METHODS:
            expected = session.get(CSRF_SESSION_KEY)
            supplied = request.form.get("csrf_token") or request.headers.get(
                "X-CSRF-Token"
            )
            if (
                not expected
                or not supplied
                or not secrets.compare_digest(str(expected), str(supplied))
            ):
                return _csrf_error()
        return view(*args, **kwargs)

    return wrapped


def _safe_next_url(target):
    if not target:
        return url_for("assistant")
    parsed = urlparse(target)
    if (
        parsed.scheme
        or parsed.netloc
        or not target.startswith("/")
        or target.startswith("//")
        or "\\" in target
        or any(ord(character) < 32 or ord(character) == 127 for character in target)
    ):
        return url_for("assistant")
    return target


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.get("user") is None:
            if _wants_json_response():
                return jsonify({"error": "Please sign in to continue."}), 401
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        return view(*args, **kwargs)

    return wrapped


@app.before_request
def load_current_user():
    g.user = None
    user_id = session.get("user_id")
    if user_id is None:
        return
    user = auth_service.get_user_by_id(user_id, db_path=_calendar_db_path())
    if user is None:
        session.clear()
        return
    g.user = user


@app.context_processor
def inject_auth_context():
    return {
        "current_user": g.get("user"),
        "csrf_token": get_csrf_token(),
    }


RESET_EMAIL_SESSION_KEY = "_password_reset_email"


def _mask_email(email):
    email = str(email or "")
    local, separator, domain = email.partition("@")
    if not separator or not local:
        return email
    return f"{local[:2]}{'*' * max(1, len(local) - 2)}@{domain}"


@app.route("/login", methods=["GET", "POST"])
@csrf_protect
def login():
    if g.get("user") is not None:
        return redirect(url_for("assistant"))

    next_url = _safe_next_url(request.values.get("next"))
    email = ""
    if request.method == "POST":
        email = request.form.get("email", "")
        password = request.form.get("password", "")
        user = auth_service.authenticate(
            email, password, db_path=_calendar_db_path()
        )
        if user is None:
            flash("Incorrect email or password. Please try again.", "error")
            return render_template(
                "login.html", email=email, next_url=next_url
            ), 401
        session.clear()
        session.permanent = True
        session["user_id"] = user["id"]
        session[CSRF_SESSION_KEY] = secrets.token_urlsafe(32)
        return redirect(next_url)

    return render_template("login.html", email=email, next_url=next_url)


@app.route("/register", methods=["GET", "POST"])
@csrf_protect
def register():
    if g.get("user") is not None:
        return redirect(url_for("assistant"))

    next_url = _safe_next_url(request.values.get("next"))
    if request.method == "POST":
        full_name = request.form.get("full_name", "")
        email = request.form.get("email", "")
        try:
            user_id = auth_service.create_user(
                full_name,
                email,
                request.form.get("password", ""),
                db_path=_calendar_db_path(),
                confirm_password=request.form.get("confirm_password", ""),
            )
        except auth_service.AuthError as exc:
            flash(str(exc), "error")
            return render_template(
                "register.html",
                full_name=full_name,
                email=email,
                next_url=next_url,
            ), 400

        session.clear()
        session.permanent = True
        session["user_id"] = user_id
        session[CSRF_SESSION_KEY] = secrets.token_urlsafe(32)
        flash("Your account is ready. Welcome to SmartMail!", "success")
        return redirect(next_url)

    return render_template("register.html", full_name="", email="", next_url=next_url)


@app.route("/forgot-password", methods=["GET", "POST"])
@csrf_protect
def forgot_password():
    if g.get("user") is not None:
        return redirect(url_for("assistant"))

    email = ""
    if request.method == "POST":
        email = request.form.get("email", "")
        normalized_email = auth_service.normalize_email(email)
        result = auth_service.request_password_reset(
            normalized_email, db_path=_calendar_db_path()
        )

        session[RESET_EMAIL_SESSION_KEY] = normalized_email
        if result is None or result["status"] == "cooldown":
            flash(
                "If that email is registered, a reset code has been sent.",
                "success",
            )
            return redirect(url_for("reset_password"))

        delivered = email_service.send_password_reset_code(
            result["user"]["email"],
            result["code"],
            auth_service.RESET_CODE_TTL_MINUTES,
        )
        session[RESET_EMAIL_SESSION_KEY] = result["user"]["email"]
        if not delivered:
            flash(
                "We could not deliver the reset code right now. Please try again.",
                "error",
            )
        else:
            flash(
                "If that email is registered, a reset code has been sent.",
                "success",
            )
        return redirect(url_for("reset_password"))

    return render_template("forgot_password.html", email=email)


@app.route("/reset-password", methods=["GET", "POST"])
@csrf_protect
def reset_password():
    if g.get("user") is not None:
        return redirect(url_for("assistant"))

    email = session.get(RESET_EMAIL_SESSION_KEY)
    if not email:
        return redirect(url_for("forgot_password"))

    if request.method == "POST":
        code = request.form.get("code", "")
        try:
            auth_service.reset_password_with_code(
                email,
                code,
                request.form.get("password", ""),
                request.form.get("confirm_password", ""),
                db_path=_calendar_db_path(),
            )
        except auth_service.AuthError as exc:
            flash(str(exc), "error")
            return render_template(
                "reset_password.html",
                email=email,
                masked_email=_mask_email(email),
                code=code,
            ), 400

        session.clear()
        flash("Your password has been updated. Please sign in.", "success")
        return redirect(url_for("login"))

    return render_template(
        "reset_password.html",
        email=email,
        masked_email=_mask_email(email),
        code="",
    )


@app.route("/logout", methods=["POST"])
@login_required
@csrf_protect
def logout():
    session.clear()
    flash("You have been signed out.", "success")
    return redirect(url_for("welcome"))


@app.route("/")
def home():
    return render_template("landing.html")


@app.route("/welcome")
def welcome():
    return render_template("landing.html")


@app.route("/assistant")
@login_required
def assistant():
    return render_template("index.html")


@app.route("/analyze", methods=["POST"])
@login_required
@csrf_protect
def analyze():
    _refresh_config()
    data = request.get_json(silent=True) or {}
    email_text = (data.get("email") or "").strip()

    if not email_text:
        return jsonify({"error": "Please paste an email before analyzing."}), 400

    requested = str(data.get("provider") or "").strip().lower()
    if not requested:
        requested = AI_PROVIDER if AI_PROVIDER in VALID_MODES else "auto"
    elif requested not in VALID_MODES:
        return jsonify({
            "error": (
                "Invalid provider selection. Choose Automatic, Groq, "
                "Ollama, or Demo Mode."
            )
        }), 400

    try:
        result = analyze_email(email_text, requested)
    except ProviderError as exc:
        return jsonify({"error": str(exc)}), 503

    meeting_hint = result.pop("meeting_hint", None)
    if result.get("demo"):
        result["meeting"] = {"status": meeting_service.STATUS_NOT_DETECTED}
        return jsonify(result)

    signer_name = _signer_name_from_user(g.user)
    section, fallback_reply = meeting_service.evaluate(
        meeting_hint,
        utc_offset_minutes=data.get("utc_offset_minutes"),
        db_path_provider=_calendar_db_path,
        user_id=g.user["id"],
    )
    result["meeting"] = section

    if section["status"] == meeting_service.STATUS_NOT_DETECTED:
        result["suggested_reply"] = _personalize_reply_signature(
            result.get("suggested_reply"), signer_name
        )
        return jsonify(result)

    generated_reply = None
    generator = REPLY_GENERATORS.get(result.get("provider"))
    if generator is not None:
        try:
            raw_reply = generator(email_text, section, signer_name)
            generated_reply = _finalize_ai_reply(raw_reply, section, signer_name)
        except Exception as exc:
            app.logger.warning(
                "Reply generation with '%s' failed: %s",
                result.get("provider"),
                _classify_error(exc),
            )
            generated_reply = None

    if generated_reply:
        result["suggested_reply"] = generated_reply
        section["reply_source"] = "ai"
    else:
        result["suggested_reply"] = _personalize_reply_signature(
            fallback_reply, signer_name
        )
        section["reply_source"] = "fallback"
    return jsonify(result)


CALENDAR_DB_PATH = db_module.DB_PATH

CALENDAR_DISCLAIMER = (
    "Only events stored in this application's database are checked; events in "
    "other calendars are not considered."
)

_initialized_databases = set()

_EVENT_OPTIONAL_FIELDS = (
    "description",
    "event_type",
    "all_day",
    "timezone",
    "location",
    "status",
    "source_email_id",
)

_SUGGESTION_OPTION_FIELDS = (
    "now_utc",
    "working_days",
    "work_start_minutes",
    "work_end_minutes",
    "slot_interval_minutes",
    "max_suggestions",
    "search_days",
    "utc_offset_minutes",
    "exclude_event_id",
)


def _calendar_db_path():
    path = CALENDAR_DB_PATH
    if path not in _initialized_databases:
        db_module.init_db(path)
        _initialized_databases.add(path)
    return path


def _json_object():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return None
    return data


def _parse_event_id(raw):
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


@app.route("/api/calendar/events", methods=["GET"])
@login_required
def calendar_events():
    start_utc = request.args.get("start_utc")
    end_utc = request.args.get("end_utc")
    if not start_utc or not end_utc:
        return jsonify({"error": "Query parameters start_utc and end_utc are required."}), 400
    db_path = _calendar_db_path()
    try:
        events = calendar_service.list_events(
            start_utc, end_utc, user_id=g.user["id"], db_path=db_path
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"events": events, "count": len(events)})


@app.route("/api/calendar/events", methods=["POST"])
@login_required
@csrf_protect
def calendar_event_create():
    data = _json_object()
    if data is None:
        return jsonify({"error": "Request body must be a JSON object."}), 400
    values = {
        "title": data.get("title"),
        "start_utc": data.get("start_utc"),
        "end_utc": data.get("end_utc"),
    }
    for key in _EVENT_OPTIONAL_FIELDS:
        if key in data:
            values[key] = data[key]
    db_path = _calendar_db_path()
    try:
        event_id = calendar_service.add_event(
            user_id=g.user["id"], db_path=db_path, **values
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"id": event_id}), 201


@app.route("/api/calendar/events/<event_id>", methods=["PUT"])
@login_required
@csrf_protect
def calendar_event_update(event_id):
    parsed_id = _parse_event_id(event_id)
    if parsed_id is None:
        return jsonify({"error": "Event id must be a positive integer."}), 400
    data = _json_object()
    if data is None:
        return jsonify({"error": "Request body must be a JSON object."}), 400
    fields = {
        key: value
        for key, value in data.items()
        if key in calendar_service.EDITABLE_FIELDS
    }
    db_path = _calendar_db_path()
    try:
        updated = calendar_service.update_event(
            parsed_id, user_id=g.user["id"], db_path=db_path, **fields
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if not updated:
        return jsonify({"error": f"Event {parsed_id} was not found."}), 404
    return jsonify({"id": parsed_id, "updated": True})


@app.route("/api/calendar/events/<event_id>", methods=["DELETE"])
@login_required
@csrf_protect
def calendar_event_delete(event_id):
    parsed_id = _parse_event_id(event_id)
    if parsed_id is None:
        return jsonify({"error": "Event id must be a positive integer."}), 400
    db_path = _calendar_db_path()
    try:
        deleted = calendar_service.delete_event(
            parsed_id, user_id=g.user["id"], db_path=db_path
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if not deleted:
        return jsonify({"error": f"Event {parsed_id} was not found."}), 404
    return jsonify({"id": parsed_id, "deleted": True})


@app.route("/api/calendar/conflicts", methods=["POST"])
@login_required
@csrf_protect
def calendar_conflicts():
    data = _json_object()
    if data is None:
        return jsonify({"error": "Request body must be a JSON object."}), 400
    db_path = _calendar_db_path()
    try:
        conflicts = calendar_service.find_conflicts(
            data.get("start_utc"),
            data.get("end_utc"),
            exclude_event_id=data.get("exclude_event_id"),
            user_id=g.user["id"],
            db_path=db_path,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(
        {
            "has_conflicts": bool(conflicts),
            "conflicts": conflicts,
            "disclaimer": CALENDAR_DISCLAIMER,
        }
    )


@app.route("/api/calendar/suggestions", methods=["POST"])
@login_required
@csrf_protect
def calendar_suggestions():
    data = _json_object()
    if data is None:
        return jsonify({"error": "Request body must be a JSON object."}), 400
    options = {key: data[key] for key in _SUGGESTION_OPTION_FIELDS if key in data}
    db_path = _calendar_db_path()
    try:
        result = availability_service.suggest_alternatives(
            data.get("requested_start_utc"),
            data.get("duration_minutes"),
            user_id=g.user["id"],
            db_path=db_path,
            **options,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(result)


if __name__ == "__main__":
    app.run(debug=True)
