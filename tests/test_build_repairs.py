"""Isolated verification loop, with no project changes, network or model calls."""
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from board import Board
import pipeline as p

CRASH = ("error: compile command failed due to signal 6 (use -v to see invocation)\n"
         "<unknown>:0: error: fatal error encountered during compilation")
SYMBOL = "$s14NotchUsageCore21CollectionDestinationOScA_pSgIeAghyg_ACIeAghn_TR"
LOG = (CRASH + "\n<unknown>:0: note: SmallVector unable to grow. token=" + "confidential\n" +
       "0. Program arguments: swift-frontend " + "Sources/Foo.swift " * 1500 +
       '\n1. Apple Swift version 6.3.3\n3. While emitting IR SIL function "@' + SYMBOL + '".')


class RepairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.enterContext(patch.object(Board, "refresh"))
        self.enterContext(patch.object(p, "export_tree"))
        self.reload()
        key = self.board.change(dict(action="add", text="调整设置页"))["id"]
        self.job = self.board.jobs[key]
        self.board.update(self.job, "verify", "改动已提交 · aaaaaaaa", base="b"*40, sha="a"*40, rounds=1)

    def reload(self):
        self.board = Board(self.home, self.home/"repo")
        self.addCleanup(self.board.db.close)
        if self.board.jobs:
            self.job = next(iter(self.board.jobs.values()))

    def act(self, action, **extra):
        self.board.change(dict(action=action, id=self.job["id"], rev=self.job["rev"], **extra))

    def fail_verification(self, message, *, packaging=True):
        self.board.update(self.job, "testing", "开始测试")
        test = None if packaging else p.Invalid(message)
        with patch.object(p, "test_build", return_value=584, side_effect=test), \
                patch.object(p, "package", side_effect=p.Invalid(message)):
            self.run_verification()

    def run_verification(self):
        self.board.execute(self.job, "testing", threading.Event())
        if self.job["state"] == "packready":
            self.assertEqual(self.board.select(), (self.job, "packaging"))
            self.board.update(self.job, "packaging", "开始打包")
            self.board.execute(self.job, "packaging", threading.Event())

    def test_compiler_context_keeps_symbol_and_note_instead_of_invocation(self):
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "DecodedSymbol")):
            log = p.compiler_diagnostic(LOG)
        for part in ("SmallVector", SYMBOL, "DecodedSymbol", "Swift version", "signal 6"):
            self.assertIn(part, log)
        self.assertNotIn("Program arguments", log)
        self.assertNotIn("confidential", log)
        self.assertLessEqual(len(log), 3400)
        with patch.object(subprocess, "run", side_effect=OSError("unavailable")):
            self.assertIn(SYMBOL, p.compiler_diagnostic(LOG))

    def test_test_then_release_crash_get_independent_repairs_and_stop(self):
        self.fail_verification("FAIL: Foo.swift:42: expected true", packaging=False)
        self.assertEqual(self.job["state"], "ready")
        self.assertEqual(self.job["fixStages"], ["testing"])
        self.board.update(self.job, "verify", "测试返修提交", sha="c"*40)
        self.fail_verification(p.compiler_diagnostic(LOG))
        self.assertEqual((self.job["state"], self.job["fixes"]), ("ready", 2))
        for text in ("584", "Release", "Swift", "SmallVector", SYMBOL):
            self.assertIn(text, self.job["diagnostic"])
        self.assertNotIn("FAIL:", self.job["diagnostic"])
        self.reload()
        with patch.object(self.board, "ask", return_value={"question":"", "summary":"修改回调"}) as ask, \
                patch.object(p, "record_changes", return_value=("d"*40, ["View.swift"], "")):
            self.board.code(self.job, threading.Event())
        self.assertIn(SYMBOL, ask.call_args.args[1]["diagnostic"])
        self.assertEqual(self.job["state"], "verify")
        self.fail_verification(CRASH)
        self.assertEqual(self.job["state"], "error")
        self.assertEqual(self.job["passed"], 584)
        self.assertEqual(self.board.view()["jobs"][0]["repairInfo"]["count"], 1)
        self.act("resume")
        self.assertEqual(self.job["state"], "verify")
        self.fail_verification(CRASH)
        self.assertEqual(self.job["state"], "error")
        self.assertEqual(self.board.view()["jobs"][0]["repairInfo"]["count"], 2)
        self.assertIsNone(self.board.select())

    def test_old_job_repair_preserves_work_and_uses_latest_error_without_replay(self):
        j = self.job
        thread = {"id": "old-thread"}
        for n in range(2):
            self.board.update(j, "testing", "正在测试")
            self.board.update(j, "packaging", "正在打包", passed=584)
            self.board.update(j, "error", "需要处理 · "+CRASH, error=CRASH, fixes=1,
                              diagnostic="FAIL: old test", resume="verify", conversation=thread)
            if not n:
                self.act("archive")
                self.act("restore")
                self.board.update(j, "verify", "已重新排队")
        self.reload()
        before = self.job["rev"]
        self.assertEqual(self.job["state"], "error")
        self.assertEqual(self.board.view()["jobs"][0]["repairInfo"]["count"], 2)
        self.assertEqual(self.job["rev"], before)
        self.act("repair")
        self.assertEqual(self.job["conversation"], thread)
        self.assertEqual((self.job["state"], self.job["sha"], self.job["generation"]), ("ready", "a"*40, 1))
        self.assertTrue(self.job["manualRepair"])
        self.assertNotIn("old test", self.job["diagnostic"])
        self.assertIn(CRASH, self.job["diagnostic"])
        self.assertFalse(self.job["artifact"] or self.job["accepted"] or self.job["passed"])
        self.assertEqual(self.board.select()[1], "coding")
        with self.assertRaises(p.Invalid):
            self.act("repair")
        self.act("feedback", text="补充说明")
        self.assertEqual(self.job["fixStages"], [])
        self.assertIsNone(self.job["buildFailure"])

    def test_environment_and_unrelated_states_stay_out_of_coding(self):
        for raw in ("Foo.swift:2: error: Permission denied", "operation not permitted\n"+CRASH,
                    "No space left on device\n"+CRASH, "compile command failed due to signal 9",
                    "签名校验失败", "artifact missing", "git 退出码 128", "error: failed to connect"):
            with self.subTest(raw=raw):
                self.fail_verification(raw)
                self.assertEqual(self.job["state"], "error")
                self.assertIsNone(self.board.view()["jobs"][0]["repairInfo"])
                with self.assertRaises(p.Invalid):
                    self.act("repair")
        for state, resume in (("accepted","verify"), ("error","ready"), ("error","staged"),
                              ("paused","verify"), ("cancelled","verify"), ("review","verify")):
            self.board.update(self.job, state, "其他阶段", error=CRASH, resume=resume)
            with self.assertRaises(p.Invalid):
                self.act("repair")

    def test_compile_and_paused_or_running_actions(self):
        self.fail_verification("Sources/A.swift:43:9: error: unknown value", packaging=False)
        self.assertEqual(self.job["state"], "ready")
        self.fail_verification("Sources/A.swift:43:9: error: unknown value", packaging=False)
        self.assertEqual(self.job["state"], "error")
        self.board.running[self.job["id"]] = threading.Event()
        with self.assertRaises(p.Invalid):
            self.act("repair")
        self.board.running.clear()
        self.board.change({"action":"settings", "pause":True})
        self.act("repair")
        self.assertIsNone(self.board.select())
        self.assertEqual(self.job["state"], "ready")

    def test_old_job_retest_repeats_same_crash_without_consuming_a_model_turn(self):
        self.board.update(self.job, "packaging", "开始打包", passed=584)
        self.board.update(self.job, "error", "需要处理 · "+CRASH, error=CRASH, resume="verify",
                          fixes=1, diagnostic="FAIL: earlier test")
        self.act("resume")
        self.fail_verification(CRASH)
        self.assertEqual(self.job["state"], "error")
        self.assertEqual(self.job["fixes"], 1)
        self.assertEqual(self.board.view()["jobs"][0]["repairInfo"]["count"], 2)
        self.act("feedback", text="保留原有布局")
        self.assertIn(CRASH, self.job["diagnostic"])
        self.assertNotIn("earlier test", self.job["diagnostic"])

    def test_passing_after_repair_requires_fresh_validation_before_review(self):
        self.fail_verification(CRASH)
        self.assertEqual(self.job["state"], "ready")
        self.assertFalse(self.job["passed"])
        with patch.object(self.board, "ask", return_value={"question":"", "summary":"调整回调"}), \
                patch.object(p, "record_changes", return_value=("c"*40, ["View.swift"], "")):
            self.board.code(self.job, threading.Event())
        self.assertEqual(self.board.select()[1], "testing")
        self.board.update(self.job, "testing", "复测")
        with patch.object(p, "test_build", return_value=585) as tests, \
                patch.object(p, "package", return_value=self.home/"candidate") as package, \
                patch.object(p, "publish", return_value=("verified.app", "checksum")) as publish:
            self.run_verification()
        for step in (tests, package, publish):
            step.assert_called_once()
        self.assertEqual((self.job["state"], self.job["passed"], self.job["sha"]), ("review", 585, "c"*40))
        self.assertFalse(self.job["accepted"] or self.job["error"] or self.job["diagnostic"])
        self.assertIsNone(self.board.view()["jobs"][0]["repairInfo"])
