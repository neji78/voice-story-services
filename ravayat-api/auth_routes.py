import os
import secrets
from fastapi import APIRouter, Request, Response
from core import PASSWORDS, COOKIE, PREFIX, auth, db, digest, fail, new_session, same_origin, verify
from helpers import uid, valid_username
from models import AuthResult, ChangePassword, Login

router = APIRouter(prefix='/auth',tags=['auth'])
DUMMY = PASSWORDS.hash(secrets.token_urlsafe(32))


def limits(request, name):
    ip = request.client.host if request.client else 'unknown'
    keys = [('ip:'+digest(ip), 60),('login:'+digest(name), 10)]
    blocked = False
    with db() as conn:
        for key, cap in keys:
            result = conn.execute('''INSERT INTO login_limits(key,hits,expires) VALUES (%s,1,now()+interval '10 minutes')
              ON CONFLICT(key) DO UPDATE SET hits=CASE WHEN login_limits.expires<=now() THEN 1
                  ELSE least(login_limits.hits+1,100000) END,
              expires=CASE WHEN login_limits.expires<=now() THEN excluded.expires ELSE login_limits.expires END
              RETURNING hits''',(key,)).fetchone()
            blocked |= result['hits'] > cap
    if blocked:
        fail(429,'LOGIN_THROTTLED','Too many sign-in attempts',{'Retry-After':'600'})


def result(user, csrf):
    return {'user':{k:user[k] for k in ('id','username','name','role')},'csrfToken':csrf,
            'passwordChangeRequired':bool(user['temp_until'])}


@router.post('/login',response_model=AuthResult)
def login(data: Login, request: Request, response: Response):
    same_origin(request)
    name = data.username.strip().lower()
    limits(request,name)
    with db() as conn:
        user = conn.execute('''SELECT * FROM users WHERE username=%s AND active
                      AND (temp_until IS NULL OR temp_until > now()) FOR SHARE''',(name,)).fetchone() if valid_username(name) else None
        if not verify(user['password'] if user else DUMMY,data.password) or not user:
            fail(401,'INVALID_CREDENTIALS','Invalid username or password')
        old = request.cookies.get(COOKIE,'')
        if old and len(old) <= 128:
            conn.execute('DELETE FROM sessions WHERE token=%s AND user_id=%s',(digest(old),user['id']))
        return result(user,new_session(conn,response,user['id']))


@router.get('/me',response_model=AuthResult)
def me(request: Request):
    with db() as conn:
        u = auth(conn,request,temporary=True)
        return result(u,u['csrf'])


@router.post('/logout',status_code=204)
def logout(request: Request):
    with db() as conn:
        user = auth(conn,request,mutate=True,temporary=True)
        conn.execute('DELETE FROM sessions WHERE token=%s',(user['session_key'],))
    response = Response(status_code=204)
    response.delete_cookie(COOKIE,path=PREFIX,httponly=True,secure=os.getenv('COOKIE_SECURE','true') != 'false',samesite='lax')
    return response


@router.post('/password',response_model=AuthResult)
def change_password(data: ChangePassword, request: Request, response: Response):
    with db() as conn:
        u = auth(conn,request,mutate=True,temporary=True,exclusive=True)
        if not verify(u['password'],data.currentPassword):
            fail(422,'INVALID_CURRENT_PASSWORD','Current password is incorrect')
        if data.currentPassword == data.newPassword or not data.newPassword.strip():
            fail(422,'INVALID_NEW_PASSWORD','Choose a different password')
        conn.execute('UPDATE users SET password=%s,temp_until=NULL WHERE id=%s',(PASSWORDS.hash(data.newPassword),u['id']))
        conn.execute('DELETE FROM sessions WHERE user_id=%s',(u['id'],))
        u['temp_until'] = None
        return result(u,new_session(conn,response,u['id']))
