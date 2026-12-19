"""End-to-end local queues with disposable repositories. No service or remote calls."""
import threading
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from board import Board
import integration
import merge_queue as lane
import pipeline as p
import workflow
import project_setup as setup


class QueueTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.temp=Path(folder.name).resolve()
        self.repo=self.temp/"platform"
        self.repo.mkdir()
        p.git(self.repo,"init","-q","-b","main")
        (self.repo/"common.py").write_text("name='base'\n")
        self.base=self.commit("base")
        self.b=Board(self.temp/"data",self.temp/"no-app")
        self.addCleanup(self.b.db.close)
        self.b.platform_root=self.repo
        self.project=self.b.change(dict(action="project",name="workbench",kind="dev",repo=str(self.repo)))["id"]
        project=self.b.projects[self.project]
        project.update(rootId=setup.root_id(self.repo),options=setup.settings("dev",dict(base="main",delivery="main",parallel=4)))
        self.b.save_project(project)
        self.test=self.enterContext(patch.object(lane,"regression"))

    def commit(self,message):
        p.git(self.repo,"add",".")
        p.commit(self.repo,message)
        return p.head(self.repo)

    def candidate(self,path,value="change"):
        b=self.b
        ident=b.change(dict(action="add",project=self.project,text="工作台修改",provider="codex"))["id"]
        j=b.jobs[ident]
        root=b.work(j)
        base=p.head(self.repo)
        branch="codex/"+ident.lower()
        p.snapshot(self.repo,root,base,branch)
        (root/path).write_text(value+"\n")
        sha,files,stat=p.record_changes(root,base,base,ident,generic=True)
        b.update(j,"review","ready",sha=sha,base=base,files=files,branch=branch,stat=stat,dispatchPending=False)
        return j

    def stage(self,j,expected):
        b=self.b
        picked=b.select()
        self.assertIsNotNone(picked,(j["state"],j.get("error"),b.main_checks))
        row,stage=picked
        self.assertIs(row,j)
        self.assertEqual(stage,expected)
        stop=b.running[j["id"]]=threading.Event()
        b.update(j,stage,"start")
        b.execute(j,stage,stop)

    def accept(self,j,**kwargs):
        self.b.change(dict(action="accept",id=j["id"],rev=j["rev"],confirm=workflow.confirmation(j)),**kwargs)

    def test_order_is_acceptance_not_creation_and_clean_delta_can_continue(self):
        a=self.candidate("a.txt")
        b=self.candidate("b.txt")
        old=self.b.work(a)
        self.accept(b)
        self.accept(a)
        self.assertEqual(lane.positions(self.b),{b["id"]:1,a["id"]:2})
        self.assertEqual(p.head(self.repo),self.base)
        self.stage(b,"releasing")
        self.assertEqual(b["state"],"done",b["error"])
        self.stage(a,"releasing")
        self.assertEqual(a["state"],"inbox",a["error"])
        self.stage(a,"planning")
        self.stage(a,"testing")
        self.assertEqual(a["state"],"release",a["error"])
        self.stage(a,"releasing")
        self.assertEqual(a["state"],"done",a["error"])
        self.assertEqual(p.head(self.repo),a["sha"])
        self.assertEqual(self.test.call_count,2)
        self.assertTrue((old/"a.txt").exists() and (self.repo/"b.txt").exists())

    def test_same_file_migration_with_ai_requires_new_review_and_allows_other_jobs(self):
        a=self.candidate("common.py","name='first'")
        b=self.candidate("common.py","name='second'")
        c=self.candidate("third.txt")
        old=self.b.work(b)
        self.accept(a)
        self.accept(b)
        self.accept(c)
        self.stage(a,"releasing")
        self.stage(b,"releasing")
        self.stage(c,"releasing")
        self.stage(b,"planning")
        self.assertEqual(b.get("conflicts"),["common.py"],b["error"])
        self.b.running[b["id"]]=threading.Event()  # Another worker is still resolving this file.
        self.stage(c,"planning")
        self.stage(c,"testing")
        self.stage(c,"releasing")
        self.b.running.pop(b["id"])
        def resolve(job,data,**kw):
            self.assertEqual(data["冲突文件"],["common.py"])
            path=self.b.work(job)/"common.py"
            self.assertIn("<<<<<<<",path.read_text())
            path.write_text("names=['first','second']\n")
            return dict(summary="ok",question="",notes=[])
        with patch.object(self.b,"ask",side_effect=resolve):
            self.stage(b,"coding")
        self.stage(b,"testing")
        self.assertEqual((b["state"],b["accepted"],b["needsRecheck"]),("review","",True))
        self.assertEqual((old/"common.py").read_text(),"name='second'\n")
        self.assertEqual((self.repo/"common.py").read_text(),"name='first'\n")
        self.assertTrue((self.repo/"third.txt").exists())

    def test_preflight_dirty_wait_restart_and_no_overwrite(self):
        j=self.candidate("new.py")
        dirty=self.repo/"unsaved"
        dirty.write_text("draft")
        lane.scan(self.b)
        self.assertIn("unsaved",self.b.main_checks[j["id"]]["problem"])
        self.accept(j)
        self.assertIsNone(self.b.select())
        b=Board(self.temp/"data",self.temp/"no-app")
        self.addCleanup(b.db.close)
        self.assertEqual(b.jobs[j["id"]]["state"],"review") # unrecognized project cannot replay
        with patch.dict("os.environ",NEXUS_DEVOPS_PLATFORM=str(self.repo)):
            self.b.save(j["id"],j)
            b=Board(self.temp/"data",self.temp/"no-app")
            self.addCleanup(b.db.close)
        self.assertEqual(b.jobs[j["id"]]["state"],"release")
        self.assertEqual(dirty.read_text(),"draft")
        dirty.unlink()
        lane.scan(self.b)
        self.stage(j,"releasing")
        self.assertEqual(j["state"],"done",j["error"])

    def test_duplicate_remote_or_changed_submission_cannot_merge(self):
        j=self.candidate("a.py")
        with self.assertRaises(p.Invalid): self.accept(j,origin="notion")
        self.accept(j)
        with self.assertRaises(p.Invalid): self.accept(j)
        (self.b.work(j)/"a.py").write_text("changed")
        self.stage(j,"releasing")
        self.assertEqual(j["state"],"review")
        self.assertEqual(p.head(self.repo),self.base)

    def test_stale_legacy_card_preserves_evidence_and_previews_conflicts(self):
        j=self.candidate("common.py")
        j.pop("autoIntegrate")
        (self.repo/"common.py").write_text("new\n")
        self.commit("new base")
        lane.scan(self.b)
        self.assertEqual(j["state"],"review")
        self.assertEqual(self.b.main_checks[j["id"]]["files"],["common.py"])
        j["autoIntegrate"]=True
        lane.scan(self.b)
        self.assertEqual(j["state"],"inbox")
        self.assertEqual(j["generation"],2)

    def test_test_failure_and_pause_do_not_authorize_publish(self):
        a=self.candidate("a.txt")
        b=self.candidate("b.txt")
        self.accept(a)
        self.accept(b)
        self.b.change(dict(action="pause",id=a["id"],rev=a["rev"]))
        self.assertFalse(a["localTicket"])
        self.test.side_effect=p.Invalid("regression failed")
        self.stage(b,"releasing")
        self.assertFalse(b["accepted"])
        self.assertIn("regression failed",b["error"])
        self.assertEqual(p.head(self.repo),self.base)

    def test_nexus_moved_main_revokes_authorization_without_pushing(self):
        b=self.b
        ident=b.change(dict(action="add",text="sample",provider="codex"))["id"]
        j=b.jobs[ident]
        old="b"*40
        b.main="a"*40
        b.synced="today"
        b.sync_remote=True
        b.problem=""
        b.update(j,"release","test",base=self.base,sha=old,accepted=old,dispatchPending=False)
        with patch.object(b,"ship") as ship:
            self.stage(j,"releasing")
            ship.assert_not_called()
        self.assertEqual((j["state"],j["accepted"],j["carry"]["sha"]),("inbox","",old))
        self.assertTrue(j["needsRecheck"])
