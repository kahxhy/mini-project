# SmartMail AI

A Flask-based email assistant that analyzes pasted emails, generates editable
replies, checks meeting conflicts, manages a calendar, and suggests alternative
meeting times. It supports local accounts with isolated per-user calendars and a
shared Dark/Light theme across the landing page, auth pages, and assistant.

> **No email is ever sent automatically.** The generated reply is always shown
> for review and editing first.

## Features

- Email category, summary, and editable suggested reply.
- Provider dropdown: **Automatic**, **Groq**, or **Ollama (Local)**.
- Calendar event creation, listing, editing, and deletion.
- Conflict detection and ranked alternative meeting suggestions.
- Registration, login, logout, hashed passwords, and seven-day sessions.
- CSRF protection for forms and JSON mutations.
- Per-user calendar isolation; new events belong only to the signed-in user.
- Persistent Dark/Light theme using the shared key `smartmail-theme`.
- Legacy unowned calendar events remain preserved but are not exposed to new
  accounts.

## How analysis works

The provider choice is stored in the browser and sent with each request. The
server validates it and never trusts the browser blindly.

| Mode | Behaviour |
|---|---|
| Automatic (default) | Groq first, then Ollama, then clearly labeled demo data. |
| Groq | Groq only; shows an error instead of falling back. |
| Ollama (Local) | Ollama only; shows an error instead of falling back. |

All successful responses share the same JSON shape (`category`, `summary`,
`suggested_reply`, `demo`) plus `mode` and `provider`. Demo data is never
selectable in the dropdown.

### Long emails

- **Ollama:** sends `num_ctx` (default `16384`). If an email is still too large,
  the app splits it into parts, extracts notes from every part, and combines them.
- **Groq:** keeps requests within the free-tier token budget. Manual Groq mode
  chunks large emails and waits when rate-limited; Automatic mode sends large
  emails directly to Ollama. More than eight Groq parts produces a clear error.
- Model-output problems are reported as such, not as "provider unavailable".

## Accounts and security

- `POST /register` validates names, emails, matching passwords, and an 8-character
  minimum password length, then stores a Werkzeug password hash.
- Email addresses are trimmed, lowercased, and unique case-insensitively.
- `POST /login` starts a signed session; `POST /logout` clears it.
- Login and registration rotate the session and CSRF token.
- Login and registration accept only local `next` paths, preventing open redirects.
- Session cookies use `HttpOnly` and `SameSite=Lax`; permanent sessions last seven
  days. Cookies are not marked `Secure` because local development runs on HTTP.
- Forms include a hidden `csrf_token`; JSON mutations send `X-CSRF-Token`.
- Unauthenticated protected requests redirect to login, while protected JSON APIs
  return `401`. Missing or invalid CSRF tokens return `403`.
- `SMARTMAIL_SECRET_KEY` signs sessions. Production deployments must set it and
  serve the app over HTTPS with `SESSION_COOKIE_SECURE` enabled.

## Calendar ownership

The database started as an unowned single-user calendar and is migrated in place:

- Migration 002 adds the `users` table and a nullable `calendar_events.user_id`
  foreign key, plus `idx_calendar_events_user_start_end`.
- Existing events keep `user_id = NULL`; no legacy event is assigned or deleted.
- Authenticated reads and writes apply to the signed-in user's rows only.
- Availability checks, conflicts, suggestions, and meeting evaluation are all
  scoped to that user.

## Routes

| Method | Route | Access |
|---|---|---|
| GET | `/`, `/welcome` | Public landing page |
| GET/POST | `/login` | Public |
| GET/POST | `/register` | Public |
| POST | `/logout` | Signed-in + CSRF |
| GET | `/assistant` | Signed-in |
| POST | `/analyze` | Signed-in + CSRF |
| GET/POST | `/api/calendar/events` | Signed-in + CSRF for POST |
| PUT/DELETE | `/api/calendar/events/<id>` | Signed-in + CSRF |
| POST | `/api/calendar/conflicts` | Signed-in + CSRF |
| POST | `/api/calendar/suggestions` | Signed-in + CSRF |

## Theme

- `static/js/theme-init.js` runs synchronously in `<head>` and sets
  `data-theme` before paint, preventing a light flash.
- `static/js/theme.js` handles the toggle and persists the choice as
  `smartmail-theme`; failures fall back to Dark.
- `static/css/theme.css` provides shared tokens and is loaded after page CSS.
- Landing, login, registration, and assistant pages include the same toggle.

## Project structure

```
Email management/
├── app.py                    # Flask routes, auth, CSRF, calendar API
├── auth_service.py           # Account validation, hashing, authentication
├── db.py                     # SQLite connections, schema, migrations
├── calendar_service.py       # User-scoped event CRUD and conflicts
├── availability_service.py   # User-scoped availability suggestions
├── meeting_service.py        # Meeting verification and reply facts
├── reply_generation.py       # Safe AI reply finalization
├── templates/                # Landing, auth, assistant, shared partials
├── static/css/               # Shared theme, assistant, landing, auth styles
├── static/js/                # UI logic, theme persistence, CSRF fetch helper
├── tests/                    # Unit, API, isolation, auth, theme contracts
├── data/app.db               # Local SQLite database (created on first use)
├── .env                      # API keys and session secret (never commit)
├── requirements.txt
└── README.md
```

## Setup and run

1. Check Python:
   ```
   python --version
   ```
2. Install dependencies:
   ```
   pip install -r requirements.txt
   ```
3. Configure `.env`:
   - Add `SMARTMAIL_SECRET_KEY=<long-random-value>`.
   - Optionally add a free Groq key from https://console.groq.com/keys.
   - Ollama is optional: install from https://ollama.com/download, then run
     `ollama pull qwen2.5:7b`.
4. Start the app:
   ```
   python app.py
   ```
5. Open `http://127.0.0.1:5000`, create an account, and sign in.

The database is created and migrated lazily on the first database-backed
request. Back up `data/app.db` before upgrading any existing installation.

## Settings in `.env`

| Setting | Default | Meaning |
|---|---|---|
| `SMARTMAIL_SECRET_KEY` | *(generated warning fallback)* | Required stable session-signing secret. |
| `GROQ_API_KEY` | *(empty)* | Free Groq key; Groq is skipped without it. |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | Groq chat model. |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434/v1` | Local Ollama endpoint. |
| `OLLAMA_MODEL` | `qwen2.5:7b` | Local model name. |
| `AI_PROVIDER` | `auto` | Default provider when the browser sends none. |
| `OLLAMA_NUM_CTX` | `16384` | Requested local context window. |
| `GROQ_MAX_INPUT_TOKENS` | `6800` | Single-request Groq input budget. |
| `GROQ_TPM_TOKENS` | `8000` | Groq free-tier per-minute limit used for chunk sizing. |
| `GROQ_OUTPUT_TOKENS` | `1024` | Maximum Groq reply tokens. |

`.env` is re-read on each analysis request. The Groq key is never logged.

## Testing

Run the complete suite:

```
python -m unittest discover -s tests -v
```

The tests cover the provider pipeline, long-email chunking, reply safety,
calendar services and APIs, schema migration, auth/session/CSRF behavior,
per-user isolation, theme contracts, and frontend API wiring.

## Manual verification

- Landing, login, registration, and assistant pages load in both themes.
- Theme choice survives reload and is shared across pages.
- Registration signs in; logout requires POST and returns to landing.
- Another account cannot read, edit, or delete someone else's events.
- Calendar conflicts and suggestions use only the signed-in user's events.
- Protected API calls without a session return `401`; bad CSRF returns `403`.
- Existing unowned events remain in SQLite after migration but are not listed.

## Current limitations

- Analysis history is not stored; only calendar events are persisted.
- The app does not send email.
- Free Groq tiers are rate-limited; Ollama provides the local fallback.
- The development server and HTTP cookies are intended for local use, not
  production deployment without HTTPS and secure-cookie configuration.
