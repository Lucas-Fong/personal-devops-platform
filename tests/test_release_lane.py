"""Release scheduling, runner reuse and live counters in isolated workspaces."""
from pathlib import Path
from types import SimpleNamespace
import plistlib
import tempfile
import threading
import unittest
from unittest.mock import patch

from board import Board
import pipeline as p
import runner_cache


class ReleaseLane(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        with patch.object(Board, "refresh"):
            self.b = Board(self.home, self.home/"repo")
        self.addCleanup(self.b.db.close)
        self.b.target = self.home / "local.app"
        self.b.main = "a"*40

    def job(self, state, running=False, **fields):
        b = self.b
        key = b.change(dict(action="add", text="隔离测试"))["id"]
        j = b.jobs[key]
        b.update(j, state, "测试任务", base=b.main, **fields)
        b.sync_requested = False
        if running:
            b.running[key] = threading.Event()
        return j

    def test_release_does_not_queue_behind_swift_or_beta(self):
        for phase in ("testing", "packaging", "review"):
            with self.subTest(phase):
                self.b.jobs.clear()
                self.b.running.clear()
                self.job(phase, True, betaBuilding=phase=="review")
                self.job("verify", priority=True)
                j = self.job("release")
                self.assertEqual(self.b.select(), (j, "releasing"))
                self.b.update(j, "releasing", "复核")
                self.b.running[j["id"]] = threading.Event()
                self.job("release")
                selected = self.b.select()
                if phase in ("testing", "packaging"):
                    self.assertEqual(selected[1], "testing")
                else:
                    self.assertIsNone(selected)

    def test_publish_has_priority_and_keeps_build_slot_available(self):
        self.job("staged", priority=True)
        other = self.job("verify", priority=True)
        j = self.job("release")
        b = self.b
        b.cfg["pause"] = True
        self.assertIsNone(b.select())
        b.cfg["pause"] = False
        self.assertEqual(b.select(), (j, "releasing"))
        b.update(j, "releasing", "复核")
        b.running[j["id"]] = threading.Event()
        self.assertEqual(b.select(), (other, "testing"))
        b.update(other, "staged", "已签名")
        self.assertIsNone(b.select())
        self.job("rollback")
        self.assertIsNone(b.select())

    def test_no_publish_during_install_or_rollback(self):
        active = self.job("installing", True)
        self.job("release")
        self.assertIsNone(self.b.select())
        self.b.update(active, "rollingback", "回退")
        self.assertIsNone(self.b.select())

    def test_testing_overlaps_previous_package_and_frees_slot_when_waiting(self):
        b = self.b
        b.change(dict(action="settings",packLimit=1))
        b.target = None
        first = self.job("verify", sha="a")
        second = self.job("verify", sha="b")
        third = self.job("verify", sha="c")
        packing, finish, tested = threading.Event(), threading.Event(), threading.Event()
        def check(root, **kwargs):
            if packing.is_set() and not finish.is_set():
                tested.set()
            return 42
        def package(root, **kwargs):
            packing.set()
            self.assertTrue(finish.wait(8))
            return root / "isolated.app"
        def start(j, stage):
            with b.lock:
                self.assertEqual(b.select(), (j,stage))
                stop = b.running[j["id"]] = threading.Event()
                b.update(j, stage, "运行")
                worker = threading.Thread(target=b.execute, args=(j,stage,stop))
                worker.start()
                return worker
        with patch.object(p,"export_tree"), patch.object(p,"test_build",side_effect=check), \
                patch.object(p,"package",side_effect=package), patch.object(p,"publish",return_value=("test.app","signed")):
            start(first,"testing").join(5)
            worker = start(first,"packaging")
            try:
                self.assertTrue(packing.wait(5))
                start(second,"testing").join(5)
                self.assertTrue(tested.is_set())
                self.assertEqual(second["state"], "packready")
                start(third,"testing").join(5)
                self.assertIsNone(b.select())
            finally:
                finish.set()
                worker.join(5)
            self.assertEqual(first["state"], "review")
            self.assertEqual(b.select(), (second,"packaging"))
            start(second,"packaging").join(5)
            self.assertEqual(b.select(), (third,"packaging"))

    def test_two_tests_and_two_packages_really_overlap_and_cancel_independently(self):
        b = self.b
        b.target = None
        ready = [self.job("packready",sha=k,testedSHA=k,passed=5) for k in ("a","b","c")]
        tests = [self.job("verify",sha=k) for k in ("d","e","f")]
        started = threading.Barrier(5, timeout=8)
        finish = threading.Event()
        seen = {}
        def export(work,root,sha):
            (root/"sha").write_text(sha)
        def build(root, *, jobs, stop, **opts):
            sha = (root/"sha").read_text()
            seen[sha] = (root, jobs)
            started.wait()
            self.assertTrue(finish.wait(8))
            if stop.is_set():
                raise p.Stopped()
            return 5 if sha in ("d","e") else root/"candidate"
        threads = []
        with patch("board.shutil.disk_usage",return_value=SimpleNamespace(free=6*2**30)), \
                patch.object(p,"export_tree",side_effect=export), patch.object(p,"test_build",side_effect=build), \
                patch.object(p,"package",side_effect=build), patch.object(p,"publish",return_value=("app","signed")):
            try:
                with b.lock:
                    for j in ready[:2] + tests[:2]:
                        stage = "testing" if j in tests else "packaging"
                        self.assertEqual(b.select(), (j,stage))
                        stop = b.running[j["id"]] = threading.Event()
                        b.update(j,stage,"并行")
                        worker = threading.Thread(target=b.execute, args=(j,stage,stop))
                        worker.start()
                        threads.append(worker)
                    self.assertIsNone(b.select())
                started.wait()
                self.assertEqual(set(seen), set("abde"))
                self.assertEqual(len({root for root,_ in seen.values()}),4)
                self.assertEqual({n for _,n in seen.values()}, {2})
                b.change(dict(action="pause",id=tests[0]["id"],rev=tests[0]["rev"]))
            finally:
                finish.set()
                for worker in threads:
                    worker.join(5)
            self.assertFalse(b.running)
            self.assertEqual([j["state"] for j in ready],["review","review","packready"])
            self.assertEqual([j["state"] for j in tests],["paused","packready","verify"])
            self.assertEqual(b.select(),(ready[2],"packaging"))

    def test_independent_limits_persist_and_downgrade_does_not_cancel(self):
        b = self.b
        b.save("settings",dict(pause=False,limit=3))
        def reopen():
            with patch.object(Board,"refresh"):
                new = Board(self.home,self.home/"repo")
            self.addCleanup(new.db.close)
            return new
        self.b = b = reopen()
        self.assertEqual(b.cfg, dict(limit=3,pause=False,testLimit=2,packLimit=2))
        for value in (0,5,True,"2",1.5):
            with self.assertRaises(p.Invalid):
                b.change(dict(action="settings",testLimit=3,packLimit=value))
        self.assertEqual(b.cfg["testLimit"],2)
        self.job("testing",True)
        self.job("testing",True)
        self.job("packaging",True)
        self.job("packready")
        next_test = self.job("verify")
        with patch("board.shutil.disk_usage",return_value=SimpleNamespace(free=6*2**30)):
            b.change(dict(action="settings",testLimit=3,packLimit=1))
            self.assertEqual(b.select(), (next_test,"testing"))
            self.job("testing",True)
            b.change(dict(action="settings",testLimit=4,packLimit=4))
            self.assertIsNone(b.select())
            b.change(dict(action="settings",testLimit=1))
            self.assertFalse(any(event.is_set() for event in b.running.values()))
        b.change(dict(action="settings",pause=True))
        self.assertEqual(reopen().cfg,dict(limit=3,pause=True,testLimit=1,packLimit=4))

    def test_disk_pressure_defers_build_and_recovers_without_retry(self):
        self.job("packaging",True)
        pending = self.job("verify")
        with patch("board.shutil.disk_usage",return_value=SimpleNamespace(free=2*2**30)) as space:
            self.assertIsNone(self.b.select())
            self.assertIn("磁盘", self.b.view()["buildHold"])
            space.return_value.free += 2**30
            self.assertEqual(self.b.select(), (pending,"testing"))
            self.assertFalse(self.b.view()["buildHold"])

    def test_pack_queue_survives_pause_restart_and_rejects_changed_commit(self):
        b = self.b
        j = self.job("packready", sha="a", testedSHA="a", passed=3)
        b.change(dict(action="pause", id=j["id"], rev=j["rev"]))
        b.change(dict(action="settings", pause=True))
        b.change(dict(action="resume", id=j["id"], rev=j["rev"]))
        with patch.object(Board,"refresh"):
            b = Board(self.home, self.home/"repo")
        self.addCleanup(b.db.close)
        j = b.jobs[j["id"]]
        self.assertIsNone(b.select())
        b.change(dict(action="settings", pause=False))
        self.assertEqual(b.select(), (j,"packaging"))
        b.update(j,"packaging","开始打包",sha="b")
        with patch.object(p,"package") as package:
            b.execute(j,"packaging",threading.Event())
            package.assert_not_called()
        self.assertEqual((j["state"],j["resume"]), ("error","verify"))

    def test_main_change_migrates_only_requested_pack_and_retains_changes(self):
        j = self.job("packready", sha="candidate", testedSHA="candidate", passed=42)
        self.b.main, self.b.sync_remote, self.b.synced = "new", True, "confirmed"
        self.b.migrate_outdated()
        self.assertEqual((j["state"],j["passed"],j["sha"]), ("packready",42,"candidate"))
        self.assertIsNone(self.b.select())
        pins = self.b.view()["reviewPrep"]["groups"][0]
        self.b.change(dict(action="prepareReview",id=j["id"],rev=j["rev"],members=pins,main="new"))
        self.assertIsNone(self.b.select())
        self.b.sync_requested = False
        self.b.migrate_outdated()
        self.assertEqual((j["state"],j["passed"],j["carry"]["sha"]), ("inbox",0,"candidate"))

    def test_install_can_overlap_both_builds_but_not_another_install(self):
        self.job("testing", True)
        self.job("packaging", True)
        first = self.job("staged")
        self.job("staged")
        self.assertEqual(self.b.select(), (first,"installing"))
        self.b.update(first,"installing","安装")
        self.b.running[first["id"]] = threading.Event()
        self.job("release")
        self.assertIsNone(self.b.select())

    def test_live_progress_is_ephemeral_and_per_job(self):
        b = self.b
        j = self.job("releasing", True)
        other = self.job("testing", True)
        before = (j["rev"], len(j["events"]))
        parser = p.TestProgress(b.report_tests(j, True))
        parser.read(b"[13/55] Compiling\r[14/56] Linking\nPASS")
        self.assertEqual(b.view()["jobs"][0]["testProgress"]["current"], 14)
        parser.read(b": one\nFAIL: two\nPASS: three\n")
        view = b.view()["jobs"]
        self.assertEqual(view[0]["testProgress"], dict(phase="test", current=2, total=0, cached=True))
        self.assertIsNone(view[1]["testProgress"])
        self.assertEqual(before, (j["rev"], len(j["events"])))
        self.assertNotIn("testProgress", j)
        with patch.object(b, "ship", side_effect=p.Invalid("复测失败")):
            b.execute(j, "releasing", b.running[j["id"]])
        self.assertNotIn(j["id"], b.test_progress)
        self.assertIn(other["id"], b.running)

    def test_partial_retest_never_pushes(self):
        j = self.job("releasing", True, passed=599, accepted="candidate", sha="candidate",
                     artifact="app", checksum="ok", releaseSHA="sha", releaseDir=str(self.home))
        with patch.object(p, "verify", return_value="ok"), patch("release.destination"), \
                patch.object(p, "export_tree"), patch.object(p, "test_build", return_value=598), \
                patch("release.push") as push:
            self.b.execute(j, "releasing", self.b.running[j["id"]])
        self.assertEqual(j["state"], "accepted")
        self.assertIn("少于验收", j["error"])
        push.assert_not_called()

    def test_accept_and_publish_during_packaging_compiles_once_and_executes_twice(self):
        b = self.b
        b.revision = "1.0.0"
        app = self.home / "review.app"
        app.mkdir()
        j = self.job("testing", True, sha="candidate")
        calls = []

        def export(repo, root, sha):
            (root / "Package.swift").write_text("fixture")
            (root / "Resources").mkdir()
            info = dict(CFBundleShortVersionString="1.0.1" if sha == "release" else "1.0.0",
                        CFBundleVersion="2" if sha == "release" else "1")
            (root / p.PLIST).write_bytes(plistlib.dumps(info))

        def sandbox(root, args, **opts):
            if args[0] == "/usr/bin/swift":
                self.assertEqual(args[1], "build")
                calls.append("compile")
                binary = root / ".build/debug" / p.RUNNER
                binary.parent.mkdir(parents=True)
                binary.write_bytes(b"runner")
                return ""
            self.assertEqual(Path(args[0]).read_bytes(), b"runner")
            calls.append(plistlib.loads((root / p.PLIST).read_bytes())["CFBundleShortVersionString"])
            opts["observe"](b"PASS: test\n")
            self.assertEqual(b.test_progress[j["id"]]["cached"], len(calls) == 3)
            return "PASS: test"

        import hashlib
        with patch.object(runner_cache, "MANIFEST", hashlib.sha256(b"fixture").hexdigest()), \
                patch.object(p, "run", return_value="swift"), patch.object(p, "export_tree", side_effect=export), \
                patch.object(p, "sandbox", side_effect=sandbox), patch.object(p, "verify", return_value="signed"), \
                patch.object(p, "package"), patch.object(p, "publish", return_value=(str(app), "signed")), \
                patch("release.destination", return_value="local"), patch("release.prepare", return_value="release"), \
                patch("release.push") as push:
            b.execute(j, "testing", b.running[j["id"]])
            self.assertEqual(b.select(), (j, "packaging"))
            b.update(j, "packaging", "开始打包")
            b.execute(j, "packaging", threading.Event())
            self.assertEqual(j["state"], "staged", j["error"])
            self.assertTrue(j["runnerStamp"])
            b.local = dict(sha=j["sha"])
            b.update(j, "review", "验收")
            other = self.job("packaging", True)
            b.change(dict(action="accept", id=j["id"], rev=j["rev"], confirm="合并 main candidate v1.0.1"))
            self.assertEqual(b.select(), (j, "releasing"))
            b.update(j, "releasing", "复测")
            stop = b.running[j["id"]] = threading.Event()
            b.execute(j, "releasing", stop)
            self.assertEqual(j["state"], "published", j["error"])
            push.assert_called_once()
        self.assertEqual(calls, ["compile", "1.0.0", "1.0.1"])
        self.assertFalse(runner_cache.RunnerCache(self.home, j["id"]).path.exists())
        self.assertIn(other["id"], b.running)
        self.assertTrue(b.sync_requested)


class RunnerReuse(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "export"
        self.info = self.root / p.PLIST
        self.info.parent.mkdir(parents=True)
        self.plist("1.0.0", "1")
        self.manifest = self.root / "Package.swift"
        self.manifest.write_text("test manifest")
        self.source = self.root / "Test.swift"
        self.source.write_text("original")
        self.enterContext(patch.object(runner_cache, "MANIFEST", p.digest(self.manifest)))
        self.tool = self.enterContext(patch.object(p, "run", return_value="swift"))
        self.cache = runner_cache.RunnerCache(self.home, "N-011")
        self.binary = self.home / "binary"
        self.binary.write_bytes(b"verified executable")
        self.key = runner_cache.fingerprint(self.root, "sha")
        self.assertTrue(self.key)
        self.stamp = self.cache.capture(self.binary, self.key)
        self.assertTrue(self.stamp)

    def plist(self, number, build, name="Nexus"):
        self.info.write_bytes(plistlib.dumps(dict(CFBundleVersion=build, CFBundleName=name,
                                                   CFBundleShortVersionString=number)))

    def test_version_only_reuses_private_copy_and_reruns_all_tests(self):
        self.plist("1.0.1", "2")
        runner = self.cache.restore(self.root, "sha", self.stamp)
        self.assertEqual(runner.read_bytes(), self.binary.read_bytes())
        runner.write_bytes(b"changed in isolated export")
        self.assertEqual(self.cache.path.read_bytes(), self.binary.read_bytes())
        with patch.object(p, "sandbox", return_value="PASS: first\nPASS: second") as sandbox:
            self.assertEqual(p.test_build(self.root, runner=runner), 2)
            self.assertEqual(sandbox.call_args.args, (self.root, [str(runner)]))
            sandbox.return_value = "PASS: first\nFAIL: second"
            with self.assertRaises(p.Invalid):
                p.test_build(self.root, runner=runner)
        self.cache.discard()
        self.assertFalse(self.cache.path.exists())

    def test_drift_misses_cache_and_falls_back_to_full_swift(self):
        def miss(sha="sha"):
            self.assertIsNone(self.cache.restore(self.root, sha, self.stamp))
        miss("another")
        self.tool.return_value = "new toolchain"
        miss()
        self.tool.return_value = "swift"
        self.plist("1.0.1", "2", "Other")
        miss()
        self.plist("1.0.1", "2")
        self.source.write_text("new source")
        miss()
        self.source.write_text("original")
        self.manifest.write_text("changed build rules")
        miss()
        self.manifest.write_text("test manifest")
        self.cache.path.write_bytes(b"tampered")
        miss()
        with patch.object(p, "sandbox", return_value="PASS: checked") as sandbox:
            self.assertEqual(p.test_build(self.root), 1)
            self.assertEqual(sandbox.call_args.args[1][:2], ["/usr/bin/swift","run"])

    def test_symlinks_and_cross_job_reuse_are_rejected(self):
        self.assertIsNone(runner_cache.RunnerCache(self.home, "N-012").restore(self.root, "sha", self.stamp))
        self.cache.path.unlink()
        self.cache.path.symlink_to(self.binary)
        self.assertIsNone(self.cache.restore(self.root, "sha", self.stamp))

    def package_keys(self):
        scripts = self.root/"Scripts"
        scripts.mkdir()
        main = scripts/"build-app.sh"
        cli = scripts/"bundle-wecom-cli.sh"
        main.write_text("known package script")
        cli.write_text("known bundle script")
        self.enterContext(patch.object(p, "LOCAL_BUILD_SCRIPT", p.digest(main)))
        self.enterContext(patch.object(runner_cache, "CLI_SCRIPT", p.digest(cli)))
        return runner_cache.evidence(self.root,"old")

    def test_distinct_test_runner_and_signed_bundle_inputs(self):
        old = self.package_keys()
        def keys():
            return runner_cache.evidence(self.root, "new")
        same = keys()
        self.assertNotEqual(same["key"],old["key"])
        for name in ("exact","runner","binary","bundle"):
            self.assertEqual(same[name],old[name])
        notes = self.root/"README.md"
        notes.write_text("changed docs")
        docs = keys()
        self.assertNotEqual(docs["exact"],old["exact"])
        self.assertEqual(docs["bundle"],old["bundle"])
        self.assertEqual(docs["runner"],old["runner"])
        self.plist("1.0.1","2","Nexus")
        version = keys()
        self.assertNotEqual(version["bundle"],docs["bundle"])
        self.assertNotEqual(version["exact"],docs["exact"])
        self.assertEqual(version["binary"],docs["binary"])
        app = self.root/"Sources/NotchUsage/Main.swift"
        app.parent.mkdir(parents=True)
        app.write_text("ui")
        ui = keys()
        self.assertNotEqual(ui["binary"],version["binary"])
        self.assertEqual(ui["runner"],version["runner"])
        core = self.root/"Sources/NotchUsageCore/Core.swift"
        core.parent.mkdir()
        core.write_text("core")
        self.assertNotEqual(keys()["runner"],ui["runner"])
        (self.root/"Scripts/build-app.sh").write_text("different")
        self.assertNotIn("bundle",keys())
        self.assertNotIn("binary",keys())

    def test_old_package_requires_same_job_commit_and_valid_signature(self):
        keys = self.package_keys()
        app = self.home/"releases/N-011/snapshot/Nexus.app"
        app.mkdir(parents=True)
        proof = dict(sha="old", checksum="valid", artifact=str(app),
                     packageStamp=dict(sha="old",bundle=keys["bundle"],binary=keys["binary"]))
        def prior(**changes):
            return runner_cache.prior_app(self.home,dict(id="N-011",priorBuild=dict(proof,**changes)),keys,"bundle")
        with patch.object(p,"verify",return_value="valid") as verify:
            self.assertEqual(prior(),app)
            self.assertIsNone(prior(sha="other"))
            self.assertIsNone(prior(artifact=str(self.home/"releases/N-012/snapshot/Nexus.app")))
            self.assertIsNone(prior(packageStamp=None))
            verify.return_value="unexpected"
            self.assertIsNone(prior())
            verify.side_effect=p.Invalid("signature invalid")
            self.assertIsNone(prior())

    def test_same_tree_skips_duplicate_work_but_docs_retest_and_corruption_rebuilds(self):
        keys = self.package_keys()
        import shutil
        with patch.object(Board,"refresh"):
            b = Board(self.home,self.home/"repo")
        self.addCleanup(b.db.close)
        key=b.change(dict(action="add",text="迁移验证"))["id"]
        j=b.jobs[key]
        b.target=self.home/"local.app"
        cache=runner_cache.RunnerCache(self.home,key)
        proof=cache.capture(self.binary, keys["key"])
        proof.update(sha="old",exact=keys["exact"],runner=keys["runner"])
        app=self.home/"releases"/key/"candidate"/"Nexus.app"
        app.mkdir(parents=True)
        prior=dict(sha="old",passed=3,runnerStamp=proof,checksum="valid",artifact=str(app),
                   packageStamp=dict(sha="old",binary=keys["binary"],bundle=keys["bundle"]))
        def export(work,dest,sha):
            shutil.copytree(self.root,dest,dirs_exist_ok=True)
        def validate():
            b.update(j,"testing","核对",base="main",sha="new",priorBuild=prior,passed=0,
                     artifact="",checksum="",reused=[])
            b.validate(j,threading.Event())
        with patch.object(p,"export_tree",side_effect=export),patch.object(p,"verify",return_value="valid"), \
                patch.object(p,"test_build",return_value=3) as tests,patch.object(p,"package") as package:
            validate()
            self.assertEqual((j["state"],j["testedSHA"],j["passed"]),("staged","new",3))
            self.assertEqual(j["reused"],["测试结果","签名包"])
            self.assertFalse(j["accepted"])
            tests.assert_not_called()
            (self.root/"README.md").write_text("changed")
            validate()
            self.assertEqual(j["reused"],["测试程序","签名包"])
            self.assertIsNotNone(tests.call_args.kwargs["runner"])
            tests.return_value=2
            with self.assertRaisesRegex(p.Invalid,"少于"):
                validate()
            tests.return_value=3
            cache.path.write_bytes(b"corrupt")
            self.source.write_text("changed code")
            validate()
            self.assertIsNone(tests.call_args.kwargs["runner"])
            self.assertEqual(j["state"],"packready")
            package.assert_not_called()
