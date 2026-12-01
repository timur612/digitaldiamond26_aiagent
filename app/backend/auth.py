import hashlib
import hmac
import secrets
import time

from .db.database import Database

SESSION_SECONDS = 8 * 60 * 60


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt if salt is not None else secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=2**16, r=8, p=2, maxmem=96 * 1024**2
    )
    return f"{salt.hex()}:{digest.hex()}"


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def login(db: Database, username: str, password: str) -> str | None:
    with db.connect() as connection:
        teacher = connection.execute(
            "SELECT id, password_hash FROM teachers WHERE username = ?", (username,)
        ).fetchone()
    stored = teacher["password_hash"] if teacher else "00" * 16 + ":" + "00" * 64
    salt = bytes.fromhex(stored.split(":", 1)[0])
    matches = hmac.compare_digest(hash_password(password, salt), stored)
    if not matches or teacher is None:
        return None
    token = secrets.token_urlsafe(32)
    with db.connect(write=True) as connection:
        now = int(time.time())
        connection.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
        connection.execute(
            "INSERT INTO sessions (token_hash, teacher_id, expires_at) VALUES (?, ?, ?)",
            (token_hash(token), teacher["id"], now + SESSION_SECONDS),
        )
    return token


def teacher_for_token(db: Database, token: str):
    with db.connect() as connection:
        return connection.execute(
            """SELECT teachers.id, teachers.username FROM sessions
               JOIN teachers ON teachers.id = sessions.teacher_id
               WHERE token_hash = ? AND expires_at > ?""",
            (token_hash(token), int(time.time())),
        ).fetchone()
