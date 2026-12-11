from core import EDITABLE, PREFIX, fail

VOICE_SQL = '''SELECT v.*, o.name AS owner_name, a.name AS assignee_name, selected.frames AS selected_frames
    FROM voices v JOIN users o ON o.id=v.owner LEFT JOIN users a ON a.id=v.assignee
    LEFT JOIN take_revisions selected ON selected.take_id=v.active_take_id AND selected.version=v.active_take_version'''
TAKE_SQL = '''SELECT t.*, o.name AS owner_name, r.name, r.start_ms, r.end_ms, r.frames, r.object_key
    FROM takes t JOIN users o ON o.id=t.owner JOIN take_revisions r ON r.take_id=t.id AND r.version=t.version'''


def media(path):
    url = PREFIX+path
    return {'playbackUrl':url,'downloadUrl':url+'?download=true','expiresAt':None}


def can_process(user, v):
    return user['role']=='admin' or user['id']==(v['assignee'] or v['owner'])


def can_read(user, v):
    return user['role']=='admin' or user['id'] in (v['owner'],v['assignee'])


def edit_access(user,v):
    if not can_process(user,v):
        fail(403,'FORBIDDEN','Only the current editor can process this voice')
    if v['status'] not in EDITABLE:
        fail(409,'VOICE_LOCKED','Voice is not editable in its current state')


def get_voice(conn, user, ident, lock=False):
    v = conn.execute(VOICE_SQL+' WHERE v.id=%s'+(' FOR UPDATE OF v' if lock else ''),(ident,)).fetchone()
    if not v or not can_read(user,v):
        fail(404,'VOICE_NOT_FOUND','Voice not found')
    return v


def take_access(user,v,t):
    if user['role'] != 'admin' and t['owner'] != user['id']:
        fail(403,'FORBIDDEN','Only your own take can be edited or submitted')


def get_take(conn,v,ident):
    t = conn.execute(TAKE_SQL+' WHERE t.voice_id=%s AND t.id=%s',(v['id'],ident)).fetchone()
    if not t:
        fail(404,'TAKE_NOT_FOUND','Take not found')
    return t


def stamp(t):
    from datetime import timezone
    return t.astimezone(timezone.utc).isoformat().replace('+00:00','Z')


def voice_json(user,v):
    base = f'/voices/{v["id"]}'
    original = media(base+'/media/original')
    selected = None
    if v['active_take_id']:
        vid, rev = v['active_take_id'], str(v['active_take_version'])
        selected = {'takeId':vid,'version':rev,'duration':v['selected_frames']/48000,
                    'media':media(f'{base}/takes/{vid}/media/{rev}')}
    elif v['status'] in ('audioReview','audioApproved','audioReturned'):
        selected = {'takeId':None,'version':None,'duration':v['frames']/48000,'media':original}
    can_edit = v['status'] in EDITABLE and can_process(user,v)
    return dict(id=v['id'],name=v['name'],owner={'id':v['owner'],'name':v['owner_name']},
        workAssignee={'id':v['assignee'],'name':v['assignee_name']} if v['assignee'] else None,
        status=v['status'],duration=v['frames']/48000,media=original,activeTakeId=v['active_take_id'],
        selectedAudio=selected,reviewNote=v['review_note'],version=str(v['version']),
        createdAt=stamp(v['created_at']),updatedAt=stamp(v['updated_at']),
        actions=dict(canCreateTake=can_edit,canSubmitOriginal=can_edit,
                     canReview=user['role']=='admin' and v['status']=='audioReview'))


def take_json(user,v,t):
    version = str(t['version'])
    can_edit = v['status'] in EDITABLE and can_process(user,v) and (user['role']=='admin' or t['owner']==user['id'])
    return dict(id=t['id'],voiceId=v['id'],owner={'id':t['owner'],'name':t['owner_name']},
                name=t['name'], start=t['start_ms']/1000,end=t['end_ms']/1000,duration=t['frames']/48000,
                format='wav',media=media(f'/voices/{v["id"]}/takes/{t["id"]}/media/{version}'),version=version,
                createdAt=stamp(t['created_at']),updatedAt=stamp(t['updated_at']),
                actions=dict(canEdit=can_edit,canSubmit=can_edit))


def touch(conn,voice):
    conn.execute('UPDATE voices SET version=version+1,updated_at=statement_timestamp() WHERE id=%s',(voice,))
