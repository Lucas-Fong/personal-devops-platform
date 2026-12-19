import json
import os
from pathlib import Path
import plistlib
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

from board import Board
import pipeline as p
import release
from server import ThreadingHTTPServer, Handler


class Workflow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root/"Nexus"
        self.repo.mkdir()
        p.git(self.repo, "init", "-q", "-b", "main")
        (self.repo/"Resources").mkdir()
        (self.repo/"Resources/Info.plist").write_bytes(
            plistlib.dumps({"CFBundleVersion":"7","CFBundleShortVersionString":"1.4.0"}))
        (self.repo/"README.md").write_text("Existing line\n")
        p.git(self.repo,"add",".")
        p.commit(self.repo,"baseline")
        self.base=p.head(self.repo)
        self.board=Board(self.root/"board",self.repo)
        self.addCleanup(self.board.db.close)

    def add(self,text="验收修改",**kw):
        key=self.board.change(dict(action="add",text=text,**kw))["id"]
        j=self.board.jobs[key]
        j["dispatchPending"]=False
        self.board.save(key,j)
        return j

    def act(self,j,action,**kw):
        return self.board.change(dict(action=action,id=j["id"],rev=j["rev"],**kw))

    def candidate(self):
        j=self.add()
        work=self.board.work(j)
        p.snapshot(self.repo,work,self.base,"codex/test")
        (work/"README.md").write_text("Changed line\n")
        sha,*_=p.record_changes(work,self.base,self.base,"Change")
        app=self.root/"test.app"
        app.mkdir()
        self.board.update(j,"review","验证完成",base=self.base,sha=sha,passed=10,artifact=str(app))
        return j,work

    def test_queue_limits_conflict_and_priority(self):
        a=self.add("one")
        b=self.add("two",urgent=True)
        self.assertIs(self.board.select()[0],b)
        self.board.update(b,"coding","",area="设置")
        self.board.running[b["id"]]=threading.Event()
        self.board.update(a,"ready","",area="设置")
        self.assertIsNone(self.board.select())
        c=self.add("three")
        self.assertIs(self.board.select()[0],c)
        self.board.change({"action":"settings","limit":1,"testLimit":1})
        self.assertIsNone(self.board.select())
        self.board.update(a,"verify","")
        self.assertEqual(self.board.select()[1],"testing")
        self.board.update(a,"testing","")
        self.board.running[a["id"]]=threading.Event()
        self.board.update(c,"verify","")
        self.assertIsNone(self.board.select())

    def test_pause_archive_dedupe_and_restart(self):
        a=self.add(nonce="once")
        self.assertIs(a,self.add(nonce="once"))
        self.act(a,"pause")
        self.act(a,"archive")
        self.act(a,"restore")
        self.act(a,"resume")
        self.assertEqual(a["state"],"inbox")
        self.board.update(a,"coding","started")
        b=Board(self.root/"board",self.repo)
        self.addCleanup(b.db.close)
        self.assertEqual(b.jobs[a["id"]]["state"],"paused")
        self.assertEqual(b.jobs[a["id"]]["resume"],"ready")

    def test_next_official_version(self):
        for current, expected in (("1.13.9","1.13.10"),("1.4.9999","1.5.0"),("0.9999.9999","1.0.0"),
                                  ("9999.9999.9999",""),("1.02.1",""),("",""),("1.2.3-beta.1","")):
            self.assertEqual(release.next_version(current), expected)

    def local_review(self):
        j, _ = self.candidate()
        j["checksum"]="signed"
        self.board.target = Path(j["artifact"])
        self.board.local = dict(sha=j["sha"])
        self.board.sync_requested = False
        confirm = "合并 main " + j["sha"] + " v1.4.1"
        return j, confirm

    def test_single_local_acceptance_publishes_verified_candidate_and_tag(self):
        j, confirm = self.local_review()
        b = self.board
        dest = self.root/"remote.git"
        p.git(self.root, "clone", "--bare", str(self.repo), str(dest))
        self.assertEqual(b.view()["nextVersion"],"1.4.1")
        with patch.object(p,"verify",return_value="signed"), \
             patch.object(release,"destination",return_value=str(dest)), \
             patch.object(p,"test_build",return_value=15) as test:
            self.act(j,"accept",confirm=confirm)
            self.assertEqual((j["state"],j["accepted"],j["number"]),("release",j["sha"],"1.4.1"))
            self.assertEqual(j["events"][-1]["operation"],"accept")
            self.assertEqual(b.select(),(j,"releasing"))
            with self.assertRaises(p.Invalid):
                self.act(j,"accept",confirm=confirm)
            b.update(j,"releasing","开始复核")
            b.execute(j,"releasing",threading.Event())
        test.assert_called_once()
        self.assertEqual(j["state"],"published",j.get("error"))
        self.assertEqual(p.head(dest),p.head(dest,"refs/tags/v1.4.1"))
        self.assertEqual(p.head(dest,"refs/heads/main^"),j["sha"])
        self.assertEqual(p.version(dest,p.head(dest)),("1.4.1","8"))
        self.assertEqual(p.head(self.repo),self.base)

    def test_reject_old_tab_notion_stale_candidate_or_different_install(self):
        j, confirm = self.local_review()
        b = self.board
        request = dict(id=j["id"], rev=j["rev"], action="accept", confirm=confirm)
        with patch.object(p,"verify",return_value="signed"):
            for invalid in (None, "合并 main unrelated v1.4.1",confirm+"1"):
                with self.assertRaises(p.Invalid):
                    self.act(j,"accept",confirm=invalid)
            for extra in (dict(origin="notion"), dict(remote={"page":"x"}), dict(origin="auto")):
                with self.assertRaises(p.Invalid):
                    b.change(request,**extra)
            b.main = "a"*40
            with self.assertRaises(p.Invalid):
                b.change(request)
            b.main = self.base
        with patch.object(p,"verify",return_value="other"), self.assertRaises(p.Invalid):
            b.change(request)
        self.assertEqual(j["state"],"review")
        self.assertNotIn("number",j)

    def test_release_retest_failure_is_not_automatically_replayed(self):
        from notion_sync import Notion
        j, confirm = self.local_review()
        b = self.board
        with patch.object(p,"verify",return_value="signed"), \
             patch.object(release,"destination",return_value="local"), \
             patch.object(p,"test_build",side_effect=p.Invalid("复测失败")), patch.object(release,"push") as push:
            b.cfg["pause"] = True
            self.act(j, "accept",confirm=confirm)
            self.assertEqual(j["state"],"release")
            self.assertIsNone(b.select())
            b.cfg["pause"] = False
            b.update(j,"releasing","开始复核")
            b.execute(j,"releasing",threading.Event())
            push.assert_not_called()
        self.assertEqual(j["state"],"accepted")
        self.assertEqual(Notion.progress(j)["执行状态"],"执行受阻")
        self.assertIsNone(b.select())
        reopened=Board(b.home,self.repo)
        self.addCleanup(reopened.db.close)
        self.assertIsNone(reopened.select())
        self.assertEqual(reopened.jobs[j["id"]]["state"],"accepted")
        b.main=j["releaseSHA"]
        self.act(j,"release",confirm="推送 main "+j["sha"],text=j["number"])
        self.assertEqual(j["state"],"release")

    def test_disallow_unaccepted_or_outdated_push(self):
        j,work=self.candidate()
        advance=dict(text="1.4.1",confirm="推送 main "+j["sha"])
        with self.assertRaises(p.Invalid):
            self.act(j,"release",**advance)
        self.act(j,"accept")
        self.assertEqual(j["state"],"accepted")
        with self.assertRaises(p.Invalid):
            self.act(j,"release",text="1.4.1",confirm="ok")
        self.board.main="a"*40
        with self.assertRaises(p.Invalid):
            self.act(j,"release",**advance)
        self.board.main=self.base
        self.act(j,"release",**advance)
        self.assertEqual(j["state"],"release")

    def test_reopen_same_branch_and_revoke_approval(self):
        j,work=self.candidate()
        self.act(j,"accept")
        self.act(j,"feedback",text="修正字体")
        self.assertEqual(j["accepted"],"")
        self.assertEqual(j["passed"],0)
        self.assertEqual(j["state"],"ready")
        self.assertEqual(self.board.work(j),work)
        self.assertEqual(j["feedback"],["修正字体"])

    def test_git_publish_and_idempotent_readback_on_local_remote(self):
        j,work=self.candidate()
        target=self.root/"publish"
        bare=self.root/"remote.git"
        p.git(self.root,"clone","--bare",str(self.repo),str(bare))
        pin=release.prepare(work,j["sha"],target,"1.4.1")
        self.assertEqual(p.version(target,pin),("1.4.1","8"))
        self.assertEqual(p.version(work,j["sha"]),("1.4.0","7"))
        self.assertEqual(p.head(self.repo),self.base)
        for _ in range(2):
            release.push(target,pin,self.base,"1.4.1",j["sha"],str(bare))
        self.assertEqual(p.head(bare),pin)
        self.assertEqual(p.head(bare,"refs/tags/v1.4.1"),pin)
        self.assertFalse(p.git(self.repo,"status","--porcelain"))

    def test_remote_advance_is_never_overwritten(self):
        j,work=self.candidate()
        dest=self.root/"release"
        pin=release.prepare(work,j["sha"],dest,"1.4.2")
        (self.repo/"README.md").write_text("Other work\n")
        p.git(self.repo,"add",".")
        p.commit(self.repo,"Other change")
        bare=self.root/"remote.git"
        p.git(self.root,"clone","--bare",str(self.repo),str(bare))
        with self.assertRaisesRegex(p.Invalid,"远端"):
            release.push(dest,pin,self.base,"1.4.2",j["sha"],str(bare))
        self.assertEqual(p.head(bare),p.head(self.repo))
        self.assertFalse(p.git(bare,"tag","--list"))

    def test_protected_files(self):
        j,work=self.candidate()
        (work/"Resources/Info.plist").write_text("unsafe")
        with self.assertRaises(p.Invalid):
            p.record_changes(work,self.base,j["sha"],"bad")

    def test_new_main_reuses_prior_diff_and_needs_fresh_review(self):
        j,old=self.candidate()
        self.act(j,"accept")
        (self.repo/"added.txt").write_text("unrelated\n")
        p.git(self.repo,"add",".")
        p.commit(self.repo,"Other feature")
        self.board.refresh()
        self.act(j,"rebase")
        self.board.plan(j,threading.Event())
        self.assertEqual(j["state"],"verify")
        self.assertFalse(j["accepted"])
        self.assertFalse(j["passed"])
        self.assertEqual((self.board.work(j)/"README.md").read_text(),"Changed line\n")
        self.assertTrue((self.board.work(j)/"added.txt").exists())
        self.assertTrue(old.exists())

    def test_conflicting_new_main_does_not_modify_prior_candidate(self):
        j,old=self.candidate()
        (self.repo/"README.md").write_text("Conflicting edit\n")
        p.git(self.repo,"add",".")
        p.commit(self.repo,"Conflicting feature")
        self.board.refresh()
        self.act(j,"rebase")
        self.board.plan(j,threading.Event())
        self.assertEqual(j["state"],"waiting")
        self.assertFalse(j["accepted"])
        self.assertEqual((old/"README.md").read_text(),"Changed line\n")
        self.assertFalse(p.git(self.board.work(j),"status","--porcelain"))

    def test_waiting_installer_retests_new_main_before_deployment(self):
        j,old=self.candidate()
        self.board.update(j,"staged","waiting")
        (self.repo/"added.txt").write_text("accepted change")
        p.git(self.repo,"add",".")
        p.commit(self.repo,"Other feature")
        self.board.sync_remote=True
        with patch.object(release,"sync_main",return_value=(self.repo,p.head(self.repo))):
            self.board.refresh(fetch=True)
        self.assertEqual(j["state"],"inbox")
        self.assertEqual([e["origin"] for e in j["events"][-2:]], ["auto","auto"])
        self.assertEqual(j["events"][-2]["operation"],"rebase")
        self.assertEqual(j["carry"]["work"],str(old))
        self.assertEqual(j["passed"],0)
        self.assertFalse(j["artifact"])

    def test_failure_never_goes_to_review(self):
        j,w=self.candidate()
        self.board.update(j,"testing","",passed=0,artifact="")
        for old,new in [("testing","ready"),("testing","error")]:
            self.board.update(j,old,"")
            with patch.object(p,"test_build",side_effect=p.Invalid("FAIL: behavior")):
                self.board.execute(j,"testing",threading.Event())
            self.assertEqual(j["state"],new)
            self.assertFalse(j["artifact"])

    def test_mirror_survives_unavailable_icloud_checkout_and_offline_restart(self):
        home = self.root/"local-cache"
        home.mkdir()
        missing = self.root/"icloud-offline"
        with patch.object(release,"destination",return_value=self.repo.as_uri()):
            mirror,sha = release.sync_main(home,missing)
        self.assertEqual(sha,self.base)
        cached = Board(home,repo=missing,sync_remote=True)
        self.addCleanup(cached.db.close)
        with patch.object(release,"sync_main",side_effect=p.Invalid("offline")):
            cached.refresh(fetch=True)
        self.assertFalse(cached.problem)
        self.assertTrue(cached.warning)
        self.assertEqual(cached.source,mirror)
        self.assertEqual(cached.main,self.base)
        work = home/"snapshot"
        p.snapshot(cached.source,work,cached.main,"codex/cache")
        self.assertEqual(p.head(work,"HEAD"),self.base)

    def test_local_request_guard_and_non_replay(self):
        server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        server.host="127.0.0.1:"+str(server.server_port)
        server.board=self.board
        server.secret="test"
        server.demo=True
        threading.Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url="http://"+server.host
        payload=json.dumps({"action":"add","text":"test","nonce":"once"}).encode()
        def request(origin,token):
            return urllib.request.urlopen(urllib.request.Request(url+"/api/change",payload,
                {"X-Nexus":token,"Origin":origin,"Content-Type":"application/json"}),timeout=3)
        for origin,tok in [(url,"bad"),("http://wrong.test","test")]:
            with self.assertRaises(urllib.error.HTTPError) as e:
                request(origin,tok)
            self.assertEqual(e.exception.code,403)
            e.exception.close()
        with request(url,"test") as r:
            self.assertEqual(json.load(r)["id"],"N-001")
        with request(url,"test") as r:
            self.assertEqual(json.load(r)["id"],"N-001")
        self.assertEqual(len(self.board.jobs),1)

if __name__ == "__main__":
    unittest.main()
