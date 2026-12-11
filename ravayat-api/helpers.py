import base64
import binascii
import hashlib
import json
import re
from datetime import datetime
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from core import fail


def uid():
    return str(uuid4())


def text(value, field):
    value = value.strip()
    if not value or any(ord(c) < 32 and c not in '\n\t' for c in value):
        fail(422, 'INVALID_FIELDS', f'Invalid {field}')
    return value


def valid_username(value):
    return bool(re.fullmatch(r'[a-z0-9][a-z0-9_.+@-]{0,159}', value, re.ASCII))


def username(value):
    value = value.strip().lower()
    if not valid_username(value):
        fail(422, 'INVALID_FIELDS', 'Use an ASCII username or email')
    return value


def audit(conn, request, user, action, target, **data):
    conn.execute('INSERT INTO audit(actor,action,target,details,request_id) VALUES (%s,%s,%s,%s,%s)',
                 (user['id'],action,target,Jsonb(data),request.state.request_id))


def precondition(request, current, header='If-Match'):
    provided = request.headers.get(header)
    if provided is None:
        fail(428, 'PRECONDITION_REQUIRED', f'{header} is required')
    if provided != f'"{current}"':
        fail(412, 'STALE_VERSION', 'Resource version has changed; reload and retry')


def idem(conn, request, user, payload, *, credentials=False):
    key = request.headers.get('Idempotency-Key','')
    if not re.fullmatch(r'[a-zA-Z0-9_.:-]{1,128}', key):
        fail(400, 'INVALID_IDEMPOTENCY_KEY', 'Supply a valid Idempotency-Key header')
    addr = (user['id'], request.url.path, key)
    mark = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
    conn.execute('''DELETE FROM idempotency WHERE actor=%s AND route=%s AND key=%s
        AND created_at < now()-interval '24 hours' ''', addr)
    fresh = conn.execute('''INSERT INTO idempotency(actor,route,key,fingerprint) VALUES (%s,%s,%s,%s)
        ON CONFLICT DO NOTHING RETURNING key''', (*addr,mark)).fetchone()
    if fresh:
        return addr, None
    old = conn.execute('SELECT fingerprint, body FROM idempotency WHERE actor=%s AND route=%s AND key=%s', addr).fetchone()
    if old['fingerprint'] != mark:
        fail(409, 'IDEMPOTENCY_CONFLICT', 'This key was already used for a different request')
    if credentials:
        fail(409, 'CREDENTIAL_NOT_REPLAYABLE', 'Already completed; reset the member password if necessary')
    return addr, old['body']


def record(conn, addr, resource):
    conn.execute('UPDATE idempotency SET body=%s WHERE actor=%s AND route=%s AND key=%s', (Jsonb(resource), *addr))


def seek(cursor, binding, cols=('created_at','id')):
    if not cursor:
        return '', []
    try:
        tag, stamp, ident = json.loads(base64.b64decode(cursor+'='*(-len(cursor)%4), altchars=b'-_', validate=True))
        if tag != binding:
            raise ValueError()
        date = datetime.fromisoformat(stamp)
        if date.utcoffset() is None:
            raise ValueError()
        ident = str(UUID(ident))
    except (ValueError, TypeError, binascii.Error, AttributeError):
        fail(400,'INVALID_CURSOR','Invalid cursor for this list')
    return f' AND ({cols[0]}, {cols[1]}) < (%s,%s)', [date,ident]


def page(rows, limit, binding, mapper):
    spill = len(rows) > limit
    rows = rows[:limit]
    cursor = None
    if spill:
        last = rows[-1]
        cursor = base64.urlsafe_b64encode(json.dumps([binding,last['created_at'].isoformat(),last['id']]).encode()).decode().rstrip('=')
    return {'items':[mapper(row) for row in rows], 'nextCursor':cursor}


def find_text(q):
    if '\x00' in q:
        fail(422, 'INVALID_FIELDS', 'Invalid search term')
    return '%' + q.strip().replace('!','!!').replace('%','!%').replace('_','!_') + '%'
