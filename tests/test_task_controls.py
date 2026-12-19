"""Task-level controls, isolated from real queues, remotes and installed apps."""
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from board import Board
import pipeline as p


class TaskControls(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.board = self.open()

    def open(self):
        with patch.object(Board, "refresh"):
            b = Board(self.home, self.home/"repo")
        self.addCleanup(b.db.close)
        b.main = "a"*40
        return b

    def add(self, state, kind="nexus", **changes):
        b = self.board
        project = "nexus"
        if kind != "nexus":
            project = b.change(dict(action="project", name=kind, kind=kind))["id"]
        key = b.change(dict(action="add", text="测试"+state, project=project))["id"]
        j = b.jobs[key]
        b.update(j, state, "准备", dispatchPending=False, **changes)
        b.sync_requested = False
        return j

    def act(self, j, action, **changes):
        return self.board.change(dict(id=j["id"], rev=j["rev"], action=action, **changes))

    def test_event_origins_survive_restart_and_ignore_client_labels(self):
        j = self.add("error", resume="verify")
        self.act(j, "resume", origin="auto", operation="accept")
        self.act(j, "pause")
        self.act(j, "resume")
        events = self.open().jobs[j["id"]]["events"]
        self.assertEqual([(e["origin"], e.get("operation")) for e in events], [
            ("local", "add"), ("auto", None), ("local", "resume"),
            ("local", "pause"), ("local", "resume")])
        self.assertEqual([events[k]["fromState"] for k in (2, 4)], ["error", "paused"])
        self.assertNotIn("origin", j)

    def test_manual_repair_request_and_automatic_repair_are_distinct(self):
        j = self.add("testing", sha="a"*40)
        error = "compile command failed due to signal 6"
        self.board.verification_failed(j, error)
        self.assertEqual(j["events"][-1]["origin"], "auto")
        self.board.update(j, "testing", "复测")
        self.board.verification_failed(j, error)
        self.assertEqual(j["state"], "error")
        self.act(j, "repair")
        self.assertEqual(j["events"][-1]["origin"], "local")
        self.assertEqual(j["events"][-1]["operation"], "repair")

    def test_pause_shelve_and_resume_all_profiles(self):
        for kind, stage in (("manual", "doing"), ("dev", "ready"), ("work", "review"),
                            ("nexus", "waiting"), ("nexus", "accepted")):
            with self.subTest(kind=kind, stage=stage):
                j = self.add(stage, kind, question="哪一天？", feedback=["保留"], priority=True)
                self.act(j, "pause")
                self.assertEqual(j["resume"], stage)
                self.act(j, "shelve")
                self.assertEqual(j["state"], "shelved")
                with self.assertRaises(p.Invalid):
                    self.act(j, "feedback", text="误操作")
                self.act(j, "resume")
                self.assertEqual((j["state"], j["question"], j["feedback"], j["priority"]),
                                 (stage, "哪一天？", ["保留"], True))

    def test_pausing_error_preserves_retry_point(self):
        j = self.add("error", error="编译失败", resume="verify")
        self.act(j, "pause")
        self.act(j, "resume")
        self.assertEqual((j["state"], j["error"]), ("verify", ""))

    def test_no_replay_of_queued_release_or_rollback(self):
        for stage, dest in (("release","accepted"), ("rollback","review")):
            j = self.add(stage)
            self.act(j, "shelve")
            self.act(j, "resume")
            self.assertEqual(j["state"], dest)
            self.assertIsNone(self.board.select())

    def test_cancel_is_confirmed_revision_checked_and_terminal(self):
        j = self.add("accepted", accepted="abc", sha="abc", artifact="文件", feedback=["原反馈"])
        for confirm in ("", "N-404"):
            with self.assertRaises(p.Invalid):
                self.act(j, "cancel", confirm=confirm)
        rev = j["rev"]
        self.act(j, "pause")
        with self.assertRaises(p.Invalid):
            self.board.change(dict(action="cancel", id=j["id"], rev=rev, confirm=j["id"]))
        self.act(j, "cancel", confirm=j["id"])
        self.assertEqual((j["state"],j["accepted"],j["resume"]), ("cancelled","",""))
        self.assertEqual((j["artifact"], j["sha"], j["feedback"]), ("文件","abc",["原反馈"]))
        for op in ("resume", "feedback", "refresh", "release", "archive", "restore", "reinstall"):
            with self.assertRaises(p.Invalid):
                self.act(j, op, text="修改")
        self.assertEqual(self.open().jobs[j["id"]]["state"], "cancelled")
        self.assertFalse(self.board.cfg["pause"])

    def test_closed_states_not_cancellable(self):
        for state in ("done","published","archived"):
            j = self.add(state)
            for op in ("pause","shelve","cancel"):
                with self.assertRaises(p.Invalid):
                    self.act(j, op, confirm=j["id"])

    def test_stopping_review_unblocks_next_install_and_restores_safely(self):
        b = self.board
        j = self.add("review", sha="one", checksum="old", base=b.main, expectedApp="initial")
        later = self.add("staged", base=b.main)
        b.target = self.home/"fake.app"
        b.local = {"sha": "one"}
        self.assertIsNone(b.select())
        with patch.object(p, "verify", return_value="old"):
            self.act(j, "pause")
            self.assertEqual(b.select(), (later,"installing"))
            self.act(j, "resume")
            self.assertEqual(j["state"], "review")
        self.act(j, "shelve")
        self.assertEqual(b.select(), (later,"installing"))
        b.update(later, "review", "另一项已安装")
        b.local = {"sha": "two", "hash": "new"}
        with patch.object(p, "verify", return_value="new"):
            self.act(j, "resume")
        self.assertEqual((j["state"], j["expectedApp"]), ("staged","initial"))
        b.sync_requested = False
        self.assertIsNone(b.select())
        self.act(later, "cancel", confirm=later["id"])
        self.assertEqual(b.select(), (j,"installing"))

    def test_resuming_review_does_not_authorize_overwriting_external_install(self):
        b = self.board
        j = self.add("review", sha="one", checksum="old", base=b.main, expectedApp="initial",
                     passed=5, artifact=str(self.home/"candidate.app"))
        b.target = self.home/"fake.app"
        b.local = {"sha": "one", "hash": "old"}
        self.act(j, "shelve")
        with patch.object(p, "verify", return_value="external"), patch("installer.replace") as replace:
            self.act(j, "resume")
            self.assertEqual(j["state"],"staged")
            with self.assertRaisesRegex(p.Invalid, "本机安装已被其他任务更新"):
                b.install(j)
            replace.assert_not_called()

    def test_cancel_real_child_releases_only_its_slot_and_module(self):
        b = self.board
        j = self.add("coding", area="设置")
        waiting = self.add("ready", area="设置")
        other = self.add("coding", area="对话")
        foreign = b.running[other["id"]] = threading.Event()
        stop = b.running[j["id"]] = threading.Event()
        started = self.home/"started"
        def work(*args):
            p.run([sys.executable,"-c", "import time; open('started','w').close(); time.sleep(12)"],
                  self.home, stop=stop)
        with patch.object(b,"code",side_effect=work):
            thread = threading.Thread(target=b.execute, args=(j,"coding",stop))
            thread.start()
            try:
                until = time.monotonic()+4
                while not started.exists() and time.monotonic() < until:
                    time.sleep(.02)
                self.assertTrue(started.exists())
                self.assertIsNone(b.select())
                with b.lock:
                    self.act(j,"cancel",confirm=j["id"])
                    self.assertEqual((j["state"], j["stopRequested"]), ("coding","cancelled"))
                    self.assertTrue(stop.is_set())
                    self.assertIsNone(b.select())
                    with self.assertRaises(p.Invalid):
                        self.act(j,"pause")
            finally:
                stop.set()
                thread.join(6)
        self.assertFalse(thread.is_alive())
        self.assertEqual(j["state"],"cancelled")
        self.assertEqual(list(b.running), [other["id"]])
        self.assertFalse(foreign.is_set())
        self.assertEqual(b.select(), (waiting,"coding"))

    def test_late_success_cannot_override_a_stop(self):
        b = self.board
        j = self.add("coding", area="设置")
        stop = b.running[j["id"]] = threading.Event()
        def late(*args):
            self.act(j,"shelve")
            b.update(j, "verify", "已完成提交", sha="saved")
        with patch.object(b, "code", side_effect=late):
            b.execute(j, "coding", stop)
        self.assertEqual((j["state"], j["resume"], j["sha"]), ("shelved","verify","saved"))
        self.assertIsNone(b.select())
        self.act(j,"resume")
        self.assertEqual(b.select(), (j, "testing"))

    def test_restart_finishes_pending_controls_from_durable_checkpoint(self):
        for stage, op, target, resume in (("testing","pause","paused","verify"),
                                          ("packaging","shelve","shelved","verify"),
                                          ("planning","cancel","cancelled","")):
            j = self.add(stage)
            self.board.running[j["id"]] = threading.Event()
            self.act(j, op, confirm=j["id"])
            restarted = self.open()
            recovered = restarted.jobs[j["id"]]
            self.assertEqual((recovered["state"], recovered["resume"]), (target,resume))
            self.assertEqual([e["origin"] for e in recovered["events"][-2:]], ["local", "auto"])
            self.assertEqual(recovered["events"][-2]["operation"], op)
            self.assertFalse(recovered.get("stopRequested"))
            self.assertIsNone(restarted.select())

    def test_no_stop_after_irreversible_boundary(self):
        b = self.board
        for stage in ("releasing","installing","rollingback"):
            j = self.add(stage)
            stop = b.running[j["id"]] = threading.Event()
            b.protect_commit(j)
            self.assertTrue(b.view()["jobs"][-1]["committing"])
            for op in ("pause","cancel","shelve"):
                with self.assertRaises(p.Invalid):
                    self.act(j, op, confirm=j["id"])
            self.assertFalse(stop.is_set())

    def test_stop_before_install_does_not_replace_or_request_exit(self):
        b = self.board
        j = self.add("installing", passed=10, sha="saved", base=b.main, checksum="new",
                     expectedApp="old", artifact=str(self.home/"app"))
        b.target = self.home/"fake.app"
        stop = b.running[j["id"]] = threading.Event()
        def prepare(*args):
            self.act(j, "cancel", confirm=j["id"])
            args[-1]("snapshot","old")
            self.fail("不能进入替换步骤")
        with patch("installer.replace",side_effect=prepare), patch.object(p,"verify",return_value="old"):
            b.execute(j,"installing",stop)
        self.assertEqual(j["state"],"cancelled")
        self.assertEqual(b.local, {})

    def test_stop_at_end_of_release_test_prevents_push(self):
        b = self.board
        j = self.add("releasing", passed=1, sha="a", accepted="a", artifact="mock", checksum="signed",
                     releaseSHA="sha", releaseDir=str(self.home), number="1.0.0")
        stop = b.running[j["id"]] = threading.Event()
        def tested(*args,**kw):
            self.act(j,"pause")
            return 2
        with patch.object(b,"check_work"), patch.object(p,"verify",return_value="signed"), \
             patch("release.destination",return_value="mock"), patch.object(p,"export_tree"), \
             patch.object(p,"test_build",side_effect=tested), patch("release.push") as push:
            b.execute(j,"releasing",stop)
            push.assert_not_called()
        self.assertEqual((j["state"], j["resume"]), ("paused","accepted"))
        self.act(j,"resume")
        self.assertIsNone(b.select())

    def test_inactive_chat_notes_stop_and_do_not_reschedule(self):
        b = self.board
        b.linked = True
        j = self.add("review", conversation={"id":"abc"})
        event = b.chat_sync[j["id"]] = threading.Event()
        self.act(j,"pause")
        self.assertTrue(event.is_set())
        b.chat_sync.clear()
        with patch("threading.Thread") as thread:
            b.schedule_note()
            self.act(j,"shelve")
            b.schedule_note()
            self.act(j,"cancel",confirm=j["id"])
            b.schedule_note()
            thread.assert_not_called()
