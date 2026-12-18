"""Real isolated checkouts, simulated macOS installation, local bare Git destination."""
import json
from pathlib import Path
import plistlib
import tempfile
import threading
import unittest
from unittest.mock import patch

from board import Board
import installer
import pipeline as p
import release
import review_batch as batch


class BatchReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name).resolve()
        self.repo = root/"repo"
        self.repo.mkdir()
        p.git(self.repo,"init","-q","-b","main")
        (self.repo/"Resources").mkdir()
        (self.repo/p.PLIST).write_bytes(plistlib.dumps(dict(CFBundleShortVersionString="1.0.0", CFBundleVersion="3")))
        (self.repo/"Sources").mkdir()
        (self.repo/"Sources/Main.swift").write_text("a\nb\nc\nd\ne\nf\n")
        p.git(self.repo, "add", "-A")
        p.commit(self.repo,"baseline")
        b = self.b = Board(root/"board",self.repo,sync_remote=True)
        self.addCleanup(b.db.close)
        b.target = root/"Nexus.app"
        b.synced = "local"
        b.local = dict(hash="old")
        self.base = b.main
        self.stop = threading.Event()

    def task(self, label, state="verify", change=""):
        b = self.b
        j = b.jobs[b.change(dict(action="add",text=label))["id"]]
        work = b.work(j)
        branch = b.branch(j)
        p.snapshot(self.repo, work, b.main, branch)
        name = "Sources/" + ("Main" if change else label) + ".swift"
        (work/name).write_text(change or label+"\n")
        sha, files, stat = p.record_changes(work,b.main,b.main,label)
        b.update(j,state,"created",sha=sha,base=b.main,branch=branch,files=files,stat=stat,version=b.revision)
        b.sync_requested = False
        return j

    def cmd(self, j, act, **kw):
        data = dict(id=j["id"], rev=j["rev"], action=act, batchKey=(j.get("batch") or {}).get("key"))
        return self.b.change(dict(data, **kw))

    def run_stage(self, j, stage):
        b = self.b
        self.assertEqual(b.select(), (j,stage))
        b.running[j["id"]] = self.stop
        b.update(j,stage,"running")
        self.assertIsNone(b.select())
        b.execute(j,stage,self.stop)
        self.assertFalse(j.get("error"),j.get("error"))

    def test_one_build_one_install_one_review_one_local_tag(self):
        b = self.b
        a = self.task("one",change="first\nb\nc\nd\ne\nf\n")
        z = self.task("two",change="a\nb\nc\nd\ne\nlast\n")
        pins = [x["sha"] for x in (a,z)]
        dest = self.root/"remote.git"
        p.git(self.root,"clone","--bare",str(self.repo),str(dest))
        b.migrate_outdated()
        self.assertEqual(a["batch"]["ids"],[a["id"],z["id"]])
        artifact = b.home/"fake"/"Nexus.app"
        artifact.mkdir(parents=True)
        def verify(path):
            return "joint" if path != b.target or b.local.get("sha") else "old"
        def test(root,**kwargs):
            self.assertEqual((root/"Sources/Main.swift").read_text(),"first\nb\nc\nd\ne\nlast\n")
            return 101
        with patch.object(p,"test_build",side_effect=test) as tests, patch.object(p,"package") as package, \
                patch.object(p,"publish",return_value=(str(artifact),"joint")), \
                patch.object(p,"verify",side_effect=verify), patch.object(installer,"replace",return_value=("prev","11")) as swap, \
                patch.object(release,"destination",return_value=str(dest)):
            self.run_stage(a,"testing")
            self.run_stage(a,"packaging")
            b.sync_requested = False
            self.run_stage(a,"installing")
            self.assertEqual(tests.call_count,1)
            package.assert_called_once()
            swap.assert_called_once()
            self.assertEqual(z["state"],"review")
            self.assertEqual(a["sha"],z["sha"])
            self.assertEqual(a["sha"],b.local["sha"])
            self.assertEqual(a["testedSHA"],b.local["sha"])
            self.assertEqual([p.head(b.work(x),"HEAD") for x in (a,z)],pins)
            only="合并 main "+a["sha"]+" v1.0.1"
            all_ids=only+" · "+ "、".join(a["batch"]["ids"])
            with self.assertRaises(p.Invalid):
                self.cmd(a,"accept",confirm=only)
            with self.assertRaises(p.Invalid):
                self.cmd(z,"accept",confirm=all_ids,batchKey="stale")
            with self.assertRaises(p.Invalid):
                b.change(dict(id=a["id"],rev=a["rev"],action="accept",confirm=all_ids,batchKey=a["batch"]["key"]),origin="notion")
            original=z["sha"]
            z["sha"]="changed"
            with self.assertRaises(p.Invalid):
                self.cmd(a,"accept",confirm=all_ids)
            z["sha"]=original
            self.cmd(z,"accept",confirm=all_ids)
            self.assertEqual(a["state"],"release")
            self.assertEqual(z["state"],"release")
            self.run_stage(a,"releasing")
            self.assertEqual(tests.call_count,2)
        self.assertEqual([x["state"] for x in (a,z)],["published"]*2)
        self.assertEqual(a["releaseSHA"],z["releaseSHA"])
        self.assertEqual(p.head(dest),p.head(dest,"refs/tags/v1.0.1"))
        self.assertEqual(p.head(dest,"refs/heads/main^"),a["sha"])
        self.assertEqual(p.head(self.repo),self.base)
        self.assertEqual(p.git(dest,"tag","-l"),"v1.0.1")

    def test_manual_combine_current_review_and_old_package_after_main_moves(self):
        b = self.b
        x = self.task("before","staged")
        (self.repo/"README.md").write_text("latest\n")
        p.git(self.repo,"add","-A")
        p.commit(self.repo,"published")
        b.refresh()
        a = self.task("new","review")
        a["checksum"]="old"
        b.local["sha"]=a["sha"]
        pins = [dict(id=j["id"],rev=j["rev"]) for j in (a,x)]
        with self.assertRaises(p.Invalid):
            self.cmd(a,"batchReview",members=pins[:1]*2,main=b.main)
        with self.assertRaises(p.Invalid):
            self.cmd(a,"batchReview",members=pins,main=self.base)
        self.cmd(a,"batchReview",members=pins,main=b.main)
        self.assertTrue(b.sync_requested)
        b.sync_requested=False
        b.update(a,"testing","combining")
        batch.prepare(b,a,self.stop)
        folder=b.build_work(a)
        self.assertEqual(p.head(folder,"HEAD^^"),b.main)
        self.assertTrue(all((folder/name).exists() for name in ("README.md","Sources/before.swift","Sources/new.swift")))
        b.update(a,"review","review",passed=33)
        self.cmd(x,"feedback",text="单独退回修改")
        self.assertEqual((x["state"],a["state"]),("ready","verify"))
        self.assertEqual(x["feedback"],["单独退回修改"])
        self.assertFalse(a["feedback"])
        for j in (x,a):
            self.assertFalse(j.get("batch"))
            self.assertEqual(p.head(b.work(j),"HEAD"),j["sha"])
            self.assertFalse(j["accepted"] or j["artifact"])
        self.assertEqual(x["base"],self.base)
        self.assertEqual(a["base"],b.main)

    def test_auto_conflict_splits_without_repeating_or_touching_checkout(self):
        b=self.b
        a=self.task("a",change="first\n")
        z=self.task("z",change="second\n")
        b.migrate_outdated()
        self.run_stage(a,"testing")
        self.assertTrue(all(j["separateReview"] for j in (a,z)))
        b.sync_requested=False
        b.migrate_outdated()
        for j in (a,z):
            self.assertEqual(j["state"],"verify")
            self.assertFalse(j.get("batch"))
            self.assertFalse(p.git(b.work(j),"status","--porcelain"))
        b.running[a["id"]]=self.stop
        b.update(a,"testing","single")
        self.assertEqual(b.select(),(z,"testing"))

    def test_pause_restart_rebase_and_split(self):
        b=self.b
        a=self.task("first")
        z=self.task("second")
        b.migrate_outdated()
        key=a["batch"]["key"]
        b.update(a,"testing","combining")
        restored=Board(b.home,self.repo,sync_remote=True)
        self.addCleanup(restored.db.close)
        self.assertEqual([x["state"] for x in restored.jobs.values()],["paused","paused"])
        self.b=restored
        restored.target=b.target
        restored.synced="local"
        restored.sync_requested=False
        a,z=restored.jobs[a["id"]],restored.jobs[z["id"]]
        self.cmd(z,"resume")
        self.assertEqual(a["state"],"verify")
        restored.main="c"*40
        restored.migrate_outdated()
        self.assertNotEqual(key,z["batch"]["key"])
        self.assertEqual(a["base"],restored.main)
        self.assertEqual(z["batchSource"]["base"],self.base)
        with self.assertRaises(p.Invalid):
            self.cmd(z,"refresh")
        self.cmd(a,"pause")
        self.assertEqual(z["state"],"paused")
        self.cmd(a,"splitReview")
        self.assertEqual(z["state"],"verify")
        self.assertFalse(a.get("batch") or z.get("batch"))

    def test_no_mixing_waiting_gated_dependent_or_already_reviewing_jobs(self):
        b=self.b
        a=self.task("first")
        z=self.task("second")
        for kw in (dict(state="waiting"),dict(state="review"),dict(state="paused"),dict(state="accepted"),
                   dict(dependsOn=a["id"]),dict(buildGrant="approval"),dict(files=["Tests/NotchUsageTests/main.swift"]),
                   dict(state="release"),dict(kind="dev"),dict(project="other"),dict(accepted=z["sha"])):
            with self.subTest(fields=kw),patch.dict(z,kw):
                b.migrate_outdated()
                self.assertFalse(a.get("batch") or z.get("batch"))
        b.target=None
        b.migrate_outdated()
        self.assertFalse(a.get("batch"))

    def test_sql_error_rolls_back_both_records(self):
        b=self.b
        a=self.task("a")
        z=self.task("z")
        save=b.save
        def fail(key,data):
            if key==z["id"]:
                raise OSError("no space")
            save(key,data)
        with patch.object(b,"save",side_effect=fail),self.assertRaises(OSError):
            b.migrate_outdated()
        for j in (a,z):
            self.assertFalse(j.get("batch"))
            saved=json.loads(b.db.execute("select body from records where id=?",(j["id"],)).fetchone()[0])
            self.assertEqual(saved,j)

    def test_gather_window_bounded_and_independent_tests_start_together(self):
        b=self.b
        a=self.task("first")
        z=self.task("second","coding")
        b.running[z["id"]]=threading.Event()
        self.assertTrue(batch.gather(b,a))
        self.assertIsNone(b.select())
        with patch.dict(a, updated="2020-01-01T00:00:00+08:00"):
            self.assertIs(b.select()[0],a)
        b.update(z,"testing","other")
        self.assertIs(b.select()[0],a)
        b.update(a,"packready","ready")
        self.assertIsNone(b.select())
        b.update(z,"packaging","other")
        self.assertEqual(b.select(),(a,"packaging"))
        b.update(z,"staged","done")
        b.running.clear()
        b.migrate_outdated()
        self.assertEqual(b.select(),(a,"testing"))
        self.assertEqual(a["batch"],z["batch"])

    def test_feedback_and_split_are_atomic(self):
        b=self.b
        a=self.task("first")
        z=self.task("second")
        b.migrate_outdated()
        b.update(a,"review","ok",sha="5"*40)
        save=b.save
        def fail(key,data):
            if data["state"]=="ready":
                raise OSError("no space")
            save(key,data)
        with patch.object(b,"save",side_effect=fail),self.assertRaises(OSError):
            self.cmd(z,"feedback",text="new")
        for j in (a,z):
            self.assertTrue(j["batch"])
            self.assertFalse(j["feedback"])
            self.assertEqual(j["state"],"review")
            self.assertEqual(json.loads(b.db.execute("select body from records where id=?",(j["id"],)).fetchone()[0]),j)

    def test_three_members_ready_do_not_replace_installed_review_or_replay_acceptance(self):
        b=self.b
        previous=self.task("previous","review")
        a=self.task("one")
        z=self.task("two")
        c=self.task("three")
        b.migrate_outdated()
        self.assertEqual(a["batch"]["ids"],[a["id"],z["id"],c["id"]])
        self.assertFalse(previous.get("batch"))
        b.update(a,"staged","ready",sha="7"*40)
        self.assertIsNone(b.select())
        b.update(previous,"published","done")
        self.assertEqual(b.select(),(a,"installing"))
        b.update(a,"releasing","recheck",accepted=a["sha"],batchAccepted=a["batch"]["key"])
        restored=Board(b.home,self.repo,sync_remote=True)
        self.addCleanup(restored.db.close)
        self.assertTrue(all(restored.jobs[x["id"]]["state"]=="accepted" for x in (a,z,c)))
        self.assertIsNone(restored.select())

    def test_environment_failure_keeps_batch_for_retry_and_never_auto_approves(self):
        a=self.task("one")
        z=self.task("two")
        b=self.b
        b.migrate_outdated()
        b.update(a,"testing","assembling")
        with patch.object(batch,"prepare",side_effect=OSError("disk error")):
            b.execute(a,"testing",self.stop)
        for item in (a,z):
            self.assertEqual(item["state"],"error")
            self.assertEqual(item["resume"],"verify")
            self.assertFalse(item["accepted"])
            self.assertTrue(item["batch"])
        self.cmd(z,"resume")
        self.assertEqual(b.select(),(a,"testing"))
