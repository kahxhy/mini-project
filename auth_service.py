"""User accounts and password handling for SmartMail."""

import hashlib
import hmac
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from werkzeug.security import check_password_hash, generate_password_hash

import db as db_module

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD_LENGTH = 8
MAX_NAME_LENGTH = 80
MAX_EMAIL_LENGTH = 254

RESET_CODE_LENGTH = 6
RESET_CODE_TTL_MINUTES = 10
RESET_CODE_MAX_ATTEMPTS = 5
RESET_RESEND_COOLDOWN_SECONDS = 60
RESET_CODE_ERRORS = {
    "invalid": "That reset code is incorrect. Please try again.",
    "expired": "That reset code has expired. Please request a new one.",
    "locked": "Too many incorrect attempts. Please request a new reset code.",
    "missing": "That reset code is incorrect. Please try again.",
}
_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class AuthError(ValueError):
    """Raised when registration or login input is invalid."""


def normalize_email(email):
    return str(email or "").strip().lower()


def validate_registration(full_name, email, password, confirm_password):
    name = str(full_name or "").strip()
    normalized_email = normalize_email(email)
    password = str(password or "")
    confirm_password = str(confirm_password or "")

    if len(name) < 2:
        raise AuthError("Please enter your full name (at least 2 characters).")
    if len(name) > MAX_NAME_LENGTH:
        raise AuthError(f"Full name must be {MAX_NAME_LENGTH} characters or fewer.")
    if not normalized_email or len(normalized_email) > MAX_EMAIL_LENGTH:
        raise AuthError("Please enter a valid email address.")
    if not EMAIL_PATTERN.match(normalized_email):
        raise AuthError("Please enter a valid email address.")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise AuthError(
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters long."
        )
    if password != confirm_password:
        raise AuthError("The two passwords do not match.")
    return name, normalized_email, password


def create_user(
    full_name, email, password, db_path=db_module.DB_PATH, confirm_password=None
):
    if confirm_password is None:
        confirm_password = password
    name, normalized_email, password = validate_registration(
        full_name, email, password, confirm_password
    )
    connection = db_module.get_connection(db_path)
    try:
        with connection:
            cursor = connection.execute(
                """
                INSERT INTO users (full_name, email, password_hash)
                VALUES (?, ?, ?)
                """,
                (name, normalized_email, generate_password_hash(password)),
            )
            return cursor.lastrowid
    except sqlite3.IntegrityError:
        raise AuthError(
            "An account with that email address already exists. Please sign in instead."
        ) from None
    finally:
        connection.close()


def get_user_by_email(email, db_path=db_module.DB_PATH):
    normalized_email = normalize_email(email)
    if not normalized_email:
        return None
    connection = db_module.get_connection(db_path)
    try:
        row = connection.execute(
            "SELECT * FROM users WHERE email = ?", (normalized_email,)
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        connection.close()


def get_user_by_id(user_id, db_path=db_module.DB_PATH):
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id < 1:
        return None
    connection = db_module.get_connection(db_path)
    try:
        row = connection.execute(
            "SELECT * FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        connection.close()


def authenticate(email, password, db_path=db_module.DB_PATH):
    user = get_user_by_email(email, db_path=db_path)
    if user is None or not check_password_hash(
        user["password_hash"], str(password or "")
    ):
        return None
    return user


def validate_new_password(password, confirm_password):
    password = str(password or "")
    confirm_password = str(confirm_password or "")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise AuthError(
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters long."
        )
    if password != confirm_password:
        raise AuthError("The two passwords do not match.")
    return password


def _utc_now():
    return datetime.now(timezone.utc)


def _format_timestamp(value):
    return value.astimezone(timezone.utc).strftime(_TIMESTAMP_FORMAT)


def _parse_timestamp(value):
    return datetime.strptime(str(value), _TIMESTAMP_FORMAT).replace(
        tzinfo=timezone.utc
    )


def _hash_reset_code(code):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        str(code).encode("utf-8"),
        salt.encode("ascii"),
        100_000,
    )
    return f"{salt}${digest.hex()}"


def _check_reset_code_hash(stored_hash, code):
    try:
        salt, expected = str(stored_hash).split("$", 1)
    except ValueError:
        return False
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        str(code).encode("utf-8"),
        salt.encode("ascii"),
        100_000,
    )
    return hmac.compare_digest(expected, digest.hex())


def _latest_reset_code(connection, user_id):
    return connection.execute(
        """
        SELECT * FROM password_reset_codes
        WHERE user_id = ? AND consumed_at IS NULL
        ORDER BY id DESC
        LIMIT 1
        """,
        (user_id,),
    ).fetchone()


def request_password_reset(email, db_path=db_module.DB_PATH, now=None):
    """Create a one-time reset code for a registered email.

    Returns ``None`` when the email is not registered so callers can keep the
    response indistinguishable from a successful request. Codes are stored
    hashed; only the caller receives the plain code to deliver.
    """
    user = get_user_by_email(email, db_path=db_path)
    if user is None:
        return None

    now_dt = now or _utc_now()
    connection = db_module.get_connection(db_path)
    try:
        latest = _latest_reset_code(connection, user["id"])
        if latest is not None:
            try:
                created_at = _parse_timestamp(latest["created_at"])
            except ValueError:
                created_at = None
            if created_at is not None:
                elapsed = (now_dt - created_at).total_seconds()
                if elapsed < RESET_RESEND_COOLDOWN_SECONDS:
                    retry_after = int(RESET_RESEND_COOLDOWN_SECONDS - elapsed) + 1
                    return {
                        "status": "cooldown",
                        "user": user,
                        "retry_after": retry_after,
                    }

        code = str(secrets.randbelow(10**RESET_CODE_LENGTH)).zfill(
            RESET_CODE_LENGTH
        )
        expires_at = now_dt + timedelta(minutes=RESET_CODE_TTL_MINUTES)

        with connection:
            connection.execute(
                """
                UPDATE password_reset_codes
                SET consumed_at = ?
                WHERE user_id = ? AND consumed_at IS NULL
                """,
                (_format_timestamp(now_dt), user["id"]),
            )
            connection.execute(
                """
                INSERT INTO password_reset_codes
                    (user_id, code_hash, expires_at, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    user["id"],
                    _hash_reset_code(code),
                    _format_timestamp(expires_at),
                    _format_timestamp(now_dt),
                ),
            )
        return {
            "status": "sent",
            "user": user,
            "code": code,
            "expires_at": expires_at,
        }
    finally:
        connection.close()


def verify_password_reset_code(email, code, db_path=db_module.DB_PATH, now=None):
    """Check a reset code without consuming it.

    Returns a dict with ``status`` set to ok, invalid, expired, or locked.
    Wrong guesses increment the stored attempt counter.
    """
    user = get_user_by_email(email, db_path=db_path)
    if user is None:
        return {"status": "invalid"}

    now_dt = now or _utc_now()
    connection = db_module.get_connection(db_path)
    try:
        row = _latest_reset_code(connection, user["id"])
        if row is None:
            return {"status": "invalid"}
        try:
            expired = _parse_timestamp(row["expires_at"]) <= now_dt
        except ValueError:
            expired = True
        if expired:
            return {"status": "expired"}
        if row["attempts"] >= RESET_CODE_MAX_ATTEMPTS:
            return {"status": "locked"}

        supplied = str(code or "").strip()
        if not _check_reset_code_hash(row["code_hash"], supplied):
            attempts = row["attempts"] + 1
            with connection:
                connection.execute(
                    "UPDATE password_reset_codes SET attempts = ? WHERE id = ?",
                    (attempts, row["id"]),
                )
            if attempts >= RESET_CODE_MAX_ATTEMPTS:
                return {"status": "locked", "attempts_remaining": 0}
            return {
                "status": "invalid",
                "attempts_remaining": RESET_CODE_MAX_ATTEMPTS - attempts,
            }

        return {
            "status": "ok",
            "user_id": user["id"],
            "code_id": row["id"],
        }
    finally:
        connection.close()


def reset_password_with_code(
    email,
    code,
    new_password,
    confirm_password,
    db_path=db_module.DB_PATH,
    now=None,
):
    """Verify a reset code, store the new password hash, and consume the code."""
    password = validate_new_password(new_password, confirm_password)
    verification = verify_password_reset_code(
        email, code, db_path=db_path, now=now
    )
    if verification["status"] != "ok":
        raise AuthError(
            RESET_CODE_ERRORS.get(verification["status"], RESET_CODE_ERRORS["invalid"])
        )

    now_dt = now or _utc_now()
    connection = db_module.get_connection(db_path)
    try:
        with connection:
            connection.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (generate_password_hash(password), verification["user_id"]),
            )
            connection.execute(
                """
                UPDATE password_reset_codes
                SET consumed_at = ?
                WHERE user_id = ? AND consumed_at IS NULL
                """,
                (_format_timestamp(now_dt), verification["user_id"]),
            )
        return verification["user_id"]
    finally:
        connection.close()
