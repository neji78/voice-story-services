import re
import secrets

from fastapi import APIRouter, Request, Response
from core import EDITABLE, PASSWORDS, auth, db, fail
from helpers import audit, find_text, idem, page, seek, text, uid, username
from models import Assignment, AssignmentPage, AssignmentResult, CredentialResult, Member, NewMember, Page
from resources import VOICE_SQL, get_voice, voice_json
from voice_routes import Cursor, Key, Limit, Search
from typing import Literal

router = APIRouter(prefix='/members',tags=['members'])


def member_json(m):
    return {k:m[k] for k in ('id','name','role','username','active')}


def member(conn,ident,lock=''):
    row = conn.execute("SELECT * FROM users WHERE id=%s AND role='member' AND active"+lock,(ident,)).fetchone()
    if not row:
        fail(404,'MEMBER_NOT_FOUND','Active member not found')
    return row


@router.get('',response_model=Page[Member])
def members(request: Request,q: Search='',cursor: Cursor=None,limit: Limit=30):
    with db() as conn:
        auth(conn,request,admin=True)
        binding = ['/members',q.strip()]
        where,args = seek(cursor,binding)
        if q.strip():
            where += " AND (name ILIKE %s ESCAPE '!' OR username ILIKE %s ESCAPE '!')"
            args += [find_text(q),find_text(q)]
        rows = conn.execute("SELECT * FROM users WHERE role='member' AND active"+where+
                            ' ORDER BY created_at DESC,id DESC LIMIT %s',(*args,limit+1)).fetchall()
        return page(rows,limit,binding,member_json)


@router.post('',status_code=201,response_model=CredentialResult)
def create_member(data: NewMember,request: Request,key: Key):
    with db() as conn:
        u = auth(conn,request,mutate=True,admin=True)
        ident,login,n = uid(),username(data.username),text(data.name,'name')
        idem(conn,request,u,[login,n],credentials=True)
        password = secrets.token_urlsafe(24)
        row = conn.execute('''INSERT INTO users(id,name,username,role,password,temp_until)
            VALUES (%s,%s,%s,'member',%s,statement_timestamp()+interval '24 hours')
            ON CONFLICT(username) DO NOTHING RETURNING *''',(ident,n,login,PASSWORDS.hash(password))).fetchone()
        if not row:
            fail(409,'USERNAME_TAKEN','Username is already reserved')
        audit(conn,request,u,'member.create',ident)
        return {'member':member_json(row),'temporaryPassword':password}


@router.post('/{memberId}/reset-password',response_model=CredentialResult)
def reset_member(memberId: str,request: Request,key: Key):
    with db() as conn:
        u = auth(conn,request,mutate=True,admin=True)
        row = member(conn,memberId,' FOR UPDATE')
        idem(conn,request,u,[memberId],credentials=True)
        password = secrets.token_urlsafe(24)
        conn.execute("UPDATE users SET password=%s,temp_until=statement_timestamp()+interval '24 hours' WHERE id=%s",
                     (PASSWORDS.hash(password),memberId))
        conn.execute('DELETE FROM sessions WHERE user_id=%s',(memberId,))
        audit(conn,request,u,'member.reset_password',memberId)
        return {'member':member_json(row),'temporaryPassword':password}


@router.delete('/{memberId}',status_code=204)
def deactivate(memberId: str,request: Request):
    with db() as conn:
        u = auth(conn,request,mutate=True,admin=True)
        member(conn,memberId,' FOR UPDATE')
        conn.execute('UPDATE users SET active=false,assignment_revision=assignment_revision+1 WHERE id=%s',(memberId,))
        conn.execute('DELETE FROM sessions WHERE user_id=%s',(memberId,))
        released = conn.execute('''UPDATE voices SET assignee=NULL,version=version+1,updated_at=statement_timestamp()
            WHERE assignee=%s RETURNING id''',(memberId,)).fetchall()
        audit(conn,request,u,'member.deactivate',memberId,released=[r['id'] for r in released])
    return Response(status_code=204)


@router.get('/{memberId}/voice-assignments',response_model=AssignmentPage)
def assignments(request: Request,memberId: str,view: Literal['assigned','eligible']='assigned',q: Search='',
                cursor: Cursor=None,limit: Limit=30):
    with db() as conn:
        u = auth(conn,request,admin=True)
        m = member(conn,memberId,' FOR SHARE')
        binding = ['/assignments',memberId,view,q.strip()]
        where,args = seek(cursor,binding,('v.created_at','v.id'))
        if view=='assigned':
            where += ' AND v.assignee=%s'
        else:
            where += " AND v.assignee IS NULL AND v.owner<>%s AND v.status IN ('draft','audioReturned')"
        args.append(memberId)
        if q.strip():
            where += " AND v.name ILIKE %s ESCAPE '!'"
            args.append(find_text(q))
        rows = conn.execute(VOICE_SQL+' WHERE true'+where+' ORDER BY v.created_at DESC,v.id DESC LIMIT %s',(*args,limit+1)).fetchall()
        result = page(rows,limit,binding,lambda r:dict(voice_json(u,r),locked=r['status'] not in EDITABLE))
        return dict(result,revision=str(m['assignment_revision']))


@router.patch('/{memberId}/voice-assignments',response_model=AssignmentResult)
def patch_assignments(memberId: str,data: Assignment,request: Request):
    with db() as conn:
        u = auth(conn,request,mutate=True,admin=True)
        m = member(conn,memberId,' FOR UPDATE')
        version = m['assignment_revision']
        if str(version) != data.expectedRevision:
            fail(409,'STALE_ASSIGNMENT_REVISION','Assignments changed; reload before retrying')
        all_ids = data.addVoiceIds+data.removeVoiceIds
        if len(set(all_ids))!=len(all_ids) or any(not re.fullmatch(r'[0-9a-f-]{36}', ident) for ident in all_ids):
            fail(422,'INVALID_ASSIGNMENT_DELTA','Provide distinct voice IDs')
        add = set(data.addVoiceIds)
        for ident in sorted(all_ids):
            v = get_voice(conn,u,ident,lock=True)
            assignable = v['status'] in EDITABLE
            if ident in add:
                assignable &= v['assignee'] is None and v['owner'] != memberId
            else:
                assignable &= v['assignee'] == memberId
            if not assignable:
                fail(409,'ASSIGNMENT_CONFLICT','One or more voices cannot be reassigned')
            conn.execute('UPDATE voices SET assignee=%s,version=version+1,updated_at=statement_timestamp() WHERE id=%s',
                         (memberId if ident in add else None,ident))
        if all_ids:
            conn.execute('UPDATE users SET assignment_revision=assignment_revision+1 WHERE id=%s',(memberId,))
            version += 1
            audit(conn,request,u,'member.assignments',memberId,added=data.addVoiceIds,removed=data.removeVoiceIds,revision=str(version))
        return {'revision':str(version),'changedVoices':[voice_json(u,get_voice(conn,u,i)) for i in all_ids]}
