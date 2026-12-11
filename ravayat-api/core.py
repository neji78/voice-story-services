import os
import hashlib
import secrets
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import HTTPException

PASSWORDS = PasswordHasher()
COOKIE = 'ravayat_session'
PREFIX = '/api/v1'
EDITABLE = ('draft', 'audioReturned')
MAX_UPLOAD = 25 * 1024**2
MAX_SECONDS = int(os.getenv('MAX_AUDIO_SECONDS', '600'))
IDLE = 3600
LIFETIME = 86400


def fail(status, code, message, headers=None):
    raise HTTPException(status, {'code': code, 'message': message}, headers=headers)


@contextmanager
def db():
    with psycopg.connect(os.environ['DATABASE_URL'], row_factory=dict_row, connect_timeout=5) as conn:
        yield conn


def migrate():
    with db() as conn:
        conn.execute('SELECT pg_advisory_xact_lock(725022057)')
        conn.execute(Path(__file__).with_name('schema.sql').read_text())


def same_origin(request):
    if request.headers.get('origin') != os.environ['PUBLIC_ORIGIN'].rstrip('/'):
        fail(403, 'INVALID_ORIGIN', 'Request origin is not allowed')


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def auth(conn, request, *, mutate=False, admin=False, temporary=False, exclusive=False):
    token = request.cookies.get(COOKIE, '')
    if not token or len(token) > 128:
        fail(401, 'NOT_AUTHENTICATED', 'Sign in required')
    session_key = digest(token)
    suffix = ' FOR UPDATE OF u' if exclusive else ' FOR SHARE OF u' if mutate else ''
    user = conn.execute('''SELECT u.*, s.csrf, s.token AS session_key, s.seen_at FROM sessions s
        JOIN users u ON u.id=s.user_id WHERE s.token=%s AND u.active
        AND s.seen_at > now()-make_interval(secs=>%s)
        AND s.created_at > now()-make_interval(secs=>%s)
        AND (u.temp_until IS NULL OR u.temp_until > now())''' + suffix,
        (session_key, IDLE, LIFETIME)).fetchone()
    if not user:
        fail(401, 'NOT_AUTHENTICATED', 'Sign in required')
    if mutate:
        # Serialize with deactivation/reset via the user lock, and observe any session revocation.
        if not conn.execute('SELECT 1 FROM sessions WHERE token=%s', (session_key,)).fetchone():
            fail(401, 'NOT_AUTHENTICATED', 'Sign in required')
        same_origin(request)
        if not secrets.compare_digest(user['csrf'].encode(), request.headers.get('X-CSRF-Token', '').encode()):
            fail(403, 'INVALID_CSRF', 'CSRF token is missing or invalid')
    if user['temp_until'] and not temporary:
        fail(403, 'PASSWORD_CHANGE_REQUIRED', 'Change the temporary password first')
    if admin and user['role'] != 'admin':
        fail(403, 'FORBIDDEN', 'Administrator access is required')
    conn.execute('''UPDATE sessions SET seen_at=statement_timestamp() WHERE token=%s
        AND seen_at < statement_timestamp()-interval '1 minute' ''', (session_key,))
    return user


def new_session(conn, response, uid):
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    conn.execute('INSERT INTO sessions(token,user_id,csrf) VALUES (%s,%s,%s)', (digest(token),uid,csrf))
    response.set_cookie(COOKIE, token, httponly=True, secure=os.getenv('COOKIE_SECURE','true') != 'false',
                        samesite='lax', path=PREFIX, max_age=LIFETIME)
    return csrf


def verify(hashed, password):
    try:
        return PASSWORDS.verify(hashed, password)
    except VerificationError:
        return False
