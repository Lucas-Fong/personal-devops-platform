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

    def task(self, label, state="packready", change=""):
        b = self.b
        j = b.jobs[b.change(dict(action="add",text=label))["id"]]
        work = b.work(j)
        branch = b.branch(j)
        p.snapshot(self.repo, work, b.main, branch)
        name = "Sources/" + ("Main" if change else label) + ".swift"
        (work/name).write_text(change or label+"\n")
        sha, files, stat = p.record_changes(work,b.main,b.main,label)
        evidence = dict(passed=100, testedSHA=sha) if state == "packready" else {}
        b.update(j,state,"created",sha=sha,base=b.main,branch=branch,files=files,stat=stat,version=b.revision,**evidence)
        b.sync_requested = False
        return j

    def cmd(self, j, act, **kw):
        data = dict(id=j["id"], rev=j["rev"], action=act, batchKey=(j.get("batch") or {}).get("key"))
        return self.b.change(dict(data, **kw))

    def request(self, *jobs):
        pins = [dict(id=x["id"],rev=x["rev"],sha=x["sha"]) for x in jobs]
        result = self.cmd(jobs[0], "prepareReview", members=pins, main=self.b.main)
        self.assertTrue(self.b.sync_requested)
        self.assertEqual(result["members"], [x["id"] for x in jobs])
        self.b.sync_requested = False  # stand-in for a successful refresh of the local fixture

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
        self.assertIsNone(b.select())
        self.request(a,z)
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
        self.request(a,z)
        self.run_stage(a,"testing")
        self.assertTrue(all(j["separateReview"] for j in (a,z)))
        b.sync_requested=False
        b.migrate_outdated()
        for j in (a,z):
            self.assertEqual(j["state"],"packready")
            self.assertEqual(j["testedSHA"],j["sha"])
            self.assertFalse(j.get("batch"))
            self.assertFalse(p.git(b.work(j),"status","--porcelain"))
        self.assertIsNone(b.select())
        self.assertEqual(len(b.view()["reviewPrep"]["groups"]),2)
        self.request(a)
        self.assertEqual(b.select(),(a,"packaging"))

    def test_pause_restart_rebase_and_split(self):
        b=self.b
        a=self.task("first")
        z=self.task("second")
        self.request(a,z)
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
        self.assertEqual(z["state"],"packready")
        self.assertEqual(z["testedSHA"],z["sha"])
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
                self.assertFalse(any(len(group)>1 for group in b.view()["reviewPrep"]["groups"]))
                with self.assertRaises(p.Invalid):
                    self.request(a,z)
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
            self.request(a,z)
        for j in (a,z):
            self.assertFalse(j.get("batch"))
            saved=json.loads(b.db.execute("select body from records where id=?",(j["id"],)).fetchone()[0])
            self.assertEqual(saved,j)

    def test_independent_tests_start_together_and_wait_until_requested(self):
        b=self.b
        a=self.task("first","verify")
        z=self.task("second","coding")
        b.migrate_outdated()
        self.assertEqual(b.select(),(a,"testing"))
        b.update(z,"verify","ready")
        b.migrate_outdated()
        for j in (a,z):
            self.assertEqual(b.select(),(j,"testing"))
            b.running[j["id"]]=self.stop
            b.update(j,"testing","test")
        self.assertEqual(len(b.running),2)
        with patch.object(p,"test_build",return_value=100) as run, patch.object(p,"package") as pack:
            for j in (a,z):
                b.execute(j,"testing",self.stop)
                self.assertEqual(j["state"],"packready")
                self.assertIsNone(b.select())
            b.migrate_outdated()
            self.assertEqual(run.call_count,2)
            self.assertFalse(a.get("batch") or z.get("batch"))
            self.assertEqual(len(b.view()["reviewPrep"]["groups"][0]),2)
            self.assertTrue(all(j["waitingReview"] for j in b.view()["jobs"]))
            self.request(a,z)
            self.assertEqual(b.select(),(a,"testing"))
            self.assertEqual(a["batch"],z["batch"])
            pack.assert_not_called()

    def test_single_request_reuses_test_after_restart_and_rejects_stale_pins(self):
        a=self.task("single")
        b=Board(self.b.home,self.repo,sync_remote=True)
        self.addCleanup(b.db.close)
        b.target,b.synced,b.sync_requested=self.b.target,"local",False
        self.b=b
        a=b.jobs[a["id"]]
        self.assertIsNone(b.select())
        pins=b.view()["reviewPrep"]["groups"][0]
        for kw in (dict(main="old",members=pins),dict(main=b.main,members=[dict(pins[0],sha="stale")]),
                   dict(main=b.main,members=[dict(pins[0],rev=0)])):
            with self.assertRaises(p.Invalid):
                self.cmd(a,"prepareReview",**kw)
        with self.assertRaises(p.Invalid):
            b.change(dict(action="prepareReview",id=a["id"],rev=a["rev"],members=pins,main=b.main), origin="notion")
        self.request(a)
        self.assertEqual(b.select(),(a,"packaging"))
        with self.assertRaises(p.Invalid):
            self.request(a)
        with patch.object(p,"test_build") as test, patch.object(p,"package") as pack, \
                patch.object(p,"publish",return_value=("app","hash")):
            self.run_stage(a,"packaging")
            test.assert_not_called()
            pack.assert_called_once()
            self.assertEqual(a["state"],"staged")

    def test_skip_intermediate_main_advances_then_verify_once_on_latest(self):
        a=self.task("one")
        b=self.b
        initial=a["sha"]
        for n in (1,2):
            (self.repo/"README.md").write_text(str(n))
            p.git(self.repo,"add","-A")
            p.commit(self.repo,"published")
            b.refresh()
            b.migrate_outdated()
            self.assertEqual(a["sha"],initial)
            self.assertEqual(a["generation"],1)
            self.assertIsNone(b.select())
        self.request(a)
        b.migrate_outdated()
        self.assertEqual(a["state"],"inbox")
        b.sync_requested=False
        self.run_stage(a,"planning")
        self.assertEqual(a["base"],b.main)
        self.assertNotEqual(a["sha"],initial)
        with patch.object(p,"test_build",return_value=100) as test:
            self.run_stage(a,"testing")
            test.assert_called_once()
        self.assertEqual(b.select(),(a,"packaging"))

    def test_feedback_and_split_are_atomic(self):
        b=self.b
        a=self.task("first")
        z=self.task("second")
        self.request(a,z)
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
        self.assertIsNone(b.select())
        self.assertIn(previous["id"],b.view()["reviewPrep"]["hold"])
        with self.assertRaises(p.Invalid):
            self.request(a,z,c)
        self.assertFalse(previous.get("batch"))
        b.update(previous,"published","done")
        self.request(a,z,c)
        self.assertEqual(a["batch"]["ids"],[a["id"],z["id"],c["id"]])
        b.update(a,"staged","ready",sha="7"*40)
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
        self.request(a,z)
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

    def test_only_visible_tested_members_can_join_and_a_late_pass_cannot_change_the_request(self):
        a=self.task("first")
        z=self.task("second","verify")
        b=self.b
        first=b.view()["reviewPrep"]["groups"][0]
        self.assertEqual([p["id"] for p in first],[a["id"]])
        with self.assertRaises(p.Invalid):
            self.request(a,z)
        b.update(z,"packready","ok",passed=100,testedSHA=z["sha"])
        with self.assertRaises(p.Invalid):
            self.cmd(a,"prepareReview",main=b.main,members=first)
        self.assertIsNone(b.select())
        self.assertFalse(a.get("batch") or z.get("batch"))
        with patch.dict(z, testedSHA="different"):
            self.assertEqual(b.view()["reviewPrep"]["groups"],[first])
        self.request(a,z)

    def test_dependency_test_results_wait_until_requested_even_after_publication(self):
        a=self.task("parent","review")
        z=self.task("child")
        b=self.b
        b.update(z,"packready","passed",dependsOn=a["id"],base=a["sha"])
        self.assertFalse(b.view()["reviewPrep"]["groups"])
        b.update(a,"published","published")
        b.migrate_outdated()
        self.assertEqual(z["state"],"packready")
        self.assertIsNone(b.select())
        self.request(z)
        b.migrate_outdated()
        self.assertEqual(z["state"],"inbox")
        self.assertEqual(z["carry"]["base"],a["sha"])
        self.assertFalse(z["dependsOn"])

    def test_package_request_cannot_be_replayed_for_a_changed_candidate(self):
        a=self.task("single")
        self.request(a)
        b=self.b
        b.update(a,"packready","changed",sha="new",testedSHA="new")
        self.assertIsNone(b.select())
        self.assertTrue(b.view()["jobs"][0]["waitingReview"])
        with patch.object(p,"package") as package,self.assertRaises(p.Invalid):
            b.package(a,self.stop)
        package.assert_not_called()

    def joint_review(self, size=2, rows=None):
        rows = rows or [self.task("item"+str(i)) for i in range(size)]
        self.request(*rows)
        b, a = self.b, rows[0]
        b.update(a, "testing", "联合测试")
        batch.prepare(b, a, self.stop)
        app = b.home/"fake"/"Nexus.app"
        app.mkdir(parents=True)
        b.local = dict(job=a["id"], sha=a["sha"], hash="joint")
        b.update(a, "review", "本机验收", passed=105, testedSHA=a["sha"], artifact=str(app), checksum="joint")
        return rows

    def decision(self, rows, *returned):
        keep = [x["id"] for x in rows if x not in returned]
        reasons = {x["id"]: "修改 "+x["id"] for x in rows if x in returned}
        return dict(main=self.b.main, members=[[x["id"],x["rev"],x["batchSource"]["sha"]] for x in rows],
                    returns=reasons, confirm="合并 main "+rows[0]["sha"]+" v1.0.1 · 通过 "+"、".join(keep)
                    +" · 打回 "+"、".join(reasons))

    def run_partial(self, a):
        self.assertEqual(self.b.select(), (a, "releasing"))
        self.b.running[a["id"]] = self.stop
        self.b.update(a, "releasing", "复测")
        self.b.execute(a, "releasing", self.stop)

    def test_partial_acceptance_proof_only_for_kept_members(self):
        a,z=rows=self.joint_review()
        a["area"]="日历"
        a["returnCount"]=1
        with self.assertRaisesRegex(p.Invalid,"实测"):
            self.cmd(a,"partialAccept",**self.decision(rows,z))
        with self.assertRaisesRegex(p.Invalid,"实测"):
            self.cmd(a,"accept",confirm="invalid")
        with patch.object(p,"verify",return_value="joint"):
            self.cmd(a,"partialAccept",**self.decision(rows,a))
        self.assertTrue(a["needsDiagnosis"])
        self.assertEqual(a["returnCount"],2)
        self.assertFalse(z.get("needsDiagnosis"))
        self.assertEqual(z["state"],"release")

    def recheck_decision(self, rows, rejected):
        payload = self.decision(rows, rejected)
        keep = "、".join(x["id"] for x in rows if x is not rejected)
        payload["confirm"] = "重新实测 " + rows[0]["sha"] + " · 保留 " + keep + " · 打回 " + rejected["id"]
        return payload

    def test_partial_rebuilds_only_retained_tasks_before_fresh_evidence_and_consent(self):
        b = self.b
        rejected, keep = rows = self.joint_review()
        keep["area"] = "日历"
        reviewed, key = keep["sha"], keep["batch"]["key"]
        dest = self.root/"remote.git"
        p.git(self.root, "clone", "--bare", str(self.repo), str(dest))
        artifact = b.home/"fake"/"Nexus.app"
        def check_tree(root, **opts):
            self.assertFalse((root/"Sources/item0.swift").exists())
            self.assertTrue((root/"Sources/item1.swift").exists())
            return 101
        with patch.object(p,"verify",return_value="joint"), patch.object(installer,"lifecycle"), \
                patch.object(p,"test_build",side_effect=check_tree), patch.object(p,"package"), \
                patch.object(p,"publish",return_value=(str(artifact),"joint")), \
                patch.object(installer,"replace",return_value=("prev","11")) as swap, \
                patch.object(release,"destination",return_value=str(dest)):
            self.cmd(keep,"runtimeCheck",sha=reviewed,expected="5",observed="5",checked=True)
            old_proof = keep["runtimeProof"]
            with self.assertRaisesRegex(p.Invalid,"实测"):
                self.cmd(rejected,"partialAccept",**self.decision(rows,rejected))
            result = self.cmd(keep,"partialAccept",**self.recheck_decision(rows,rejected))
            self.assertEqual(result,dict(retained=[keep["id"]],rejected=[rejected["id"]]))
            self.assertEqual(rejected["state"],"ready")
            self.assertEqual(keep["state"],"verify")
            self.assertNotEqual(keep["sha"],reviewed)
            self.assertNotEqual(keep["batch"]["key"],key)
            self.assertFalse(keep["accepted"] or keep["runtimeProof"] or keep["batchAccepted"])
            self.assertEqual(b.local["sha"],reviewed)
            # The returned item can be under repair while the retained item is rebuilt.
            b.running[rejected["id"]]=threading.Event()
            b.update(rejected,"coding","concurrent repair")
            b.sync_requested=False
            self.run_stage(keep,"testing")
            self.run_stage(keep,"packaging")
            b.sync_requested=False
            self.run_stage(keep,"installing")
            swap.assert_called_once()
            self.assertEqual(keep["state"],"review")
            self.assertEqual(p.head(dest),self.base)
            confirm="合并 main "+keep["sha"]+" v1.0.1 · "+keep["id"]
            keep["runtimeProof"]=old_proof
            with self.assertRaisesRegex(p.Invalid,"实测"):
                self.cmd(keep,"accept",confirm=confirm)
            self.cmd(keep,"runtimeCheck",sha=keep["sha"],expected="3",observed="3",checked=True)
            self.assertFalse(keep["accepted"])
            self.cmd(keep,"accept",confirm=confirm)
            proof=keep.pop("runtimeProof")
            with self.assertRaisesRegex(p.Invalid,"实测"):
                b.ship(keep,self.stop)
            keep["runtimeProof"]=proof
            self.run_stage(keep,"releasing")
            self.assertEqual(p.head(dest),keep["releaseSHA"])
            self.assertEqual(rejected["state"],"coding")

    def test_partial_mixed_survivors_recheck_together_without_authorizing_old_build(self):
        a,z,back=rows=self.joint_review(3)
        z["area"]="日历"
        with patch.object(p,"verify",return_value="joint"):
            self.cmd(a,"partialAccept",**self.recheck_decision(rows,back))
        self.assertEqual(batch.members(self.b,a),[a,z])
        self.assertTrue(all(x["state"]=="verify" and not x["accepted"] for x in (a,z)))
        self.assertFalse(back.get("batch"))
        self.assertEqual(back["returnCount"],1)
        batch.split(self.b,a,"split")
        self.assertTrue(all(x["state"]=="packready" and not x["batch"] for x in (a,z)))

    def test_partial_five_to_four_one_release_no_package(self):
        b = self.b
        rows = self.joint_review(5)
        rejected, leader = rows[:2]
        old = dict(b.local)
        original = [x["batchSource"]["sha"] for x in rows]
        dest = self.root/"remote.git"
        p.git(self.root,"clone","--bare",str(self.repo),str(dest))
        def test(root, **options):
            self.assertIsNone(options["runner"])
            self.assertFalse((root/"Sources/item0.swift").exists())
            for i in range(1,5):
                self.assertEqual((root/f"Sources/item{i}.swift").read_text(), f"item{i}\n")
            return 104
        with patch.object(p, "verify", return_value="joint"), patch.object(p, "test_build", side_effect=test) as tests, \
                patch.object(p, "package") as pack, patch.object(installer, "replace") as install, \
                patch.object(release, "destination", return_value=str(dest)):
            result = self.cmd(rows[-1], "partialAccept", **self.decision(rows,rejected))
            self.assertEqual(result, dict(approved=[x["id"] for x in rows[1:]], rejected=[rejected["id"]]))
            self.assertEqual(rejected["feedback"], ["修改 "+rejected["id"]])
            self.assertEqual(rejected["state"], "ready")
            self.assertFalse(rejected.get("batch"))
            self.assertFalse(rejected.get("testedSHA"))
            self.assertEqual(rejected["sha"], original[0])
            self.assertTrue(all(not x["artifact"] and not x["passed"] and x["state"]=="release" for x in rows[1:]))
            self.run_partial(leader)
            self.assertFalse(leader["error"], leader["error"])
            tests.assert_called_once()
            pack.assert_not_called()
            install.assert_not_called()
        self.assertEqual(b.local, old)
        self.assertEqual(p.head(dest), p.head(dest,"refs/tags/v1.0.1"))
        self.assertEqual(p.head(dest,"refs/heads/main^"), leader["sha"])
        self.assertNotIn("item0.swift",p.git(dest,"ls-tree","-r","--name-only","main"))
        self.assertEqual([p.head(b.work(x),"HEAD") for x in rows], original)
        self.assertTrue(all(x["state"]=="published" and x["passed"]==104 and x["releaseSHA"]==p.head(dest)
                            for x in rows[1:]))

    def test_partial_single_survivor_failure_and_retry(self):
        rows = self.joint_review(3)
        a, keep, c = rows
        with patch.object(p,"verify",return_value="joint"):
            self.cmd(a,"partialAccept",**self.decision(rows,a,c))
        self.assertEqual(keep["batch"]["ids"],[keep["id"]])
        self.assertEqual(c["feedback"],["修改 "+c["id"]])
        dest = self.root/"remote.git"
        p.git(self.root,"clone","--bare",str(self.repo),str(dest))
        with patch.object(release,"destination",return_value=str(dest)), patch.object(p,"test_build",side_effect=[99,100]):
            self.run_partial(keep)
            self.assertEqual(keep["state"],"accepted")
            self.assertIn("少于", keep["error"])
            self.assertEqual(p.head(dest),self.base)
            with self.assertRaises(p.Invalid):
                self.cmd(keep,"reinstall")
            self.cmd(keep,"release",text="1.0.1",confirm="推送 main "+keep["sha"]+" · "+keep["id"])
            self.run_partial(keep)
            self.assertEqual(keep["state"],"published",keep["error"])
        self.assertEqual(p.git(dest,"ls-tree","-r","--name-only","main","Sources"),
                         "Sources/Main.swift\nSources/item1.swift")

    def test_partial_stale_dependency_permissions_and_rollback(self):
        rows = self.joint_review()
        a, z = rows
        b = self.b
        payload = self.decision(rows,a)
        with patch.object(p,"verify",return_value="joint"):
            with self.assertRaises(p.Invalid):
                b.change(dict(payload,action="partialAccept",id=a["id"],rev=a["rev"],batchKey=a["batch"]["key"]),
                         origin="notion")
            for invalid in (dict(returns={}), dict(returns={a["id"]:"  "}), dict(returns={a["id"]:"a",z["id"]:"b"}),
                            dict(main="changed"),dict(members=[]),dict(confirm=""),dict(batchKey="changed")):
                with self.assertRaises(p.Invalid):
                    self.cmd(a,"partialAccept",**dict(payload,**invalid))
            with patch.dict(z,dependsOn=a["id"]), self.assertRaisesRegex(p.Invalid,z["id"]+" 依赖 "+a["id"]):
                self.cmd(a,"partialAccept",**payload)
            with patch.dict(b.local,hash="different"), self.assertRaisesRegex(p.Invalid,"本机安装版"):
                self.cmd(a,"partialAccept",**payload)
            write = b._record
            def fail_second(job,*args,**kwargs):
                if job is z:
                    raise OSError("disk full")
                write(job,*args,**kwargs)
            with patch.object(b,"_record",side_effect=fail_second), self.assertRaises(OSError):
                self.cmd(a,"partialAccept",**payload)
            self.assertEqual(self.decision(rows,a), payload)
            self.assertEqual([x["state"] for x in rows],["review","review"])
            self.assertFalse(a["feedback"])
            self.assertEqual(self.cmd(a,"partialAccept",**payload)["approved"],[z["id"]])

    def test_partial_same_file_independent_changes_exclude_returned_lines(self):
        a = self.task("first", change="first\nb\nc\nd\ne\nf\n")
        z = self.task("last", change="a\nb\nc\nd\ne\nlast\n")
        rows = self.joint_review(rows=[a,z])
        with patch.object(p,"verify",return_value="joint"):
            self.cmd(z,"partialAccept",**self.decision(rows,a))
        self.assertEqual((self.b.build_work(z)/"Sources/Main.swift").read_text(),"a\nb\nc\nd\ne\nlast\n")
        self.assertEqual((self.b.work(a)/"Sources/Main.swift").read_text(),"first\nb\nc\nd\ne\nf\n")
        self.assertNotEqual(z["sha"],self.b.local["sha"])
        self.assertEqual(z["state"],"release")
        self.assertEqual(a["state"],"ready")

    def test_partial_revalidate_commit_on_race_then_reject_stale_main(self):
        b = self.b
        rows = self.joint_review()
        a, z = rows
        select = batch._selected_tree
        def race(*args):
            sha = select(*args)
            b.update(a,"review","验收记录已变")
            return sha
        with patch.object(batch, "_selected_tree", side_effect=race), patch.object(p,"verify",return_value="joint"):
            with self.assertRaises(p.Invalid):
                self.cmd(a,"partialAccept",**self.decision(rows,z))
        self.assertTrue(all(x["state"]=="review" and not x["feedback"] for x in rows))
        with patch.object(p,"verify",return_value="different"), self.assertRaisesRegex(p.Invalid,"本机安装版"):
            self.cmd(a,"partialAccept",**self.decision(rows,z))
        with patch.object(p,"verify",return_value="joint"):
            self.cmd(a,"partialAccept",**self.decision(rows,z))
        b.main="f"*40
        with patch.object(release,"destination",return_value="unused"), patch.object(release,"push") as push, \
                patch.object(p,"test_build") as tests:
            self.run_partial(a)
            self.assertEqual(a["state"],"accepted")
            self.assertIn("main 已变化",a["error"])
            tests.assert_not_called()
            push.assert_not_called()
        self.cmd(a,"rebase")
        self.assertFalse(a["batch"])
        self.assertFalse(a["accepted"])
        self.assertEqual(a["state"],"packready")
        self.assertEqual(z["state"],"ready")

    def test_single_choice_does_not_wait_for_or_include_another_ready_job(self):
        b = self.b
        a, z = self.task("first"), self.task("second")
        pins = b.view()["reviewPrep"]["groups"][0]
        with self.assertRaises(p.Invalid):
            self.cmd(a, "prepareReview", main=b.main, members=pins, single=True)
        with self.assertRaises(p.Invalid):
            self.cmd(z, "prepareReview", main=b.main, members=[pins[0]], single=True)
        with self.assertRaises(p.Invalid):
            self.cmd(z, "prepareReview", main=b.main, members=[dict(pins[1],sha="changed")], single=True)
        self.cmd(z, "prepareReview", main=b.main, members=[pins[1]], single=True)
        self.assertFalse(a.get("reviewPin") or z.get("batch"))
        self.assertIsNone(b.select())
        b.sync_requested = False
        self.assertEqual(b.select(),(z,"packaging"))
        self.assertIn(z["id"],b.view()["reviewPrep"]["hold"])

    def test_auto_review_first_completed_without_batch_or_replacing_pending_app(self):
        b = self.b
        slow = self.task("slow","verify")
        fast = self.task("fast")
        self.assertTrue(b.view()["reviewPrep"]["automatic"])
        with b.lock:
            batch.schedule_one(b)
        self.assertEqual(fast["reviewPin"],fast["sha"])
        self.assertFalse(fast.get("batch") or fast.get("accepted"))
        self.assertTrue(b.sync_requested)
        b.sync_requested=False
        b.update(slow,"packready","later",passed=100,testedSHA=slow["sha"])
        batch.schedule_one(b)
        self.assertEqual(b.select(),(fast,"packaging"))
        self.assertFalse(slow.get("reviewPin"))
        for stage in ("packaging","staged","installing","review","release","releasing"):
            b.update(fast,stage,"in progress")
            batch.schedule_one(b)
            self.assertFalse(slow.get("reviewPin"),stage)
        b.update(fast,"published","confirmed")
        batch.schedule_one(b)
        self.assertEqual(slow["reviewPin"],slow["sha"])

    def test_auto_review_recognizes_source_base_and_resumes_after_dependency(self):
        b = self.b
        parent = self.task("parent")
        child = self.task("child")
        b.update(child,"packready","old record",base=parent["sha"],priority=True)
        self.assertEqual(b.view()["jobs"][-1]["dependsOn"],parent["id"])
        self.assertEqual(b.main_waits()[child["id"]],parent["id"])
        self.assertFalse(child.get("dependsOn"))
        batch.schedule_one(b)
        self.assertEqual(parent["reviewPin"],parent["sha"])
        self.assertFalse(child.get("reviewPin"))
        b.sync_requested=False
        b.update(child,"packready","linked",dependsOn=parent["id"],dependencyBase=parent["sha"])
        b.update(parent,"published","done")
        b.main="c"*40
        batch.schedule_one(b)
        self.assertEqual(child["reviewPin"],child["sha"])
        b.sync_requested=False
        b.migrate_outdated()
        self.assertEqual(child["state"],"inbox")
        self.assertEqual(child["carry"]["base"],parent["sha"])
        self.assertFalse(child["dependsOn"])

    def test_auto_review_can_be_switched_to_manual_but_never_by_notion(self):
        b = self.b
        a=self.task("a")
        with self.assertRaises(p.Invalid):
            b.change(dict(action="settings",autoReview=False),origin="notion")
        with self.assertRaises(p.Invalid):
            b.change(dict(action="settings",autoReview="true"))
        b.change(dict(action="settings",autoReview=False))
        b.change(dict(action="settings",testLimit=3))
        self.assertFalse(b.view()["reviewPrep"]["automatic"])
        batch.schedule_one(b)
        self.assertFalse(a.get("reviewPin"))
        b.change(dict(action="settings",autoReview=True,pause=True))
        batch.schedule_one(b)
        self.assertFalse(a.get("reviewPin"))
        b.change(dict(action="settings",pause=False))
        b.warning="offline"
        batch.schedule_one(b)
        self.assertFalse(a.get("reviewPin"))
        b.warning=""
        batch.schedule_one(b)
        self.assertEqual(a["reviewPin"],a["sha"])
