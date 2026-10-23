"""User accounts and password handling for SmartMail."""

import re
import sqlite3

from werkzeug.security import check_password_hash, generate_password_hash

import db as db_module

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD_LENGTH = 8
MAX_NAME_LENGTH = 80
MAX_EMAIL_LENGTH = 254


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
