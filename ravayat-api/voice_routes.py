from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, Header, Path, Query, Request, Response, UploadFile

from audio import RATE, audio_slot, deliver, discard, inspect_upload, processor, reference, store
from core import auth, db, fail
from helpers import audit, find_text, idem, page, precondition, record, seek, text, uid
from models import Page, Review, Status, Submit, Take, Trim, Voice
from resources import VOICE_SQL, TAKE_SQL, edit_access, get_take, get_voice, take_access, take_json, touch, voice_json

router = APIRouter(prefix='/voices', tags=['voices'])
Key = Annotated[str, Header(alias='Idempotency-Key', min_length=1,max_length=128)]
Version = Annotated[str, Header(alias='If-Match')]
VoiceVersion = Annotated[str, Header(alias='X-Voice-If-Match')]
Limit = Annotated[int, Query(ge=1,le=100)]
Search = Annotated[str, Query(max_length=200)]
Cursor = Annotated[str | None, Query(max_length=4096)]


@router.get('',response_model=Page[Voice])
def voices(request: Request, scope: Literal['visible','mine','assigned']='visible', status: Status | None=None,
           q: Search='', cursor: Cursor=None, limit: Limit=30):
    with db() as conn:
        u = auth(conn,request)
        binding = ['/voices',scope,status,q.strip()]
        where, args = seek(cursor,binding,('v.created_at','v.id'))
        if scope == 'mine':
            where += ' AND v.owner=%s'
            args.append(u['id'])
        elif scope == 'assigned':
            where += ' AND v.assignee=%s'
            args.append(u['id'])
        elif u['role'] != 'admin':
            where += ' AND (v.owner=%s OR v.assignee=%s)'
            args += [u['id'],u['id']]
        if status:
            where += ' AND v.status=%s'
            args.append(status)
        if q.strip():
            where += " AND v.name ILIKE %s ESCAPE '!'"
            args.append(find_text(q))
        rows = conn.execute(VOICE_SQL+' WHERE true'+where+' ORDER BY v.created_at DESC,v.id DESC LIMIT %s', (*args,limit+1)).fetchall()
        return page(rows,limit,binding,lambda row:voice_json(u,row))


async def check_form(request: Request):
    form = await request.form()
    keys = [k for k,_ in form.multi_items()]
    if any(k not in ('file','name') for k in keys) or len(keys)!=len(set(keys)):
        fail(422,'INVALID_FIELDS','Only one file and an optional name are accepted')


@router.post('',status_code=201,response_model=Voice,dependencies=[Depends(check_form)])
def upload(request: Request, key: Key, file: Annotated[UploadFile, File()],
           name: Annotated[str | None, Form(max_length=200)]=None):
    with db() as conn:
        u = auth(conn,request,mutate=True)
        kind,size,checksum = inspect_upload(file.file)
        filename = ''.join(c for c in (file.filename or 'audio').replace('\\','/').split('/')[-1] if ord(c)>=32 and ord(c)!=127).strip()[:200] or 'audio'
        title = text(name,'name') if name and name.strip() else filename
        addr,replay = idem(conn,request,u,[checksum,filename,title])
        if replay is not None:
            return replay
        ident = uid()
        original_key, ref_key = f'voices/{ident}/original',f'voices/{ident}/reference.wav'
        with audio_slot(), processor('/v1/normalize',file.file,size) as (wav,wav_size,frames):
            try:
                store(original_key,file.file,size,kind)
                store(ref_key,wav,wav_size,'audio/wav')
                auth(conn,request,mutate=True)
                conn.execute('''INSERT INTO voices(id,name,owner,original_key,original_type,original_filename,reference_key,frames)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)''',(ident,title,u['id'],original_key,kind,filename,ref_key,frames))
                audit(conn,request,u,'voice.upload',ident,version='1')
                item = voice_json(u,get_voice(conn,u,ident))
                record(conn,addr,item)
            except Exception:
                discard(original_key,ref_key)
                raise
        return item


@router.get('/{voiceId}',response_model=Voice)
def detail(request: Request, response: Response, voiceId: str):
    with db() as conn:
        u = auth(conn,request)
        item = voice_json(u,get_voice(conn,u,voiceId))
        response.headers['ETag'] = f'"{item["version"]}"'
        return item


@router.get('/{voiceId}/takes',response_model=Page[Take])
def takes(request: Request, voiceId: str, cursor: Cursor=None, limit: Limit=30):
    with db() as conn:
        u = auth(conn,request)
        v = get_voice(conn,u,voiceId)
        binding = ['/takes',voiceId]
        where,args = seek(cursor,binding,('t.created_at','t.id'))
        rows = conn.execute(TAKE_SQL+' WHERE t.voice_id=%s'+where+' ORDER BY t.created_at DESC,t.id DESC LIMIT %s',
                            (voiceId,*args,limit+1)).fetchall()
        return page(rows,limit,binding,lambda row:take_json(u,v,row))


def trim_ms(data,frames):
    def millis(s):
        return int((Decimal(str(s))*1000).to_integral_value(rounding=ROUND_HALF_UP))
    if data.start >= data.end or Decimal(str(data.end)) > Decimal(frames)/RATE + Decimal('0.000000001'):
        fail(422,'INVALID_TRIM_RANGE','Trim must be within the voice and start must precede end')
    start,end = millis(data.start),min(millis(data.end),frames//48)
    if end <= start:
        fail(422,'INVALID_TRIM_RANGE','Trim must contain at least one millisecond')
    return start,end


def save_trim(request,response,voiceId,data,takeId=None):
    with db() as conn:
        u = auth(conn,request,mutate=True)
        v = get_voice(conn,u,voiceId,lock=True)
        addr = None
        if takeId is None:
            addr,replay = idem(conn,request,u,data.model_dump())
            if replay is not None:
                return replay
        edit_access(u,v)
        precondition(request,v['version'],'X-Voice-If-Match' if takeId else 'If-Match')
        if takeId:
            t = get_take(conn,v,takeId)
            take_access(u,v,t)
            precondition(request,t['version'])
            version = t['version']+1
        else:
            version = 1
        ident = takeId or uid()
        name = text(data.name,'name')
        start,end = trim_ms(data,v['frames'])
        object_key = f'voices/{voiceId}/takes/{ident}/{uid()}.wav'
        with audio_slot(), reference(v['reference_key']) as (src,size), processor('/v1/render',src,size,
                    {'start_ms':start,'end_ms':end}) as (wav,wav_size,frames):
            if frames != (end-start)*48:
                fail(502,'INVALID_PROCESSOR_OUTPUT','Clip does not match the requested trim')
            try:
                store(object_key,wav,wav_size,'audio/wav')
                auth(conn,request,mutate=True)
                if takeId:
                    conn.execute('UPDATE takes SET version=%s,updated_at=statement_timestamp() WHERE id=%s',(version,ident))
                else:
                    conn.execute('INSERT INTO takes(id,voice_id,owner) VALUES (%s,%s,%s)',(ident,voiceId,u['id']))
                conn.execute('''INSERT INTO take_revisions(take_id,version,name,start_ms,end_ms,frames,object_key)
                        VALUES (%s,%s,%s,%s,%s,%s,%s)''',(ident,version,name,start,end,frames,object_key))
                touch(conn,voiceId)
                audit(conn,request,u,'take.edit' if takeId else 'take.create',ident,voiceId=voiceId,version=str(version))
                item = take_json(u,v,get_take(conn,v,ident))
                if addr:
                    record(conn,addr,item)
            except Exception:
                discard(object_key)
                raise
        response.headers['X-Voice-Version'] = str(v['version']+1)
        response.headers['ETag'] = f'"{version}"'
        return item


@router.post('/{voiceId}/takes',status_code=201,response_model=Take)
def create_take(request: Request,response: Response,voiceId: str,data: Trim,key: Key,version: Version):
    return save_trim(request,response,voiceId,data)


@router.put('/{voiceId}/takes/{takeId}',response_model=Take)
def update_take(request: Request,response: Response,voiceId: str,takeId: str,data: Trim,version: Version,voice_version: VoiceVersion):
    return save_trim(request,response,voiceId,data,takeId)


def transition(request,voiceId,data,review=False):
    with db() as conn:
        u = auth(conn,request,mutate=True,admin=review)
        v = get_voice(conn,u,voiceId,lock=True)
        addr,replay = idem(conn,request,u,data.model_dump())
        if replay is not None:
            return replay
        precondition(request,v['version'])
        if review:
            if v['status']!='audioReview':
                fail(409,'NOT_IN_REVIEW','Voice is not awaiting review')
            note = (data.note or '').strip() or None
            if data.decision=='return' and not note:
                fail(422,'RETURN_NOTE_REQUIRED','Provide a note for returned work')
            if note:
                text(note,'note')
            status = 'audioApproved' if data.decision=='approve' else 'audioReturned'
            take_id,take_version = v['active_take_id'],v['active_take_version']
        else:
            edit_access(u,v)
            take_id,take_version = data.takeId,None
            if take_id is not None:
                t = get_take(conn,v,take_id)
                take_access(u,v,t)
                take_version = t['version']
            status,note = 'audioReview',None
        conn.execute('''UPDATE voices SET status=%s,review_note=%s,active_take_id=%s,active_take_version=%s,
                 version=version+1,updated_at=statement_timestamp() WHERE id=%s''',(status,note,take_id,take_version,voiceId))
        audit(conn,request,u,'voice.review' if review else 'voice.submit',voiceId,fromStatus=v['status'],toStatus=status,
              takeId=take_id,takeVersion=str(take_version) if take_version else None,note=note,voiceVersion=str(v['version']+1))
        item = voice_json(u,get_voice(conn,u,voiceId))
        record(conn,addr,item)
        return item


@router.post('/{voiceId}/submit',response_model=Voice)
def submit(request: Request,voiceId: str,data: Submit,key: Key,version: Version):
    return transition(request,voiceId,data)


@router.post('/{voiceId}/review',response_model=Voice)
def review(request: Request,voiceId: str,data: Review,key: Key,version: Version):
    return transition(request,voiceId,data,True)


@router.get('/{voiceId}/media/original',response_class=Response,
            responses={200:{'content':{'audio/*':{}}},206:{'description':'Partial content'}})
@router.head('/{voiceId}/media/original',response_class=Response,
             responses={206:{'description':'Partial content'}})
def original(request: Request,voiceId: str,download: bool=False):
    with db() as conn:
        u = auth(conn,request)
        v = get_voice(conn,u,voiceId)
    return deliver(request,v['original_key'],v['original_type'],v['original_filename'],download)


@router.get('/{voiceId}/takes/{takeId}/media/{revision}',response_class=Response,
            responses={200:{'content':{'audio/wav':{}}},206:{'description':'Partial content'}})
@router.head('/{voiceId}/takes/{takeId}/media/{revision}',response_class=Response,
             responses={206:{'description':'Partial content'}})
def clip(request: Request,voiceId: str,takeId: str,revision: Annotated[int,Path(ge=1,le=9223372036854775807)],download: bool=False):
    with db() as conn:
        u = auth(conn,request)
        v = get_voice(conn,u,voiceId)
        r = conn.execute('''SELECT r.name,r.object_key FROM take_revisions r JOIN takes t ON t.id=r.take_id
            WHERE t.voice_id=%s AND t.id=%s AND r.version=%s''',(v['id'],takeId,revision)).fetchone()
        if not r:
            fail(404,'TAKE_NOT_FOUND','Take revision not found')
    return deliver(request,r['object_key'],'audio/wav',r['name']+'.wav',download)
