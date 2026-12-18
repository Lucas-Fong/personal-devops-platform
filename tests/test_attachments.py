"""Attachment isolation, persistence and model delivery. No production jobs or model calls."""
import base64
import json
from pathlib import Path
import plistlib
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
import uuid

import attachments
from board import Board
import pipeline as p
from server import Handler, ThreadingHTTPServer


def file(name="资料.txt", data=b"demo"):
    return dict(name=name, data=base64.b64encode(data).decode())


PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")


class AttachmentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.repo, self.home = root/"repo", root/"data"
        (self.repo/"Resources").mkdir(parents=True)
        (self.repo/"Resources"/"Info.plist").write_bytes(
            plistlib.dumps(dict(CFBundleShortVersionString="0.1",CFBundleVersion="1")))
        p.git(self.repo,"init","-q","-b","main")
        p.git(self.repo,"add",".")
        p.commit(self.repo,"init")
        self.b = Board(self.home,self.repo)
        self.addCleanup(self.b.db.close)

    def add(self, uploads, **opts):
        result = self.b.change(dict(action="add",attachments=uploads,**opts))
        return self.b.jobs[result["id"]]

    def test_original_followup_duplicate_and_restart(self):
        content = "archive-test-中文".encode()
        first = file("资料.txt",content)
        j = self.add([first],nonce="stable",text="原始描述")
        self.assertIs(j,self.add([first],nonce="stable"))
        self.assertEqual(j["request"],"原始描述")
        cmd = dict(action="feedback",id=j["id"],rev=j["rev"],attachments=[file()])
        self.b.change(cmd)
        with self.assertRaises(p.Invalid):
            self.b.change(cmd)
        self.assertEqual(len(list((self.home/"attachments").iterdir())),2)
        restored = Board(self.home,self.repo)
        self.addCleanup(restored.db.close)
        data = restored.view()["jobs"][0]
        self.assertNotIn(first["data"],json.dumps(data))
        self.assertNotIn(str(self.home/"attachments"),json.dumps(data))
        one,two = data["attachments"]
        self.assertNotEqual(one["id"],two["id"])
        self.assertEqual(two["source"],"第 1 次补充")
        self.assertEqual(attachments.read(self.home,one),content)
        self.assertEqual(attachments.read(self.home,two),b"demo")
        self.assertEqual(attachments.path_for(self.home,one).stat().st_mode & 0o777,0o600)
        self.assertEqual(p.git(self.repo,"status","--porcelain"),"")

    def test_invalid_batch_and_failed_save_leave_no_files(self):
        bad = [file("../a"),file("/etc/passwd"),file("a\\b"),file("bad\nfile"),file(data=b""),
               dict(name="t",data="!"),dict(path="/etc/passwd",name="t"),None]
        for item in bad:
            with self.subTest(item=item),self.assertRaises(p.Invalid):
                self.add([file(),item])
        with self.assertRaises(p.Invalid):
            self.add([file()]*11)
        with patch.object(attachments,"BATCH_BYTES",6),self.assertRaises(p.Invalid):
            self.add([file(),file()])
        with patch.object(self.b,"save",side_effect=OSError),self.assertRaises(OSError):
            self.add([file()])
        self.assertFalse(list((self.home/"attachments").iterdir()))
        self.assertFalse(self.b.jobs)

    def test_wrong_job_and_tampered_file(self):
        j=self.add([file()])
        meta=j["attachments"][0]
        with self.assertRaises(p.Invalid):
            self.b.change(dict(action="settings",attachments=[file()]))
        with self.assertRaises(p.Invalid):
            self.b.change(dict(action="add",text="external",attachments=[file()]),remote={"page":"sample"})
        with patch.object(attachments,"MAX_TOTAL",7),self.assertRaises(p.Invalid):
            self.b.change(dict(action="feedback",id=j["id"],rev=j["rev"],attachments=[file()]))
        path=attachments.path_for(self.home,meta)
        path.write_bytes(b"oops")
        with self.assertRaises(p.Invalid):
            self.b.ask(j,{},None,plan=True)
        path.unlink()
        path.symlink_to(self.repo/"Resources/Info.plist")
        with self.assertRaises(p.Invalid):
            attachments.read(self.home,meta)

    def test_same_codex_thread_gets_local_image_and_all_files(self):
        j=self.add([file("参考.png",PNG),file("背景.txt","先看材料".encode())],text="实现")
        self.b.linked = True
        tid = str(uuid.uuid4())
        calls=[]
        def converse(project,work,title,policy,text,fmt,plan,stop,remember,thread_id,images):
            self.assertEqual(project,self.repo)
            self.assertIn("仅允许",policy)
            self.assertIn("先看材料",text)
            self.assertEqual(len(images),1)
            self.assertEqual(Path(images[0]).read_bytes(),PNG)
            self.assertFalse(Path(images[0]).is_relative_to(work))
            calls.append((plan,thread_id,text))
            remember(tid)
            return dict(title="拆分",area="其他",steps=["a"],checks=["b"],question="") if plan else dict(
                summary="ok",notes=[],question="")
        with patch.object(self.b,"check_work"),patch("codex_chat.converse",side_effect=converse):
            self.b.ask(j,{},None,plan=True)
            self.b.change(dict(action="feedback",text="新增",id=j["id"],rev=j["rev"],
                               attachments=[file("第二份.zip",b"PK\x00\x00")]))
            self.b.ask(j,{},None)
        self.assertEqual([x[:2] for x in calls],[(True,None),(False,tid)])
        self.assertNotIn("第二份.zip",calls[0][2])
        self.assertIn("第二份.zip",calls[1][2])

    def test_manual_job_and_read_only_materials(self):
        project=self.b.change(dict(action="project",kind="manual",name="用户验收"))["id"]
        j=self.add([file()],project=project)
        for op in ("note","deliver"):
            self.b.change(dict(action=op,id=j["id"],rev=j["rev"],attachments=[file()]))
        self.assertEqual(j["state"],"review")
        self.assertEqual(len(j["attachments"]),3)
        self.assertIsNone(j.get("conversation"))

    def test_http_large_request_and_download_restrictions(self):
        srv=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        srv.host="127.0.0.1:"+str(srv.server_port)
        srv.secret="secret"
        srv.demo=True
        srv.board=self.b
        self.addCleanup(srv.server_close)
        threading.Thread(target=srv.serve_forever,daemon=True).start()
        self.addCleanup(srv.shutdown)
        url="http://"+srv.host
        payload=json.dumps(dict(action="add",attachments=[file("截图.png",PNG),file("测试.html",b"<svg>"*12000)])).encode()
        req=urllib.request.Request(url+"/api/change",payload,{"Origin":url,"X-Nexus":"secret","Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=4) as response:
            job=json.load(response)["id"]
        img,doc=self.b.jobs[job]["attachments"]
        def get(meta,other=job,headers=None):
            return urllib.request.urlopen(urllib.request.Request(url+"/api/attachment/"+other+"/"+meta["id"],
                headers={"Sec-Fetch-Site":"same-origin"} if headers is None else headers),timeout=3)
        with get(img) as r:
            self.assertEqual(r.read(),PNG)
            self.assertEqual(r.headers["Content-Type"],"image/png")
        with get(doc) as r:
            self.assertEqual(r.read(),b"<svg>"*12000)
            self.assertEqual(r.headers["Content-Type"],"application/octet-stream")
            self.assertIn("attachment;",r.headers["Content-Disposition"])
        for args,code in [((img,"N-900"),404),((img,job,{}),403)]:
            with self.assertRaises(urllib.error.HTTPError) as e:
                get(*args)
            self.assertEqual(e.exception.code,code)
            e.exception.close()

    def test_proof_is_local_bound_to_binary_and_excluded_from_input(self):
        j=self.add([],text="排版")
        j.update(sha="a"*40,checksum="b"*64,state="review")
        installed=dict(job=j["id"],sha=j["sha"],hash=j["checksum"])
        proof=file("实拍.png", PNG)
        before=json.dumps(j)
        for wrong in (dict(job="N-900"),dict(sha="c"*40),dict(hash="d"*64)):
            with self.assertRaises(p.Invalid):
                attachments.save_review(self.home,j,{**installed,**wrong},j["sha"],[proof])
        self.assertEqual(attachments.save_review(self.home,j,installed,j["sha"],[proof]),1)
        meta,=attachments.review_files(self.home,j)
        root=attachments.review_folder(self.home,j)
        self.assertEqual(attachments.read(root,meta), PNG)
        self.assertEqual(before,json.dumps(j))
        for wrong in (dict(state="testing"),dict(sha="c"*40),dict(checksum="d"*64),dict(id="N-900")):
            self.assertFalse(attachments.review_files(self.home,{**j,**wrong}))
        with self.assertRaises(p.Invalid):
            attachments.save_review(self.home,j,installed,j["sha"],[proof,file("错误.png",b"text")])
        self.assertEqual(attachments.review_files(self.home,j),[meta])
        attachments.save_review(self.home,j,installed,j["sha"],[file("更新.png",PNG)])
        self.assertFalse(attachments.path_for(root,meta).exists())
        self.assertEqual(attachments.review_files(self.home,j)[0]["name"],"更新.png")

    def test_proof_route_requires_local_installed_build(self):
        j=self.add([],text="排版")
        j.update(sha="a"*40,checksum="b"*64,state="review")
        self.b.local=dict(job=j["id"],sha=j["sha"],hash=j["checksum"])
        self.b.target=self.home/"Nexus.app"
        srv=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        srv.host="127.0.0.1:"+str(srv.server_port)
        srv.secret="local"
        srv.board=self.b
        self.addCleanup(srv.server_close)
        threading.Thread(target=srv.serve_forever,daemon=True).start()
        self.addCleanup(srv.shutdown)
        url="http://"+srv.host
        headers={"Origin":url,"X-Nexus":"local","Content-Type":"application/json"}
        data=dict(action="reviewShots",id=j["id"],rev=j["rev"],sha=j["sha"],attachments=[file("布局.png",PNG)])
        def post():
            req=urllib.request.Request(url+"/api/change",json.dumps(data).encode(),headers)
            with urllib.request.urlopen(req,timeout=4) as r:
                return json.load(r)
        for demo,digest in [(True,j["checksum"]),(False,"wrong")]:
            srv.demo=demo
            with patch.object(p,"verify",return_value=digest),self.assertRaises(urllib.error.HTTPError) as err:
                post()
            self.assertEqual(err.exception.code,409)
            err.exception.close()
        with patch.object(p,"verify",return_value=j["checksum"]):
            self.assertEqual(post(),{"saved":1})
        with urllib.request.urlopen(urllib.request.Request(url+"/api/state",headers={"X-Nexus":"board"}),timeout=3) as r:
            item=json.load(r)["jobs"][0]
        self.assertEqual(item["attachments"],[])
        meta=item["reviewShots"][0]
        path=url+"/api/attachment/"+item["id"]+"/"+meta["id"]
        with urllib.request.urlopen(urllib.request.Request(path,headers={"Sec-Fetch-Site":"same-origin"}),timeout=3) as r:
            self.assertEqual(r.read(),PNG)
        self.assertNotIn("reviewShots",j)
        with self.assertRaises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(path,timeout=3)
        self.assertEqual(err.exception.code,403)
        err.exception.close()
