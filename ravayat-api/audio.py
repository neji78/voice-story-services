from contextlib import contextmanager
from functools import lru_cache
import hashlib
import logging
import os
import re
from tempfile import TemporaryFile
from threading import BoundedSemaphore
from urllib.parse import quote
import wave

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi.responses import Response, StreamingResponse
import httpx

from core import MAX_SECONDS, MAX_UPLOAD, fail

RATE = 48000
WAV_MAX = MAX_SECONDS*RATE*2 + 1024**2
slots = BoundedSemaphore(int(os.getenv('AUDIO_CONCURRENCY','2')))
log = logging.getLogger(__name__)


@contextmanager
def audio_slot():
    if not slots.acquire(blocking=False):
        fail(429,'PROCESSOR_BUSY','Audio processing is busy',{'Retry-After':'3'})
    try:
        yield
    finally:
        slots.release()


def chunks(f):
    while data := f.read(256*1024):
        yield data


def inspect_upload(f):
    header = f.read(64)
    f.seek(0)
    size, fingerprint = 0, hashlib.sha256()
    for b in chunks(f):
        size += len(b)
        if size > MAX_UPLOAD:
            fail(413,'UPLOAD_TOO_LARGE','Maximum upload size is 25 MiB')
        fingerprint.update(b)
    f.seek(0)
    if not size:
        fail(422,'INVALID_AUDIO','Empty upload')
    if header[:4] == b'RIFF' and header[8:12] == b'WAVE':
        kind = 'audio/wav'
    elif header.startswith(b'OggS'):
        kind = 'audio/ogg'
    elif header[4:8] == b'ftyp':
        kind = 'audio/mp4'
    elif header.startswith(b'\x1a\x45\xdf\xa3') and b'webm' in header:
        kind = 'audio/webm'
    elif header.startswith(b'ID3') or (len(header) > 1 and header[0] == 255 and header[1]&0xe6 in (0xe2,0xe4,0xe6)):
        kind = 'audio/mpeg'
    else:
        fail(415,'UNSUPPORTED_AUDIO','Use an MP3, WAV, M4A, OGG or WebM audio file')
    return kind, size, fingerprint.hexdigest()


@contextmanager
def processor(route, f, size, params=None):
    endpoint = os.environ['AUDIO_INGEST_URL'].rstrip('/')
    f.seek(0)
    try:
        with TemporaryFile() as output:
            with httpx.Client(timeout=httpx.Timeout(90, connect=5),trust_env=False) as client, \
                    client.stream('POST',endpoint+route,params=params,content=chunks(f),headers={
                        'Content-Type':'application/octet-stream','Content-Length':str(size)}) as response:
                if response.status_code in (400, 415, 422):
                    fail(422,'INVALID_AUDIO','Audio could not be decoded or trimmed')
                if response.status_code == 413:
                    fail(413,'AUDIO_LIMIT_EXCEEDED','Audio exceeds the processor limits')
                if response.status_code == 504:
                    fail(504,'PROCESSOR_TIMEOUT','Audio processing timed out')
                if response.status_code != 200:
                    fail(502,'PROCESSOR_UNAVAILABLE','Audio processor is unavailable')
                length = 0
                for chunk in response.iter_bytes(128*1024):
                    length += len(chunk)
                    if length > WAV_MAX:
                        fail(413,'AUDIO_TOO_LONG','Audio exceeds the duration limit')
                    output.write(chunk)
            output.seek(0)
            try:
                with wave.open(output,'rb') as audio:
                    frames = audio.getnframes()
                    if (audio.getnchannels(),audio.getframerate(),audio.getsampwidth()) != (1,RATE,2) or not frames or frames*2 > length:
                        raise ValueError()
                    audio.setpos(frames-1)
                    if len(audio.readframes(1)) != 2:
                        raise ValueError()
            except (EOFError,wave.Error,ValueError):
                fail(502,'INVALID_PROCESSOR_OUTPUT','Unexpected response from the audio processor')
            if frames > MAX_SECONDS*RATE:
                fail(413,'AUDIO_TOO_LONG','Audio exceeds the duration limit')
            output.seek(0)
            yield output, length, frames
    except httpx.TimeoutException:
        fail(504,'PROCESSOR_TIMEOUT','Audio processing timed out')
    except httpx.HTTPError:
        fail(502,'PROCESSOR_UNAVAILABLE','Audio processor is unavailable')


@lru_cache
def s3():
    return boto3.client('s3',endpoint_url=os.environ['S3_ENDPOINT'],region_name=os.getenv('S3_REGION','us-east-1'),
                        aws_access_key_id=os.environ['S3_ACCESS_KEY'],aws_secret_access_key=os.environ['S3_SECRET_KEY'],
                        config=Config(connect_timeout=5,read_timeout=25,retries={'total_max_attempts':2},
                                      request_checksum_calculation='when_required',response_checksum_validation='when_required',
                                      s3={'addressing_style':'path'}))


def bucket():
    return os.environ['S3_BUCKET']


def store(key, f, size, kind):
    f.seek(0)
    try:
        s3().put_object(Bucket=bucket(),Key=key,Body=f,ContentLength=size,ContentType=kind)
    except (BotoCoreError,ClientError):
        fail(502,'STORAGE_UNAVAILABLE','Audio storage is unavailable')


def discard(*keys):
    for key in keys:
        try:
            s3().delete_object(Bucket=bucket(),Key=key)
        except (BotoCoreError,ClientError):
            log.warning('Could not remove unpublished audio object')


@contextmanager
def reference(key):
    try:
        with TemporaryFile() as f:
            obj = s3().get_object(Bucket=bucket(),Key=key)
            body = obj['Body']
            try:
                size = 0
                for data in chunks(body):
                    size += len(data)
                    if size > WAV_MAX:
                        fail(413,'AUDIO_TOO_LONG','Reference exceeds the current duration limit')
                    f.write(data)
            finally:
                body.close()
            yield f,size
    except (BotoCoreError,ClientError):
        fail(502,'STORAGE_UNAVAILABLE','Audio storage is unavailable')


def byte_range(header,size):
    match = re.fullmatch(r'bytes=([0-9]{0,20})-([0-9]{0,20})',header)
    if match:
        a,b = match.groups()
        if a:
            start,end = int(a),min(int(b),size-1) if b else size-1
            if start <= end:
                return start,end
        elif b and int(b) and size:
            return max(0,size-int(b)),size-1
    fail(416,'INVALID_RANGE','Byte range is not satisfiable',{'Content-Range':f'bytes */{size}'})


def deliver(request, key, kind, filename, download):
    params = {'Bucket':bucket(),'Key':key}
    headers = {'Accept-Ranges':'bytes','X-Content-Type-Options':'nosniff',
               'Content-Disposition':('attachment' if download else 'inline')+"; filename*=UTF-8''"+quote(filename,safe='')}
    partial = False
    try:
        size = s3().head_object(**params)['ContentLength']
        header = request.headers.get('Range')
        if header and not request.headers.get('If-Range'):
            start,end = byte_range(header,size)
            params['Range'] = f'bytes={start}-{end}'
            headers['Content-Range'] = f'bytes {start}-{end}/{size}'
            size = end-start+1
            partial = True
        headers['Content-Length'] = str(size)
        status = 206 if partial else 200
        if request.method == 'HEAD':
            return Response(status_code=status,media_type=kind,headers=headers)
        body = s3().get_object(**params)['Body']
    except (BotoCoreError,ClientError):
        fail(502,'STORAGE_UNAVAILABLE','Audio storage is unavailable')
    class MediaStream(StreamingResponse):
        async def __call__(self, scope, receive, send):
            try:
                await super().__call__(scope,receive,send)
            finally:
                body.close()
    return MediaStream(chunks(body),status_code=status,media_type=kind,headers=headers)
