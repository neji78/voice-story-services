import logging
import os
from contextlib import asynccontextmanager
from uuid import uuid4
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException

from auth_routes import router as auth_router
from core import COOKIE, MAX_SECONDS, MAX_UPLOAD, PREFIX, db, migrate
from member_routes import router as member_router
from models import Error
from voice_routes import router as voice_router

log = logging.getLogger('ravayat')


def error(request, status, code, message, headers=None, **extra):
    return JSONResponse({'code':code,'message':message,'requestId':request.state.request_id,**extra},
                        status_code=status,headers={'Cache-Control':'private, no-store',
                        'X-Request-ID':request.state.request_id,**(headers or {})})


class Guard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope,receive,send)
        scope.setdefault('state',{})['request_id'] = str(uuid4())
        request = Request(scope)
        route = scope['path'].rstrip('/')
        if '\x00' in route:
            return await error(request,404,'NOT_FOUND','Not found')(scope,receive,send)
        ceiling = MAX_UPLOAD+64*1024 if route==PREFIX+'/voices' and request.method=='POST' else 64*1024
        if request.method in ('POST','PUT','PATCH','DELETE'):
            h = request.headers.get('content-length')
            if h is not None and (not h.isascii() or not h.isdecimal() or len(h)>18):
                return await error(request,400,'MALFORMED_REQUEST','Invalid Content-Length')(scope,receive,send)
            if h is not None and int(h)>ceiling:
                return await error(request,413,'UPLOAD_TOO_LARGE','Request body is too large')(scope,receive,send)
        received = 0

        async def bounded():
            nonlocal received
            event = await receive()
            received += len(event.get('body',b''))
            if received>ceiling:
                raise HTTPException(413,{'code':'UPLOAD_TOO_LARGE','message':'Request body is too large'})
            return event

        async def decorated(event):
            if event['type']=='http.response.start':
                h = MutableHeaders(scope=event)
                h['Cache-Control']='private, no-store'
                h['X-Request-ID']=request.state.request_id
                h['X-Content-Type-Options']='nosniff'
            await send(event)

        await self.app(scope,bounded,decorated)


@asynccontextmanager
async def lifespan(app):
    required = ('DATABASE_URL','PUBLIC_ORIGIN','S3_ENDPOINT','S3_BUCKET','S3_ACCESS_KEY','S3_SECRET_KEY','AUDIO_INGEST_URL')
    missing = [k for k in required if not os.getenv(k)]
    if missing:
        raise RuntimeError('Missing configuration: '+', '.join(missing))
    origin = urlsplit(os.environ['PUBLIC_ORIGIN'])
    secure = os.getenv('COOKIE_SECURE','true') != 'false'
    if (not origin.hostname or origin.username is not None or origin.query or origin.fragment
            or origin.path not in ('','/') or origin.scheme not in ({'https'} if secure else {'https','http'})):
        raise RuntimeError('PUBLIC_ORIGIN must be a single HTTPS origin (HTTP is local testing only)')
    if not 1 <= MAX_SECONDS <= 3660:
        raise RuntimeError('MAX_AUDIO_SECONDS must be from 1 to 3660 and fit the processor limit')
    if os.getenv('AUTO_MIGRATE','true')=='true':
        await run_in_threadpool(migrate)
    yield


ERRORS = {code:{'model':Error} for code in (400,401,403,404,409,412,413,415,416,422,428,429,500,502,504)}
app = FastAPI(title='Ravayat API',version='1.0.0',openapi_url=PREFIX+'/openapi.json',docs_url=PREFIX+'/docs',
              redoc_url=None,swagger_ui_oauth2_redirect_url=None, lifespan=lifespan, responses=ERRORS)
app.add_middleware(Guard)
for router in (auth_router,member_router,voice_router):
    app.include_router(router,prefix=PREFIX)


@app.get('/healthz',include_in_schema=False)
def healthz():
    with db() as conn:
        conn.execute('SELECT 1')
    return {'status':'ok','checks':['database']}


@app.exception_handler(StarletteHTTPException)
async def http_error(request, exc):
    if isinstance(exc.detail,dict):
        code,message = exc.detail['code'],exc.detail['message']
    else:
        code = {400:'MALFORMED_REQUEST',404:'NOT_FOUND',405:'METHOD_NOT_ALLOWED'}.get(exc.status_code,'HTTP_ERROR')
        message = str(exc.detail)
    return error(request,exc.status_code,code,message,exc.headers)


@app.exception_handler(RequestValidationError)
async def validation(request,exc):
    err = exc.errors()
    if any(e['type']=='json_invalid' for e in err):
        return error(request,400,'MALFORMED_JSON','Malformed JSON body')
    missing = {str(e['loc'][-1]).lower() for e in err if e['type']=='missing' and e['loc'][0]=='header'}
    if missing & {'if-match','x-voice-if-match'}:
        return error(request,428,'PRECONDITION_REQUIRED','Required version header is missing')
    if 'idempotency-key' in missing:
        return error(request,400,'INVALID_IDEMPOTENCY_KEY','Idempotency-Key is required')
    return error(request,422,'INVALID_FIELDS','One or more fields are invalid',fieldErrors=[
        {'field':'.'.join(map(str,e['loc'][1:])),'code':e['type'].upper()} for e in err])


@app.exception_handler(Exception)
async def unhandled(request,exc):
    # Do not print database payloads, credential bodies or storage URLs.
    log.error('Unhandled %s requestId=%s',type(exc).__name__,request.state.request_id)
    return error(request,500,'INTERNAL_ERROR','Unexpected server error')


def openapi():
    if app.openapi_schema is None:
        spec = get_openapi(title=app.title,version=app.version,routes=app.routes)
        spec['components']['securitySchemes'] = {'SessionCookie':{'type':'apiKey','in':'cookie','name':COOKIE},
                                                'CSRF':{'type':'apiKey','in':'header','name':'X-CSRF-Token'}}
        for p, operations in spec['paths'].items():
            for method, operation in operations.items():
                if p.endswith('/auth/login'):
                    continue
                operation['security'] = [{'SessionCookie':[],**({'CSRF':[]} if method not in ('get','head') else {})}]
        app.openapi_schema = spec
    return app.openapi_schema


app.openapi = openapi
