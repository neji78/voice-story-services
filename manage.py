"""Backend-only provisioning and maintenance. Run with the API database settings."""
import argparse
from getpass import getpass
from io import BytesIO
import sys
from pathlib import Path

API_DIR = Path(__file__).resolve().parent / 'ravayat-api'
sys.path.insert(0, str(API_DIR))
from uuid import uuid4
import wave

from core import PASSWORDS, db, migrate
from helpers import uid, valid_username


def create_admin(login, name, password):
    login = login.strip().lower()
    name = name.strip()
    if not valid_username(login) or not name or len(name) > 200 or any(ord(c) < 32 for c in name):
        raise ValueError('Use a valid ASCII username and a display name of at most 200 characters.')
    if not 12 <= len(password) <= 256 or not password.strip():
        raise ValueError('Use a password of 12–256 characters.')
    with db() as conn:
        row = conn.execute('''INSERT INTO users(id,name,username,role,password)
            VALUES (%s,%s,%s,'admin',%s) ON CONFLICT(username) DO NOTHING RETURNING id''',
            (uid(), name, login, PASSWORDS.hash(password))).fetchone()
        if not row:
            raise ValueError('Username is already reserved; no account was modified.')
    return row['id']


def prune():
    with db() as conn:
        statements = (
            "DELETE FROM sessions WHERE seen_at < now()-interval '1 hour' OR created_at < now()-interval '24 hours'",
            "DELETE FROM idempotency WHERE created_at < now()-interval '24 hours'",
            'DELETE FROM login_limits WHERE expires < now()',
        )
        return [conn.execute(statement).rowcount for statement in statements]


def preflight():
    from audio import bucket, processor, s3

    def check(stage, run):
        try:
            run()
        except Exception as exc:
            detail = getattr(exc, 'detail', None)
            code = detail.get('code') if isinstance(detail, dict) else type(exc).__name__
            raise SystemExit(f'{stage}: failed ({code}); check server configuration and service logs.') from None
        print(f'{stage}: OK', flush=True)

    def database():
        with db() as conn:
            tables = ('users', 'sessions', 'login_limits', 'voices', 'takes', 'take_revisions', 'audit', 'idempotency')
            row = conn.execute('SELECT bool_and(to_regclass(t) IS NOT NULL) AS ready FROM unnest(%s::text[]) AS t',
                               (list(tables),)).fetchone()
            if not row['ready']:
                raise ValueError('Run migrate first.')

    def audio():
        source = BytesIO()
        with wave.open(source, 'wb') as wav:
            wav.setparams((1, 2, 48000, 0, 'NONE', 'not compressed'))
            wav.writeframes(b'\x00\x00' * 4800)
        with processor('/v1/normalize', source, source.getbuffer().nbytes) as (ref, size, frames):
            if frames != 4800:
                raise ValueError('Unexpected normalized frame count.')
            with processor('/v1/render', ref, size, {'start_ms': 10, 'end_ms': 30}) as (_, _, frames):
                if frames != 960:
                    raise ValueError('Unexpected clip frame count.')

    def storage():
        params = {'Bucket': bucket(), 'Key': f'voices/_preflight/{uuid4().hex}'}
        client = s3()
        payload = b'ravayat-preflight'
        client.put_object(**params, Body=payload)
        try:
            if client.head_object(**params)['ContentLength'] != len(payload):
                raise ValueError('Unexpected S3 object length.')
            result = client.get_object(**params, Range='bytes=0-2')
            body = result['Body']
            try:
                if result['ResponseMetadata']['HTTPStatusCode'] != 206 or body.read() != b'rav':
                    raise ValueError('Unexpected S3 range response.')
            finally:
                body.close()
        finally:
            client.delete_object(**params)

    check('PostgreSQL schema (run migrate first)', database)
    check('audio-ingest normalize/render', audio)
    check('S3 put/head/range/delete', storage)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('migrate')
    commands.add_parser('preflight')
    commands.add_parser('prune')
    admin = commands.add_parser('create-admin')
    admin.add_argument('--username', required=True)
    admin.add_argument('--name', required=True)
    args = parser.parse_args()
    if args.command == 'migrate':
        migrate()
        print('Schema installed.')
    elif args.command == 'preflight':
        preflight()
    elif args.command == 'prune':
        sessions, keys, counters = prune()
        print(f'Removed {sessions} expired sessions, {keys} idempotency records and {counters} login counters.')
    else:
        if not sys.stdin.isatty():
            parser.error('Admin provisioning requires an interactive terminal.')
        password = getpass('Password: ')
        if password != getpass('Repeat password: '):
            parser.error('Passwords do not match.')
        try:
            print('Created admin:', create_admin(args.username, args.name, password))
        except ValueError as exc:
            parser.error(str(exc))


if __name__ == '__main__':
    main()
