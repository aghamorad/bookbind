"""Contract checks use in-memory catalogues, a synthetic bundle and an ephemeral HTTP server."""
import http.client
import json
import os
import pathlib
import tempfile
import threading
import unittest
from unittest.mock import patch
from test_job_queue import app

class Http(unittest.TestCase):
    def setUp(self):
        srv = app.ThreadingHTTPServer(("127.0.0.1",0),app.Handler)
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval":.01}, daemon=True)
        t.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.p = srv.server_port

    def request(self,path,headers=None,body=None):
        c = http.client.HTTPConnection("127.0.0.1",self.p,timeout=2)
        try:
            c.request("POST" if body is not None else "GET",path,body,headers or {})
            r=c.getresponse()
            return r.status,r.read()
        finally:
            c.close()

    def test_api_needs_session(self):
        self.assertEqual(self.request('/api/jobs')[0],403)
    def test_stale_session_denied(self):
        self.assertEqual(self.request('/api/jobs',{'X-Bookbind-Session':'stale'})[0],403)
    def test_own_session_accepted(self):
        self.assertEqual(self.request('/api/jobs',{'X-Bookbind-Session':app.SESSION})[0],200)
    def test_public_page_is_not_a_session_oracle(self):
        code,body=self.request('/')
        self.assertEqual(code,200)
        self.assertNotIn(app.SESSION.encode(),body)
    def test_wrong_host_denied(self):
        self.assertEqual(self.request('/',{'Host':'other.invalid'})[0],403)
    def test_wrong_origin_port_denied(self):
        self.assertEqual(self.request('/api/drop',{'Origin':'http://127.0.0.1:1','X-Bookbind-Session':getattr(app,'SESSION','unused'),'Content-Type':'application/json'},'{}')[0],403)
    def test_null_origin_denied(self):
        self.assertEqual(self.request('/api/drop',{'Origin':'null','X-Bookbind-Session':getattr(app,'SESSION','unused'),'Content-Type':'application/json'},'{}')[0],403)
    def test_json_object_required(self):
        self.assertEqual(self.request('/api/drop',{'X-Bookbind-Session':app.SESSION,'Content-Type':'application/json'},'null')[0],400)
    def test_wrong_content_type_denied(self):
        self.assertEqual(self.request('/api/drop',{'X-Bookbind-Session':app.SESSION,'Content-Type':'text/plain'},'{}')[0],415)
    def test_owner_proof_is_not_session_or_user_path(self):
        code,b=self.request('/ready')
        self.assertEqual(code,200)
        self.assertEqual(json.loads(b),{'proof':app.START_PROOF,'pid':os.getpid()})
        self.assertNotIn(app.SESSION.encode(),b)

class Updater(unittest.TestCase):
    def test_stable_only(self):
        self.assertFalse(app.is_newer_version('9.9.9-beta','1.5.4'))
    def test_sha_is_hex(self):
        self.assertIsNone(app.parse_sha256sums('z'*64+'  A.zip','A.zip'))
    def test_sha_does_not_match_basename(self):
        self.assertIsNone(app.parse_sha256sums('a'*64+'  archive/A.zip','A.zip'))
    def test_sha_not_ambiguous(self):
        self.assertIsNone(app.parse_sha256sums('a'*64+'  A.zip\n'+'b'*64+'  A.zip','A.zip'))
    def test_never_select_unrelated_or_wrong_platform_zip(self):
        self.assertEqual(app.select_macos_asset([{'name':'Other-arm64.zip','browser_download_url':'https://example.invalid/x'}],'arm64')[:2],(None,None))
    def test_reject_other_github_repo(self):
        self.assertFalse(app.is_allowed_update_url('https://github.com/other/sample/releases/download/v1.5.5/file.zip'))

class ReviewedArchive(unittest.TestCase):
    def setUp(self):
        import io, hashlib, zipfile, plistlib
        self.tag='v9.8.7'
        self.asset='Bookbind-9.8.7-macos-silicon.zip'
        self.root=app._RELEASES+'/download/'+self.tag+'/'
        self.asseturl=self.root+self.asset
        self.sums=self.root+'SHA256SUMS.txt'
        self.home=tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.downloads=pathlib.Path(self.home.name)/'Downloads'
        self.downloads.mkdir()
        self.appcopy=pathlib.Path(self.home.name)/'existing.app'
        self.appcopy.write_bytes(b'preserve me')
        self.content=io.BytesIO()
        with zipfile.ZipFile(self.content,'w') as z:
            p={'CFBundleShortVersionString':'9.8.7','CFBundleExecutable':'Bookbind','CFBundleIdentifier':'local.morad.bookbind'}
            z.writestr('Bookbind.app/Contents/Info.plist',plistlib.dumps(p))
            z.writestr('Bookbind.app/Contents/MacOS/Bookbind',b'synthetic executable marker')
        self.bytes=self.content.getvalue()
        self.expected=hashlib.sha256(self.bytes).hexdigest()
        self.listing={'tag_name':self.tag,'assets':[{'name':n,'browser_download_url':self.root+n} for n in (self.asset,'SHA256SUMS.txt')]}
        self.fetched=[]
        def fetch(url,limit,sink=None,method="GET"):
            self.fetched.append(url)
            if sink:
                self.assertEqual(self.asseturl,url); sink.write(self.bytes)
                return hashlib.sha256(self.bytes).hexdigest()
            if url==self.sums: return (self.expected+'  '+self.asset).encode()
            self.assertEqual(url,'https://api.github.com/repos/aghamorad/bookbind/releases/latest')
            return json.dumps(self.listing).encode()
        for obj in [patch.object(app,'_release_fetch',side_effect=fetch),patch.object(app.platform,'machine',return_value='arm64'),patch.dict(os.environ, HOME=self.home.name)]:
            obj.start();self.addCleanup(obj.stop)
    def test_archive_saved_without_touching_install(self):
        d=app.check_self_update()
        self.assertTrue(d['updateAvailable'])
        ok,restart,msg,_=app.install_self_update(d['reviewId'])
        self.assertTrue(ok,msg);self.assertFalse(restart)
        files=list(self.downloads.rglob('*.zip'))
        self.assertEqual(len(files),1);self.assertEqual(files[0].read_bytes(),self.bytes)
        import subprocess
        self.assertIn(b'Bookbind',subprocess.check_output(['/usr/bin/xattr','-p','com.apple.quarantine',files[0]]))
        self.assertEqual(self.appcopy.read_bytes(),b'preserve me')
        self.assertFalse(app.install_self_update(d['reviewId'])[0])
        self.assertEqual(len(self.fetched),3)
    def test_new_review_invalidates_old_selection(self):
        first=app.check_self_update(); second=app.check_self_update()
        self.assertNotEqual(first['reviewId'],second['reviewId'])
        self.assertFalse(app.install_self_update(first['reviewId'])[0])
        self.assertFalse(list(self.downloads.iterdir()))
    def test_different_bytes_discarded(self):
        result=app.check_self_update()
        self.bytes+=b'changed since review'
        self.assertFalse(app.install_self_update(result['reviewId'])[0])
        self.assertFalse(list(self.downloads.iterdir()))
    def test_wrong_version_rejected_even_with_matching_hash(self):
        import io,zipfile,plistlib,hashlib
        sink=io.BytesIO()
        with zipfile.ZipFile(sink,'w') as z:
            z.writestr('Bookbind.app/Contents/Info.plist',plistlib.dumps({'CFBundleShortVersionString':'1.0.0','CFBundleExecutable':'Bookbind','CFBundleIdentifier':'local.morad.bookbind'}))
            z.writestr('Bookbind.app/Contents/MacOS/Bookbind',b'fixture')
        self.bytes=sink.getvalue(); self.expected=hashlib.sha256(self.bytes).hexdigest()
        result=app.check_self_update()
        self.assertFalse(app.install_self_update(result['reviewId'])[0])
        self.assertFalse(list(self.downloads.iterdir()))
    def test_missing_sha_does_not_offer_update(self):
        self.listing['assets']=self.listing['assets'][:1]
        r=app.check_self_update();self.assertFalse(r['updateAvailable']);self.assertIn('error',r)
    def test_prerelease_not_offered(self):
        self.listing['prerelease']=True
        self.assertFalse(app.check_self_update()['updateAvailable'])
    def test_unknown_arch_no_replacement(self):
        with patch.object(app.platform,'machine',return_value='mystery'):
            self.assertFalse(app.check_self_update()['updateAvailable'])
    def test_release_urls_bound_to_tag(self):
        self.listing['assets'][0]['browser_download_url']=self.asseturl.replace(self.tag,'v1.0.0')
        self.assertFalse(app.check_self_update()['updateAvailable'])
