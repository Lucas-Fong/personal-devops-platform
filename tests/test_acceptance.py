"""Acceptance gates with isolated jobs, fake sources and no real deliveries."""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from board import Board
import pipeline as p


class Acceptance(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.b = Board(self.root/"data", self.root)
        self.addCleanup(self.b.db.close)
        self.j = self.add("企微 CalDAV 日历同步漏会")

    def add(self, text):
        return self.b.jobs[self.b.change(dict(action="add",text=text))["id"]]

    def act(self, j, action, **data):
        return self.b.change(dict(action=action,id=j["id"],rev=j["rev"],**data))

    def review(self, j, sha="candidate"):
        self.b.update(j,"review","installed",sha=sha,testedSHA=sha,checksum="abc",
                      passed=42,artifact=str(self.root),installedAt=time.time()-1)

    def test_count_cannot_mask_missing_regression(self):
        with patch.object(p,"sandbox",return_value="PASS: extra\nPASS: unrelated"):
            with self.assertRaisesRegex(p.Invalid,"N-018"):
                p.test_build(self.root,required={"N-018 周会"})
        with patch.object(p,"sandbox",return_value="PASS: N-018 周会\nPASS: other"):
            self.assertEqual(p.test_build(self.root,required={"N-018 周会"}),2)

    def test_no_evidence_no_accept_and_old_cards_unchanged(self):
        j = self.j
        self.review(j)
        with self.assertRaisesRegex(p.Invalid,"实测"):
            self.act(j,"accept")
        j.pop("reviewPolicy")
        self.act(j,"accept")
        self.assertEqual(j["state"],"accepted")

    def test_returns_only_on_real_review_and_isolated(self):
        j = self.j
        self.act(j,"feedback",text="先补充")
        self.review(j)
        self.act(j,"feedback",text="周会不见了")
        self.assertEqual(j["returnCount"],1)
        self.review(j,"r2")
        self.act(j,"feedback",text="换字体",supplement=True)
        self.assertEqual(j["returnCount"],1)
        self.review(j,"r3")
        self.act(j,"feedback",text="仍漏周会")
        self.assertEqual(j["returnCount"],2)
        self.assertTrue(j["needsDiagnosis"])
        self.assertFalse(self.add("无关需求").get("needsDiagnosis"))
        with patch.object(self.b,"ask",return_value={"question":"还需要可复现的时段"}) as ask:
            self.b.execute(j,"coding",threading.Event())
        self.assertTrue(ask.call_args.kwargs["read_only"])
        self.assertEqual(ask.call_count,1)
        self.assertEqual(j["state"],"waiting")
        self.assertTrue(j["needsDiagnosis"])

    def test_invalid_observation_never_enables_accept(self):
        j = self.j
        self.review(j)
        with self.assertRaises(p.Invalid):
            self.act(j,"runtimeCheck",sha=j["sha"],expected="9",observed="4")
        with self.assertRaises(p.Invalid):
            self.act(j,"accept")
        self.assertFalse(j.get("runtimeProof"))

    def test_confirmed_observation_rechecked_on_new_review(self):
        j=self.j
        self.review(j)
        payload=dict(sha=j["sha"],expected="9",observed="9",checked=True)
        with self.assertRaises(p.Invalid):
            self.act(j,"runtimeCheck",**dict(payload,sha="stale"))
        with self.assertRaises(p.Invalid):
            self.b.change(dict(action="runtimeCheck",rev=j["rev"],id=j["id"],**payload),origin="notion")
        self.act(j,"runtimeCheck",**payload)
        self.assertEqual(j["runtimeProof"]["mode"],"demo")
        self.b.update(j,"staged","reinstall")
        self.review(j)
        with self.assertRaisesRegex(p.Invalid,"实测"):
            self.act(j,"accept")
        self.act(j,"runtimeCheck",**payload)
        self.act(j,"accept")
        self.assertEqual(j["state"],"accepted")

    def test_calendar_snapshot_decline_sequence_and_staleness(self):
        import acceptance as a
        path=self.root/"agenda.json"
        stamp=time.time()
        def event(uid, status, seq=0):
            return dict(start=stamp-978307200+90,end=stamp-978307200+140,participationStatus=status,
                        calDAVOccurrence=dict(uid=uid,sequence=seq))
        path.write_text(json.dumps(dict(snapshots=dict(a=dict(fetchedAt=stamp-978307200,events=[
            event("a","DECLINED"),event("a","NEEDS-ACTION",2),event("b","DECLINED"),
            event("c",None),event("c",None)])))))
        path.chmod(0o600)
        self.assertEqual(a.calendar_count(path,stamp-10),2)
        with self.assertRaises(p.Invalid):
            a.calendar_count(path,stamp+2)
        path.chmod(0o644)
        with self.assertRaises(p.Invalid):
            a.calendar_count(path,stamp-10)
        (self.root/"link").symlink_to(path)
        with self.assertRaises(p.Invalid):
            a.calendar_count(self.root/"link",stamp-10)

    def test_automatic_calendar_check_not_a_checkbox(self):
        j=self.j
        self.review(j)
        self.b.local=dict(sha=j["sha"],hash="abc",job=j["id"])
        self.b.target=self.root/"Nexus.app"
        payload=dict(sha=j["sha"],expected="9",observed="9",checked=True)
        with patch("installer.lifecycle",return_value="88") as check,patch.object(p,"verify",return_value="abc"), \
                patch("acceptance.calendar_count",return_value=4) as count:
            with self.assertRaisesRegex(p.Invalid,"快照"):
                self.act(j,"runtimeCheck",**payload)
            check.assert_called_once_with("check",self.b.target)
            count.return_value=9
            self.act(j,"runtimeCheck",**payload)
            self.assertEqual(j["runtimeProof"]["count"],9)
        self.assertNotIn("expected",j["runtimeProof"])
        self.assertNotIn("observed",j["runtimeProof"])
        j["checksum"]="other"
        with self.assertRaisesRegex(p.Invalid,"实测"):
            self.act(j,"accept")

    def test_escalation_precedes_edit_and_continues_when_supported(self):
        j=self.j
        self.review(j)
        self.act(j,"feedback",text="第一轮漏列")
        self.review(j,"r2")
        self.act(j,"feedback",text="第二轮漏列")
        work=self.b.work(j)
        work.mkdir(parents=True,exist_ok=True)
        (work/"Calendar.swift").write_text("let start = 5")
        info=dict(file="Calendar.swift",cause="变更窗口过短",evidence="第 1 行向前只查五天",
                  priorGap="只处理了状态",regression="复现较早变更的周会",question="")
        with patch.object(self.b,"ask",return_value=info) as ask,patch.object(self.b,"code") as write:
            self.b.execute(j,"coding",threading.Event())
        self.assertTrue(ask.call_args.kwargs["read_only"])
        write.assert_called_once()
        self.assertEqual(j["diagnosis"]["cause"],info["cause"])
        self.assertFalse(j["needsDiagnosis"])

    def test_rejection_evidence_cannot_be_a_placeholder(self):
        j=self.j
        j.update(returnCount=2,needsDiagnosis=True)
        info=dict(file="../missing",cause="未知",evidence="",priorGap="",regression="",question="")
        with patch.object(self.b,"ask",return_value=info),patch.object(self.b,"code") as write:
            self.b.execute(j,"coding",threading.Event())
        write.assert_not_called()
        self.assertTrue(j["needsDiagnosis"])
        self.assertEqual(j["state"],"error")

    def test_protect_case_removed_from_candidate(self):
        import acceptance as a
        repo=self.root/"history"
        repo.mkdir()
        p.git(repo,"init","-q","-b","main")
        (repo/"Tests").mkdir()
        case=repo/"Tests/cases.swift"
        case.write_text('TestCase.run("N-023 original") {}')
        p.git(repo,"add","Tests")
        p.commit(repo,"initial")
        case.write_text('TestCase.run("N-025 replacement") {}')
        p.git(repo,"add","Tests")
        p.commit(repo,"replacement")
        cases=a.regressions(repo,"HEAD^","HEAD")
        self.assertIn("N-023 original",cases)
        self.assertIn("N-025 replacement",cases)

    def test_generic_area_is_not_an_external_source(self):
        import acceptance as a
        row=dict(self.j, title="更改本地列表",request="更改本地列表",kind="dev",area="api",files=["api.txt"])
        self.assertEqual(a.runtime_kind(row),"")
        self.assertEqual(a.runtime_kind(dict(row,request="接入外部数据 API")),"external")
        self.assertEqual(a.runtime_kind(dict(row,checks=["【实测】核对服务端和程序结果"])),"external")
        self.assertEqual(a.runtime_kind(dict(self.j,title="企微日历 CLI",request="通过企微日历 CLI 读取")),"external")

    def test_repeated_swift_repair_needs_its_own_case(self):
        j=self.j
        self.b.linked=True
        j.update(files=["Sources/Calendar.swift"],returnCount=2,base="base")
        with patch("acceptance.regressions",return_value=["N-018 unrelated"]) as cases:
            with self.assertRaisesRegex(p.Invalid,j["id"]):
                self.b.regression_cases(j,self.root,"new")
            cases.return_value=[j["id"]+" 周会"]
            self.assertEqual(self.b.regression_cases(j,self.root,"new"),cases.return_value)
            cases.return_value=["N-018 unrelated"]
            self.assertEqual(self.b.regression_cases(dict(j,files=["README.md"]),self.root,"new"),cases.return_value)
            j.pop("reviewPolicy")
            self.assertEqual(self.b.regression_cases(j,self.root,"new"),[])

    def test_calendar_deduplicates_before_time_filter(self):
        import acceptance as a
        path=self.root/"agenda.json"
        stamp=time.time()
        now=stamp-978307200
        def event(uid, seq, offset):
            return dict(start=now+offset,end=now+offset+30,
                        calDAVOccurrence=dict(uid=uid,sequence=seq,originalStart=now+60))
        path.write_text(json.dumps(dict(snapshots=dict(a=dict(fetchedAt=now,events=[
            event("meeting",0,60),event("meeting",1,-120),event("later",0,8*86400),event("ok",1,300)])))))
        path.chmod(0o600)
        self.assertEqual(a.calendar_count(path,stamp-10),1)

    def test_real_readonly_run_uses_the_same_provider_without_a_writer_thread(self):
        import providers
        j=self.j
        j.update(needsDiagnosis=True,conversation={"id":"old"})
        work=self.b.work(j)
        work.mkdir(parents=True,exist_ok=True)
        (work/"calendar.swift").write_text("func test() {}")
        info=dict(file="calendar.swift",cause="规则错误",evidence="查询只覆盖五天",
                  priorGap="只改了排序",regression="补周会",question="")
        with patch.object(providers.for_job(j),"run",return_value=info) as run,patch.object(self.b,"code") as code:
            self.b.execute(j,"coding",threading.Event())
        self.assertTrue(run.call_args.kwargs["readonly"])
        self.assertIsNone(run.call_args.kwargs["thread_id"])
        self.assertEqual(run.call_args.kwargs["phase"],"根因复查")
        self.assertEqual(j["conversation"],{"id":"old"})
        code.assert_called_once()
