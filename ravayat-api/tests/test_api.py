"""Acceptance tests. Use only an isolated test database and bucket."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import os
import unittest
from uuid import uuid4
import wave

from fastapi.testclient import TestClient

from audio import byte_range
from core import MAX_UPLOAD, PREFIX, db
from main import app
from manage import create_admin

ORIGIN = os.getenv('PUBLIC_ORIGIN', 'https://ravayat.test')
PASSWORD = 'test-passphrase-for-acceptance'

def wav(seconds=1):
    stream = BytesIO()
    with wave.open(stream, 'wb') as file:
        file.setparams((1, 2, 48000, 0, 'NONE', 'not compressed'))
        file.writeframes(b'\x01\x00' * int(48000*seconds))
    return stream.getvalue()


class Contract(unittest.TestCase):
    def test_openapi(self):
        spec = app.openapi()
        paths = spec['paths']
        self.assertEqual(len(paths), 16)
        ids = [action['operationId'] for p in paths.values() for action in p.values()]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn('multipart/form-data', paths[PREFIX+'/voices']['post']['requestBody']['content'])
        self.assertIn('206', paths[PREFIX+'/voices/{voiceId}/media/original']['get']['responses'])
        self.assertEqual(paths[PREFIX+'/auth/me']['get']['security'], [{'SessionCookie': []}])

    def test_byte_ranges(self):
        self.assertEqual(byte_range('bytes=0-8', 5), (0, 4))
        self.assertEqual(byte_range('bytes=3-', 5), (3, 4))
        self.assertEqual(byte_range('bytes=-2', 5), (3, 4))
        for value in ('bytes=-0', 'bytes=5-', 'bytes=-', 'bytes=3-2', 'bytes=0-1,3-4'):
            with self.assertRaisesRegex(Exception, '416:'):
                byte_range(value, 5)


@unittest.skipUnless(os.getenv('RAVAYAT_INTEGRATION')=='disposable', 'Requires disposable PostgreSQL, S3 and audio-ingest')
class Integration(unittest.TestCase):
    def call(self, client, method, path, status=200, *, code=None, key=None, version=None, **kwargs):
        headers = kwargs.pop('headers', {})
        if key is not None:
            headers['Idempotency-Key'] = key
        if version is not None:
            headers['If-Match'] = f'"{version}"'
        response = client.request(method, path if path.startswith(PREFIX) or path=='/healthz' else PREFIX+path,
                                  headers=headers, **kwargs)
        self.assertEqual(response.status_code, status, response.text[:600])
        self.assertEqual(response.headers['Cache-Control'], 'private, no-store')
        if method=='HEAD':
            self.assertEqual(response.content,b'')
            self.assertTrue(response.headers['X-Request-ID'])
        elif status>=400:
            body = response.json()
            self.assertEqual(body['requestId'], response.headers['X-Request-ID'])
            if code:
                self.assertEqual(body['code'], code)
        return response

    def client(self):
        client = TestClient(app, base_url=ORIGIN, headers={'Origin':ORIGIN})
        self.addCleanup(client.close)
        return client

    def sign_in(self, c, username, password=PASSWORD):
        response = self.call(c, 'POST','/auth/login',json={'username':username,'password':password})
        self.assertIn('HttpOnly', response.headers['Set-Cookie'])
        if ORIGIN.startswith('https:') and os.getenv('COOKIE_SECURE') != 'false':
            self.assertIn('Secure', response.headers['Set-Cookie'])
        auth = response.json()
        c.headers['X-CSRF-Token'] = auth['csrfToken']
        return auth

    def add_member(self, admin, name):
        body = {'name':name,'username':uuid4().hex}
        item = self.call(admin, 'POST','/members',201,key=body['username'],json=body).json()
        self.call(admin,'POST','/members',409,key=body['username'],json=body,code='CREDENTIAL_NOT_REPLAYABLE')
        c = self.client()
        temp = item['temporaryPassword']
        self.assertTrue(self.sign_in(c, ' '+body['username'].upper()+' ', temp)['passwordChangeRequired'])
        self.call(c,'GET','/voices',403,code='PASSWORD_CHANGE_REQUIRED')
        c.headers['X-CSRF-Token'] = self.call(c,'POST','/auth/password',json={
            'currentPassword':temp,'newPassword':PASSWORD}).json()['csrfToken']
        return c, item['member']

    def upload(self,c,key,name='روایت.wav',data=None,status=201,code=None):
        return self.call(c,'POST','/voices',status,key=key,files={
            'file':(name,wav() if data is None else data,'audio/wav')},code=code)

    def test_full_workflow(self):
        with self.client() as admin:
            self.call(admin,'GET','/healthz')
            login = 'admin-'+uuid4().hex
            create_admin(login, 'Test Admin', PASSWORD)
            with self.assertRaises(ValueError):
                create_admin(login, 'Test Admin', PASSWORD)
            self.sign_in(admin, login)
            author, a = self.add_member(admin,'راوی اول')
            worker, w = self.add_member(admin,'راوی دوم')
            self.call(author,'GET','/members',403)
            self.call(admin,'DELETE','/members/'+self.call(admin,'GET','/auth/me').json()['user']['id'],404)
            k = uuid4().hex
            voice = self.upload(author,k).json()
            self.assertEqual(voice['name'],'روایت.wav')
            self.assertEqual(voice,self.upload(author,k).json())
            self.upload(author,k,'different.wav',status=409,code='IDEMPOTENCY_CONFLICT')
            self.upload(author,uuid4().hex,data=b'not audio',status=415,code='UNSUPPORTED_AUDIO')
            self.upload(author,uuid4().hex,data=b'RIFF\0\0\0\0WAVE',status=422,code='INVALID_AUDIO')
            self.call(author,'POST','/voices',413,key=uuid4().hex,headers={'Content-Length':str(MAX_UPLOAD+128*1024)})
            self.call(author,'POST','/voices',413,key=uuid4().hex,content=iter([b'x' * (MAX_UPLOAD+128*1024)]),
                      headers={'Content-Type':'multipart/form-data; boundary=test'},code='UPLOAD_TOO_LARGE')
            uid = voice['id']
            url = '/voices/'+uid
            media = voice['media']['playbackUrl']
            reload = self.client()
            reload.cookies.update(author.cookies)
            self.assertEqual(self.call(reload,'GET','/auth/me').json()['user']['id'], a['id'])
            self.assertEqual(self.call(reload,'GET',url).json(), voice)
            self.assertIn(uid,[e['id'] for e in self.call(reload,'GET','/voices?scope=mine').json()['items']])
            self.assertEqual(self.call(worker,'GET','/voices').json()['items'],[])
            self.call(worker,'GET',url,404)
            self.call(worker,'GET',media,404)
            self.call(self.client(),'HEAD',media,401)
            self.assertEqual(self.call(reload,'GET',media).content,wav())
            span = self.call(reload,'GET',media,206,headers={'Range':'bytes=50-79'})
            self.assertEqual(span.content,wav()[50:80])
            self.assertEqual(span.headers['Content-Range'],f'bytes 50-79/{len(wav())}')
            head = self.call(reload,'HEAD',media)
            self.assertEqual(int(head.headers['Content-Length']),len(wav()))
            self.call(reload,'GET',media,416,headers={'Range':'bytes=9999999-'},code='INVALID_RANGE')
            download = self.call(reload,'GET',voice['media']['downloadUrl'])
            self.assertIn("attachment; filename*=UTF-8''%", download.headers['Content-Disposition'])
            trim = {'name':'برش', 'start':0.1, 'end':0.4}
            self.call(author,'POST',url+'/takes',403,key=uuid4().hex,version=1,json=trim,
                      headers={'X-CSRF-Token':'wrong'},code='INVALID_CSRF')
            self.call(author,'POST',url+'/takes',403,key=uuid4().hex,version=1,json=trim,
                      headers={'Origin':'https://not-ravayat.test'},code='INVALID_ORIGIN')
            self.call(author,'POST',url+'/takes',428,key=uuid4().hex,json=trim,code='PRECONDITION_REQUIRED')
            self.call(author,'POST',url+'/takes',412,key=uuid4().hex,version=99,json=trim,code='STALE_VERSION')
            self.call(author,'POST',url+'/takes',422,key=uuid4().hex,version=1,json=dict(trim,end=2),code='INVALID_TRIM_RANGE')
            own = self.call(author,'POST',url+'/takes',201,key=uuid4().hex,version=1,json=trim).json()
            other = self.upload(author,uuid4().hex).json()

            assign = '/members/'+w['id']+'/voice-assignments'
            rev = self.call(admin,'GET',assign+'?view=eligible&q=روایت').json()['revision']
            def set_assignment(add, remove, expected, status=200, code=None):
                return self.call(admin,'PATCH',assign,status,json={
                    'addVoiceIds':add,'removeVoiceIds':remove,'expectedRevision':expected},code=code).json()
            set_assignment([uid,str(uuid4())],[],rev,404)
            self.assertEqual(self.call(admin,'GET',assign).json()['items'],[])
            changed = set_assignment([uid,other['id']],[],rev)
            rev2 = changed['revision']
            set_assignment([],[],rev,409,'STALE_ASSIGNMENT_REVISION')
            first = self.call(admin,'GET',assign+'?limit=1').json()
            second = self.call(admin,'GET',assign+'?limit=1&cursor='+first['nextCursor']).json()
            self.assertEqual({first['items'][0]['id'],second['items'][0]['id']},{uid,other['id']})
            self.assertEqual(len(self.call(worker,'GET','/voices?scope=assigned').json()['items']),2)
            state = self.call(author,'GET',url).json()
            self.assertFalse(state['actions']['canCreateTake'])
            self.call(author,'GET',media)
            self.call(author,'POST',url+'/takes',403,key=uuid4().hex,version=state['version'],json=trim)
            self.call(worker,'PUT',url+'/takes/'+own['id'],403,version=1,
                      headers={'X-Voice-If-Match':f'"{state["version"]}"'},json=trim)
            self.call(worker,'GET',own['media']['playbackUrl'])
            # Concurrent duplicate requests must produce only one new take.
            key = uuid4().hex
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(self.call,worker,'POST',url+'/takes',201,key=key,version=state['version'],json=trim)
                           for _ in range(2)]
                take, replay = [f.result().json() for f in futures]
            self.assertEqual(take,replay)
            self.assertEqual(len(self.call(worker,'GET',url+'/takes').json()['items']),2)
            take_url = url+'/takes/'+take['id']
            old_media = take['media']['playbackUrl']
            old_audio = self.call(worker,'GET',old_media).content
            v = self.call(worker,'GET',url).json()['version']
            self.call(worker,'POST',url+'/submit',403,key=uuid4().hex,version=v,json={'takeId':own['id']})
            key = uuid4().hex
            submitted = self.call(worker,'POST',url+'/submit',key=key,version=v,json={'takeId':take['id']}).json()
            self.assertEqual(self.call(worker,'POST',url+'/submit',key=key,version=v,json={'takeId':take['id']}).json(),submitted)
            self.assertEqual(submitted['status'],'audioReview')
            self.assertEqual(self.call(admin,'GET',submitted['selectedAudio']['media']['playbackUrl']).content,old_audio)
            self.assertIn(uid,[x['id'] for x in self.call(admin,'GET','/voices?status=audioReview').json()['items']])
            set_assignment([], [uid], rev2,409,'ASSIGNMENT_CONFLICT')
            self.call(admin,'POST',url+'/review',422,key=uuid4().hex,version=submitted['version'],
                      json={'decision':'return','note':'   '},code='RETURN_NOTE_REQUIRED')
            returned = self.call(admin,'POST',url+'/review',key=uuid4().hex,version=submitted['version'],
                                 json={'decision':'return','note':'  لطفاً دوباره  '}).json()
            self.assertEqual(self.call(worker,'GET',url).json()['reviewNote'],'لطفاً دوباره')
            edited = self.call(worker,'PUT',take_url,version=take['version'],
                               headers={'X-Voice-If-Match':f'"{returned["version"]}"'},json=dict(trim,end=0.6)).json()
            self.assertEqual(edited['id'],take['id'])
            self.assertEqual(edited['version'],'2')
            current = self.call(worker,'GET',url).json()
            self.assertEqual(current['selectedAudio']['media']['playbackUrl'],old_media)
            self.assertEqual(self.call(worker,'GET',old_media).content,old_audio)
            self.assertNotEqual(self.call(worker,'GET',edited['media']['playbackUrl']).content,old_audio)
            again = self.call(worker,'POST',url+'/submit',key=uuid4().hex,version=current['version'],json={'takeId':take['id']}).json()
            self.assertIsNone(again['reviewNote'])
            approved = self.call(admin,'POST',url+'/review',key=uuid4().hex,version=again['version'],json={'decision':'approve'}).json()
            self.assertEqual(approved['status'],'audioApproved')
            self.call(worker,'POST',url+'/submit',409,key=uuid4().hex,version=approved['version'],json={'takeId':None})
            set_assignment([], [uid], rev2,409,'ASSIGNMENT_CONFLICT')

            reset = self.call(admin,'POST','/members/'+w['id']+'/reset-password',key=uuid4().hex).json()
            self.call(worker,'GET',media,401)
            self.sign_in(worker,w['username'],reset['temporaryPassword'])
            self.call(worker,'POST','/auth/logout',204)
            self.call(worker,'GET','/auth/me',401)
            self.sign_in(worker,w['username'],reset['temporaryPassword'])
            self.call(admin,'DELETE','/members/'+w['id'],204)
            self.call(worker,'GET','/auth/me',401)
            self.call(worker,'GET',media,401)
            self.call(worker,'POST','/auth/login',401,json={'username':w['username'],'password':reset['temporaryPassword']})
            after = self.call(author,'GET',url).json()
            self.assertIsNone(after['workAssignee'])
            self.assertEqual(after['status'],'audioApproved')
            self.assertEqual(after['selectedAudio'],approved['selectedAudio'])
            self.assertTrue(self.call(author,'GET','/voices/'+other['id']).json()['actions']['canCreateTake'])
            other_v = self.call(author,'GET','/voices/'+other['id']).json()
            orig_submission = self.call(author,'POST','/voices/'+other['id']+'/submit',key=uuid4().hex,
                                        version=other_v['version'],json={'takeId':None}).json()
            self.assertEqual(orig_submission['selectedAudio']['media'],other['media'])
            with db() as conn:
                history = conn.execute('SELECT action,details FROM audit WHERE target=%s ORDER BY id',(uid,)).fetchall()
                self.assertEqual([e['action'] for e in history],
                                 ['voice.upload','voice.submit','voice.review','voice.submit','voice.review'])
                self.assertEqual([e['details']['takeVersion'] for e in history[1:]],['1','1','2','2'])


if __name__=='__main__':
    unittest.main()
