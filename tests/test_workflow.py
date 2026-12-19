"""Disposable Git projects, real sandbox builds and a file-only remote."""
import tempfile
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
import uuid

from board import Board
import pipeline as p
import project_setup as setup
import workflow


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.board = Board(self.root/"data", self.root/"no-nexus")
        self.addCleanup(self.board.db.close)

    def project(self,**options):
        b = self.board
        data = dict(kind="dev",name="dev"+uuid.uuid4().hex[:6],directory=str(self.root),mode="new",
                    nonce=uuid.uuid4().hex,options=dict({"base":"main","delivery":"main"},**options))
        data.update(preview=b.change(dict(action="inspectProject",**data))["preview"])
        self.project_id = b.change(dict(action="createProject",**data))["id"]
        self.pr = b.projects[self.project_id]
        self.repo = Path(self.pr["repo"])
        (self.repo/"base.txt").write_text("seed\n")
        p.git(self.repo,"add",".")
        p.commit(self.repo,"seed")
        self.initial = p.head(self.repo)

    def cmd(self,j,action,**extra):
        return self.board.change(dict(id=j["id"],action=action,rev=j["rev"],
                                      batchKey=(j.get("batch") or {}).get("key"),**extra))

    def job(self):
        key=self.board.change(dict(action="add",text="添加功能",project=self.project_id))["id"]
        return self.board.jobs[key]

    def stage(self,j,stage):
        b=self.board
        b.update(j,stage,"start")
        stop=b.running[j["id"]]=threading.Event()
        b.execute(j,stage,stop)

    def plan(self,j,names):
        with patch.object(self.board,"ask",return_value=dict(title="需求",steps=[],area="api",checks=[],question="",touches=names)):
            self.stage(j,"planning")

    def code(self,j,name,value="ok"):
        (self.board.work(j)/name).write_text(value+"\n")
        with patch.object(self.board,"ask",return_value=dict(summary="完成",notes=[],question="")):
            self.stage(j,"coding")
        self.assertEqual(j["state"],"verify",j["error"])

    def candidate(self,name="a.txt",value="ok"):
        j=self.job()
        self.plan(j,[name])
        self.assertEqual(j["state"],"ready",j["error"])
        self.code(j,name,value)
        return j

    def check_review(self,j):
        self.stage(j,"testing")
        self.assertEqual(j["state"],"review",j["error"])

    def accept(self,j):
        self.cmd(j,"accept",confirm=workflow.confirmation(j))

    def test_config_safety_and_task_snapshot(self):
        for data in ({"base":"head","delivery":"github"},{"test":"echo ok; touch bad"},
                     {"test":"sh -c wrong"},{"install":True},{"joint":"true"},{"related":True},
                     {"tag":True},{"package":"npm run build","artifact":"../foo"}):
            with self.assertRaises(p.Invalid):
                setup.settings("dev",data)
        self.project(joint=True,test="python3 -V")
        job=self.job()
        self.board.change(dict(action="project",project=self.project_id,options={"delivery":"manual"}))
        self.assertTrue(job["workflow"]["joint"])
        self.assertEqual(job["workflow"]["test"],"python3 -V")
        self.assertFalse(self.job()["workflow"]["joint"])
        self.assertNotIn("test",setup.settings("work",{"test":"touch a"}))
        self.assertNotIn("test",setup.settings("nexus",{"test":"touch a"}))

    def test_build_install_tag_and_tamper(self):
        self.project(test="python3 -V",package="cp a.txt app.txt",artifact="app.txt",install=True,tag=True)
        j=self.candidate()
        for stage,want in (("testing","packready"),("packaging","staged"),("installing","review")):
            self.assertEqual(self.board.select()[1],stage)
            self.stage(j,stage)
            self.assertEqual(j["state"],want,j["error"])
        path=Path(j["installedPath"])
        self.assertTrue(path.is_relative_to(self.board.home))
        self.assertEqual(path.read_text(),"ok\n")
        self.assertEqual(j["number"],"0.0.1")
        path.write_text("other")
        with self.assertRaises(p.Invalid):
            self.accept(j)
        path.write_text("ok\n")
        self.accept(j)
        self.assertEqual(j["state"],"done")
        self.assertEqual(p.head(self.repo,"refs/tags/v0.0.1"),j["sha"])
        self.assertFalse((self.repo/"app.txt").exists())

    def test_failed_build_does_not_write_outside_or_accept(self):
        outside=self.root/"no"
        self.project(test="touch "+str(outside))
        j=self.candidate()
        self.stage(j,"testing")
        self.assertEqual(j["state"],"error")
        self.assertFalse(outside.exists())
        self.assertEqual(j["resume"],"verify")
        with self.assertRaises(p.Invalid): self.accept(j)
        self.assertEqual(p.head(self.repo),self.initial)

    def test_related_and_migrate_after_parent(self):
        self.project(related=True)
        a=self.candidate()
        self.check_review(a)
        j=self.job()
        self.plan(j,["a.txt"])
        self.assertEqual(j["dependsOn"],a["id"])
        self.stage(j,"planning")
        self.assertEqual(j["base"],a["sha"])
        self.code(j,"a.txt","extended")
        self.stage(j,"testing")
        self.assertIsNone(self.board.select())
        self.accept(a)
        self.assertEqual(self.board.select()[1],"planning")
        self.stage(j,"planning")
        self.assertEqual(j["state"],"verify",j["error"])
        self.assertFalse(j["dependsOn"])
        self.check_review(j)
        self.accept(j)
        self.assertEqual((self.repo/"a.txt").read_text(),"extended\n")

    def test_joint_is_atomic_and_isolated(self):
        self.project(joint=True,tag=True)
        a=self.candidate()
        z=self.candidate("b.txt")
        original=self.repo
        self.project(joint=True,tag=True)
        other=self.candidate("c.txt")
        self.assertEqual(self.board.select()[1],"testing")
        self.assertNotIn("batch",other)
        self.assertEqual(a["batch"]["ids"],[a["id"],z["id"]])
        self.check_review(a)
        with self.assertRaises(p.Invalid): self.cmd(a,"accept",confirm="main "+a["sha"])
        self.accept(z)
        self.assertEqual((a["state"],z["state"]),("done","done"))
        self.assertEqual(p.head(original),a["sha"])
        self.assertTrue((original/"b.txt").is_file())
        self.assertNotEqual(p.head(self.repo),z["sha"])

    def test_join_split_and_cross_project(self):
        self.project(joint=True)
        a=self.candidate()
        self.check_review(a)
        z=self.candidate("b.txt")
        self.check_review(z)
        self.project(joint=True)
        x=self.candidate("c.txt")
        self.check_review(x)
        pins=lambda rows:[dict(id=i["id"],rev=i["rev"]) for i in rows]
        with self.assertRaises(p.Invalid): self.cmd(a,"joinProject",members=pins([a,x]))
        self.cmd(a,"joinProject",members=pins([a,z]))
        self.check_review(a)
        self.cmd(z,"splitReview")
        self.assertFalse(z.get("batch"))
        self.assertEqual(a["state"],"verify")
        self.assertEqual(self.board.select()[1],"testing")
        self.assertFalse(a.get("batch"))

    def test_conflict_splits_and_preserves_sources(self):
        self.project(joint=True)
        a=self.candidate()
        z=self.candidate("a.txt","conflict")
        self.board.select()
        self.stage(a,"testing")
        self.assertFalse(a.get("batch"))
        self.assertEqual(z["state"],"verify")
        self.assertEqual((self.board.work(z)/"a.txt").read_text(),"conflict\n")

    def remote(self,base="main"):
        self.project()
        dest=self.root/"remote.git"
        p.git(self.root,"init","-q","--bare","-b","main",str(dest))
        p.git(self.repo,"remote","add","origin","https://github.com/example/sample.git")
        self.pr["github"]="example/sample"
        self.board.linked=True
        opts=dict(base=base,delivery="github",tag=True,test="python3 -V")
        self.board.change(dict(action="project",project=self.project_id,options=opts))
        if base=="github":
            p.git(self.repo,"push",str(dest),"main")
        mock=patch.object(workflow,"destination",return_value=str(dest))
        mock.start()
        self.addCleanup(mock.stop)
        return dest

    def test_remote_main_tag_authorization_and_retry(self):
        target=self.remote()
        j=self.candidate()
        self.check_review(j)
        with self.assertRaises(p.Invalid):
            self.board.change(dict(action="accept",id=j["id"],rev=j["rev"],confirm=workflow.confirmation(j)),origin="notion")
        with self.assertRaises(p.Invalid):
            self.cmd(j,"accept",confirm="github "+j["sha"])
        self.accept(j)
        self.assertFalse(p.git(target,"branch"))
        self.assertEqual(self.board.select()[1],"releasing")
        self.stage(j,"releasing")
        self.assertEqual(j["state"],"done",j["error"])
        self.assertEqual(p.head(target),j["sha"])
        self.assertEqual(p.head(target,"v0.0.1"),j["sha"])

    def test_github_base_then_remote_drift(self):
        dest=self.remote("github")
        j=self.candidate()
        self.check_review(j)
        (self.repo/"late").write_text("late")
        p.git(self.repo,"add",".")
        p.commit(self.repo,"late")
        p.git(self.repo,"push",str(dest),"main")
        self.accept(j)
        self.stage(j,"releasing")
        self.assertEqual(j["state"],"review")
        self.assertTrue(j["error"])
        self.assertFalse(p.git(dest,"tag","--list"))
        self.cmd(j,"updateProjectBase")
        self.stage(j,"planning")
        self.assertEqual(j["state"],"verify",j["error"])
        self.check_review(j)
        self.accept(j)
        self.stage(j,"releasing")
        self.assertEqual(j["state"],"done",j["error"])
        self.assertEqual(p.head(dest),j["sha"])
        self.assertNotEqual(p.head(self.repo),j["sha"])

    def test_sandbox_under_home_can_read_export_but_not_sibling(self):
        # Production uses ~/Library/Application Support. /tmp alone would miss a deny rule.
        with tempfile.TemporaryDirectory(dir=Path.home()/"Library/Application Support") as folder:
            root=Path(folder).resolve()
            work=root/"job"
            work.mkdir()
            (root/"other-project").write_text("fixture")
            (work/"check.py").write_text(
                'from pathlib import Path\nassert Path("check.py").read_text()\n'
                'try: Path("../other-project").read_text()\nexcept PermissionError: print("OK")\n')
            self.assertEqual(p.sandbox(work,["/opt/homebrew/bin/python3","check.py"],isolated=True),"OK")

    def test_default_local_recheck_keeps_delta(self):
        self.project()
        j=self.job()
        self.plan(j,[])
        (self.board.work(j)/"feature").write_text("v1")
        with patch.object(self.board,"ask",return_value=dict(summary="ok",notes=[],question="")):
            self.stage(j,"coding")
        self.assertEqual(j["state"],"review")
        (self.repo/"other").write_text("v2")
        p.git(self.repo,"add",".")
        p.commit(self.repo,"other")
        with self.assertRaises(p.Invalid): self.accept(j)
        self.cmd(j,"updateProjectBase")
        self.stage(j,"planning")
        self.assertEqual(j["state"],"verify",j["error"])
        self.check_review(j)
        self.accept(j)
        self.assertEqual((self.repo/"other").read_text(),"v2")
        self.assertEqual((self.repo/"feature").read_text(),"v1")

    def test_failure_stops_packaging_and_keeps_original_approval_scope(self):
        self.project(test="false",package="cp a.txt app",artifact="app",install=True)
        j=self.candidate()
        self.stage(j,"testing")
        self.assertEqual(j["state"],"error")
        self.assertFalse(j.get("artifact"))
        self.assertIsNone(self.board.select())
        self.cmd(j,"resume")
        self.assertEqual(j["state"],"verify")

    def test_nexus_defaults_and_new_policy_only(self):
        b=self.board
        def add():
            return b.jobs[b.change(dict(action="add",text="临时测试",project="nexus"))["id"]]
        old=add()
        b.change(dict(action="project",project="nexus",options=dict(joint=False,related=False,
                       test="false",delivery="manual",install=False)))
        new=add()
        self.assertEqual(old["workflow"],dict(joint=True,related=True))
        self.assertEqual(new["workflow"],dict(joint=False,related=False))
        self.assertNotIn("delivery",b.projects["nexus"]["options"])
        self.assertNotIn("test",b.projects["nexus"]["options"])

    def test_restarting_and_pausing_never_replay_github_approval(self):
        target=self.remote()
        j=self.candidate()
        self.check_review(j)
        self.accept(j)
        self.cmd(j,"pause")
        self.cmd(j,"resume")
        self.assertEqual(j["state"],"review")
        self.assertFalse(j.get("approval"))
        self.accept(j)
        reopened=Board(self.board.home,self.board.repo)
        self.addCleanup(reopened.db.close)
        self.assertEqual(reopened.jobs[j["id"]]["state"],"review")
        self.assertIsNone(reopened.select())
        self.assertFalse(p.git(target,"branch"))

    def test_dependent_can_detach_from_cancelled_parent(self):
        self.project(related=True)
        a=self.candidate()
        self.check_review(a)
        j=self.job()
        self.plan(j,["a.txt"])
        self.stage(j,"planning")
        self.code(j,"child.txt")
        self.stage(j,"testing")
        self.cmd(a,"cancel",confirm=a["id"])
        self.cmd(j,"detachProject",parent=a["id"])
        self.stage(j,"planning")
        self.assertEqual(j["state"],"verify",j["error"])
        self.check_review(j)
        self.accept(j)
        self.assertFalse((self.repo/"a.txt").exists())
        self.assertTrue((self.repo/"child.txt").exists())
