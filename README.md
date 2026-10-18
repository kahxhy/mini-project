# Email Management & Response Agent

A college mini-project built with **Python (Flask)**, **HTML**, **CSS**, and **JavaScript**.
The user pastes an email, clicks **Analyze Email**, and sees an Email Category, an Email
Summary, and an editable Suggested Reply.

> **Stage 2 status:** Real AI analysis is connected with a two-provider fallback chain:
> **Groq (cloud, free tier)** first, then **Ollama (local, unlimited)** if Groq is
> unavailable, and clearly labeled demo data only if both fail. No emails are ever
> sent automatically by this application.

## How analysis works

The page has an **AI provider dropdown** (top of the input card). The choice is
saved in your browser and sent with every analysis - no `.env` edit or Flask
restart needed. The server validates it and never trusts the browser blindly.

| Mode | Behaviour |
|---|---|
| Automatic (default) | Groq first -> Ollama if Groq fails -> demo fallback. |
| Groq | Groq only. Shows a clear error instead of falling back. |
| Ollama (Local) | Local model only. Shows a clear error instead of falling back. |

Demo data is never selectable in the dropdown - it appears only as the
automatic last-resort fallback when both AI providers are unavailable.

```
POST /analyze  (email + selected provider)
   ├─ demo          -> existing demo constants, no AI call
   ├─ groq          -> Groq only (error if unavailable, no fallback)
   ├─ ollama        -> Ollama only (error if unavailable, no fallback)
   └─ auto          -> Groq -> Ollama -> demo fallback
```

All responses share the same JSON shape (`category`, `summary`,
`suggested_reply`, `demo`) plus `mode` (what you selected) and `provider` (what
actually answered), so the interface never needs to change. The banner shows
both, e.g. `Mode: Automatic | Answered by: Ollama (Local)`.

## Long emails

- **Ollama:** every request now sends `num_ctx` (default `16384`), so long
  emails are no longer silently truncated. If an email is still too big for one
  request, the app splits it into parts, extracts notes from **every** part
  (beginning, middle, and end), and builds the final category, summary, and
  reply from all of them - nothing is dropped. Emails above 2,000,000 characters
  are rejected with a clear message.
- **Groq free tier** allows only about 8,000 tokens per minute, so requests are
  kept under that ceiling. Emails up to `GROQ_MAX_INPUT_TOKENS` (default `6800`)
  are sent as a single request. In **manual Groq mode**, larger emails are split
  into parts and processed entirely on Groq - when Groq signals the per-minute
  limit, the app waits as instructed and retries, so a long email can take a few
  minutes (it never silently switches provider). In **Automatic mode**, large
  emails skip Groq without a doomed API call and go straight to Ollama. Emails
  needing more than 8 parts on Groq are refused with a clear message. All Groq
  calls share the free-tier daily token allowance (200,000); daily-limit errors
  are not retried.
- Model-output problems (for example an incomplete JSON answer) are now
  reported as a model-output issue with the missing field names, not as
  "provider unavailable".

## Project structure

```
Email management/
├── app.py                  # Flask app: page + /analyze with the provider chain
├── templates/
│   └── index.html          # Main web page (structure of the interface)
├── static/
│   ├── css/
│   │   └── style.css       # Modern, responsive styling
│   └── js/
│       └── script.js       # Button clicks, validation, server calls, banner text
├── .env                    # Your secret GROQ_API_KEY + optional settings (never commit)
├── .gitignore              # Keeps .env and caches out of git
├── requirements.txt        # Python dependencies (Flask, openai, python-dotenv)
└── README.md               # This file
```

## Setup and run instructions

1. Make sure **Python 3.8+** is installed. Check with:
   ```
   python --version
   ```

2. Install the dependencies:
   ```
   pip install -r requirements.txt
   ```

3. **Groq key (primary provider):** create a free key at
   https://console.groq.com/keys (email signup, no credit card) and paste it into
   `.env` after `GROQ_API_KEY=`. Never commit or share this file.

4. **Ollama (optional but recommended backup):**
   - Install from https://ollama.com/download (one-time).
   - Download the model once:
     ```
     ollama pull qwen2.5:7b
     ```
   - Ollama runs in the background and is used automatically if Groq fails.
     The first local request after idle can take up to ~2 minutes while the model
     loads into memory; the app automatically pre-warms it at startup.
     Prefer a lighter, faster-loading model? Set `OLLAMA_MODEL=llama3.2:3b` in `.env`.

5. Start the application:
   ```
   python app.py
   ```

6. Open your browser at:
   ```
   http://127.0.0.1:5000
   ```

7. Paste an email and click **Analyze Email**. Click **Clear** to reset the page.

## Settings in `.env`

| Setting | Default | Meaning |
|---|---|---|
| `GROQ_API_KEY` | *(empty)* | Free key from console.groq.com. Without it, Groq is skipped. |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | Any Groq chat model name. |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434/v1` | Local Ollama endpoint. |
| `OLLAMA_MODEL` | `qwen2.5:7b` | Local model used by Ollama. |
| `AI_PROVIDER` | `auto` | Default mode when the browser sends none. The dropdown normally controls this per request. |
| `OLLAMA_NUM_CTX` | `16384` | Context window requested from the local model on every call. Lower it (for example `8192`) if your PC runs low on memory - long emails are then split into more parts automatically. |
| `GROQ_MAX_INPUT_TOKENS` | `6800` | Estimated-input budget for a single Groq request (kept under the free-tier 8,000 tokens/minute). In Automatic mode, larger emails skip Groq and fall back to Ollama; in manual Groq mode they are split into parts instead. |
| `GROQ_TPM_TOKENS` | `8000` | Your Groq free-tier tokens-per-minute limit (from the Groq dashboard). Used to size chunks and to decide when to wait and retry after a per-minute rate limit. |
| `GROQ_OUTPUT_TOKENS` | `1024` | Maximum reply length (`max_tokens`) for Groq responses, reserved against the per-minute limit. |

`.env` is re-read automatically: when you save a change (for example, adding or
restoring `GROQ_API_KEY`), the **next Analyze Email click uses the new values -
no Flask restart needed**. The terminal log shows a "Configuration loaded" line
with a boolean stating whether the Groq key is configured - the key itself is
never logged.

## Testing checklist

- Page loads at `http://127.0.0.1:5000`; the dropdown shows "Automatic (Recommended)"
- Empty textarea: validation message still appears
- **Automatic** + working key: banner shows `Mode: Automatic | Answered by: Groq`
- **Automatic** with the key removed: banner shows `Answered by: Ollama (Local)`
- **Automatic** with key removed and Ollama stopped: `Answered by: Demo` notice
- **Groq** mode with the key removed: red error, no fallback to another provider
- **Ollama** mode with Ollama stopped: red error, no fallback to another provider
- Your dropdown choice survives a page reload; **Clear** resets input/results but keeps the mode
- The suggested reply can still be edited directly in its textarea
- A 30,000-character email analyzed with **Ollama** returns a category, summary, and reply
- A very long email runs through the chunked path (terminal shows "split into N parts") and details from the beginning, middle, and end all appear in the results
- Manual **Groq** with a very long email is processed in parts (terminal shows "chunked processing with N parts"); it may pause between parts to respect the free-tier per-minute limit and never falls back to another provider
- An email needing more than 8 Groq parts shows a clear error suggesting Ollama or Automatic mode
- Manual **Ollama** works even with no `GROQ_API_KEY` configured

## Current limitations (by design)

- No database yet (SQLite is planned) - analyzed emails are not stored.
- No automatic email sending, ever.
- Free cloud tiers have rate limits; per-minute limits are waited out, the Ollama fallback covers outages, and the free-tier daily token cap (200,000) still applies to heavy Groq use.

## Planned next steps

1. Add an SQLite database to store analyzed emails.
2. Add email history and search.
3. Add option to export the edited reply.
