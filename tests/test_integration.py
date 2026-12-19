"""Real Git trees, disposable queue, no Codex process or publication."""
import plistlib
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from board import Board
import integration as merge
import pipeline as p


class Migration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root/"repo"
        self.repo.mkdir()
        p.git(self.repo, "init", "-q", "-b", "main")
        (self.repo/"Resources").mkdir()
        (self.repo/p.PLIST).write_bytes(plistlib.dumps(
            dict(CFBundleShortVersionString="1.0.0", CFBundleVersion="1")))
        (self.repo/"Sources").mkdir()
        self.file = "Sources/Notes.swift"
        (self.repo/self.file).write_text("page\ncommon\nname\n")
        (self.repo/"README.md").write_text("docs\n")
        self.old = self.commit(self.repo)
        self.b = Board(self.root/"data", self.repo)
        self.addCleanup(self.b.db.close)
        self.stop = threading.Event()

    def commit(self, path):
        p.git(path, "add", "-A")
        p.commit(path, "test")
        return p.head(path, "HEAD")

    def task(self, title, state="ready", **kw):
        key = self.b.change({"action":"add", "text":title})["id"]
        j = self.b.jobs[key]
        self.b.update(j, state, "任务", area="设置", dispatchPending=False, **kw)
        self.b.sync_requested = False
        return j

    def act(self, j, action, **kw):
        self.b.change(dict(id=j["id"],rev=j["rev"],action=action,**kw))

    def trees(self, other):
        j = self.task("调整间距", "review", base=self.old)
        src = self.b.work(j)
        p.snapshot(self.repo, src, self.old, "codex/test")
        (src/self.file).write_text("layout\ncommon\nname\n")
        (src/"README.md").write_text("feature docs\n")
        j["sha"] = self.commit(src)
        (self.repo/self.file).write_text(other)
        latest = self.commit(self.repo)
        self.b.refresh()
        self.act(j, "rebase")
        dst = self.b.work(j)
        p.snapshot(self.repo, dst, latest, "codex/next")
        return j, src, dst, latest

    def test_close_nonoverlapping_edits_use_real_three_way_merge(self):
        j, src, dst, latest = self.trees("page\ncommon\nnotes\n")
        # A context patch fails even though Git can reconcile these lines.
        delta = p.git(src, "diff", self.old, "HEAD")
        with self.assertRaises(p.Invalid):
            p.git(dst,"apply","--check","-",inp=delta+"\n")
        self.b.plan(j,self.stop)
        self.assertEqual(j["state"],"verify")
        self.assertEqual((dst/self.file).read_text(),"layout\ncommon\nnotes\n")
        self.assertEqual((src/self.file).read_text(),"layout\ncommon\nname\n")
        self.assertEqual(p.head(dst,"HEAD^"),latest)
        self.assertEqual(j["passed"],0)
        self.assertFalse(j["accepted"] or j["artifact"])

    def test_real_conflict_preserves_other_edits_and_resumes_after_product_question(self):
        j, src, dst, latest = self.trees("newpage\ncommon\nname\n")
        real = merge.transplant
        with patch.object(merge,"transplant",side_effect=lambda *args:real(*args[:-1], True)):
            self.b.plan(j,self.stop)
        self.assertEqual(j["state"],"ready")
        self.assertEqual(j["conflicts"],[self.file])
        self.assertIn("|||||||", (dst/self.file).read_text())
        self.assertEqual((dst/"README.md").read_text(),"feature docs\n")
        with self.assertRaisesRegex(p.Invalid,"合并标记"):
            self.b.save_candidate(j, {})
        with patch.object(self.b,"ask",return_value=dict(question="合并后的名称？")):
            self.b.code(j,self.stop)
        self.assertEqual(j["state"],"waiting")
        self.act(j,"feedback",text="保留新名称")
        self.assertEqual(j["state"],"ready")
        def resolve(j,data,stop):
            self.assertEqual(data["冲突文件"],[self.file])
            self.assertEqual(data["新基线"],latest)
            (dst/self.file).write_text("newpage layout\ncommon\nname\n")
            return dict(question="",summary="合并成功",notes=[])
        with patch.object(self.b,"ask",side_effect=resolve):
            self.b.code(j,self.stop)
        self.assertEqual(j["state"],"verify")
        self.assertFalse(j["conflicts"] or j["carry"])
        self.assertEqual(set(j["files"]), {"README.md",self.file})
        self.assertEqual(p.head(dst,"HEAD^"),latest)
        self.assertFalse(p.git(src,"status","--porcelain"))

    def test_old_migration_restores_only_its_own_recorded_revision(self):
        j = self.task("排版", "planning", base=self.old)
        self.b.update(j,"planning","准备独立需求分支 · "+self.old[:8])
        src = self.b.work(j)
        p.snapshot(self.repo,src,self.old,"codex/test")
        (src/self.file).write_text("layout\n")
        pin = self.commit(src)
        self.b.update(j,"verify","改动已提交到本地需求分支 · "+pin[:8],sha=pin)
        self.b.update(j,"staged","已签名")
        (self.repo/self.file).write_text("other\n")
        self.commit(self.repo)
        self.b.refresh()
        self.act(j,"rebase")
        self.b.plan(j,self.stop)
        self.b.update(j,"waiting","旧冲突",question=merge.LEGACY,carry=None)
        parent=self.task("合并入口")
        (src/self.file).write_text("uncommitted")
        with self.assertRaises(p.Invalid):
            self.act(j,"recoverMerge",after=parent["id"])
        (src/self.file).write_text("layout\n")
        with self.assertRaises(p.Invalid):
            self.act(j,"recoverMerge",after=j["id"])
        self.act(j,"recoverMerge",after=parent["id"])
        self.assertEqual(j["carry"]["sha"],pin)
        self.assertEqual(j["carry"]["base"],self.old)
        self.assertEqual(j["generation"],3)
        self.assertEqual(self.b.select(),(parent,"coding"))

    def test_overlap_predicts_dependency_across_areas_disjoint_files_allow_parallel(self):
        parent=self.task("速记", "coding", touches=[self.file])
        self.b.running[parent["id"]]=self.stop
        other=self.task("粘贴", touches=["Sources/Paste.swift"])
        self.assertEqual(self.b.select(),(other,"coding"))
        child=self.task("入口","planning")
        result=dict(title="整合入口",area="笔记",steps=["合并"],checks=["返回"],question="",touches=[self.file])
        with patch.object(self.b,"ask",return_value=result):
            self.b.plan(child,self.stop)
        self.assertEqual(child["dependsOn"],parent["id"])
        self.assertEqual(child["state"],"inbox")
        self.assertTrue(merge.cycle(parent["id"],child["id"],self.b.jobs))
        self.assertEqual(self.b.select(),(other,"coding"))
        self.b.update(parent,"paused","暂停")
        self.b.running.clear()
        self.act(child,"detachDependency",parent=parent["id"])
        self.assertFalse(child["dependsOn"])

    def test_child_uses_parent_candidate_and_migrates_only_its_delta_after_publication(self):
        b=self.b
        parent=self.task("统一入口","testing",base=self.old)
        prior=b.work(parent)
        p.snapshot(self.repo,prior,self.old,"codex/parent")
        (prior/self.file).write_text("unified\n")
        parent["sha"]=self.commit(prior)
        child=self.task("调整间距","inbox",dependsOn=parent["id"],plannedDependent=True)
        self.assertEqual(b.select(),(child,"planning"))
        b.plan(child,self.stop)
        self.assertEqual(child["base"],parent["sha"])
        self.assertEqual(b.select(),(child,"coding"))
        current=b.work(child)
        self.assertEqual((current/self.file).read_text(),"unified\n")
        (current/"Sources/Layout.swift").write_text("layout\n")
        b.save_candidate(child,{})
        self.assertEqual(child["files"],["Sources/Layout.swift"])
        b.update(child,"staged","等待",passed=12)
        b.target=self.root/"app"
        b.sync_remote=True
        with patch("release.sync_main",return_value=(self.repo,self.old)):
            b.refresh(fetch=True)
        self.assertEqual(child["state"],"staged")
        self.assertIsNone(b.select())
        with self.assertRaises(p.Invalid):
            self.act(child,"rebase")
        with self.assertRaises(p.Invalid):
            b.ship(child,self.stop)
        (self.repo/self.file).write_text("unified\n")
        (self.repo/"README.md").write_text("new main\n")
        published=self.commit(self.repo)
        b.update(parent,"published","完成",releaseSHA=published,releaseDir=str(self.repo))
        with patch("release.sync_main",return_value=(self.repo,published)):
            b.refresh(fetch=True)
        self.assertEqual(child["state"],"inbox")
        self.assertFalse(child["dependsOn"])
        b.plan(child,self.stop)
        self.assertEqual(child["state"],"verify")
        self.assertEqual(child["base"],published)
        self.assertEqual(child["files"],["Sources/Layout.swift"])
        self.assertFalse(child["passed"] or child["accepted"])
        self.assertEqual((b.work(child)/"README.md").read_text(),"new main\n")

    def test_unknown_local_changes_are_never_overwritten(self):
        j,src,dst,latest=self.trees("new\n")
        (dst/"README.md").write_text("local\n")
        with self.assertRaisesRegex(p.Invalid,"未覆盖"):
            merge.transplant(dst,latest,j["carry"],self.stop,True)
        self.assertEqual((dst/"README.md").read_text(),"local\n")

    def test_moved_main_between_development_and_build_migrates_before_testing(self):
        b=self.b
        b.sync_remote=True
        b.synced="confirmed"
        j=self.task("排版","verify",base="1"*40,sha="2"*40,autoRebases=2)
        b.running[j["id"]]=self.stop
        b.migrate_outdated()
        self.assertEqual(j["state"],"verify")
        b.running.clear()
        b.cfg["pause"]=True
        b.migrate_outdated()
        self.assertEqual(j["state"],"verify")
        b.cfg["pause"]=False
        b.warning="offline"
        b.migrate_outdated()
        self.assertEqual(j["state"],"verify")
        b.warning=""
        b.migrate_outdated()
        self.assertEqual(j["state"],"inbox")
        self.assertEqual(j["carry"]["sha"],"2"*40)
        self.assertEqual(j["autoRebases"],3)
        b.migrate_outdated()
        self.assertEqual(j["generation"],2)

    def test_missing_dependency_does_not_silently_start_or_publish(self):
        b=self.b
        j=self.task("排版","inbox",dependsOn="N-102")
        self.assertIsNone(b.select())
        self.act(j,"detachDependency",parent="N-102")
        self.assertEqual(b.select(), (j,"planning"))

    def test_main_advances_are_coalesced_until_next_installation(self):
        b = self.b
        b.target, b.sync_remote, b.synced = self.root/"local.app", True, "confirmed"
        first = self.task("日历","staged",base=self.old,sha="1"*40,passed=3)
        second = self.task("笔记","packready",base=self.old,sha="2"*40,passed=3,testedSHA="2"*40,reviewPin="2"*40)
        later = self.task("设置","staged",base=self.old,sha="3"*40,passed=3)
        b.main = "4"*40
        b.migrate_outdated()
        self.assertEqual([first["state"],second["state"],later["state"]], ["inbox","packready","staged"])
        for state in ("planning","verify","testing","packready","packaging","staged","installing","review","release","releasing"):
            b.update(first,state,"第一项",base=b.main,sha="5"*40,reviewPin="5"*40)
            b.migrate_outdated()
            self.assertEqual(b.main_waits()[second["id"]],first["id"],state)
            self.assertEqual(second["generation"],1)
            self.assertEqual(later["generation"],1)
        b.update(first,"published","已合入")
        b.main = "6"*40
        b.migrate_outdated()
        self.assertEqual((second["generation"],second["autoRebases"]),(2,1))
        self.assertEqual(second["carry"]["base"],self.old)
        self.assertEqual(second["carry"]["sha"],"2"*40)
        self.assertEqual(later["generation"],1)
        b.update(second,"waiting","需确认")
        b.migrate_outdated()
        self.assertEqual(later["state"],"inbox")
        self.assertEqual(later["generation"],2)

    def test_independent_testing_continues_while_review_and_dependency_block_packaging(self):
        b = self.b
        b.target, b.sync_remote, b.synced = self.root/"local.app", True, "confirmed"
        parent = self.task("前置", "review",base=b.main,sha="a"*40)
        child = self.task("关联", "packready",base=parent["sha"],sha="b"*40,passed=42,
                          testedSHA="b"*40,dependsOn=parent["id"])
        stale = self.task("旧包","staged",base="1"*40,sha="2"*40,passed=32)
        fresh = self.task("首轮","verify",base=b.main,sha="c"*40)
        b.migrate_outdated()
        self.assertEqual(b.select(),(fresh,"testing"))
        b.update(fresh,"packready","测试通过",passed=34,testedSHA=fresh["sha"])
        self.assertIsNone(b.select())
        offer=b.view()["reviewPrep"]
        self.assertIn(parent["id"],offer["hold"])
        self.assertEqual([[p["id"] for p in group] for group in offer["groups"]],[[fresh["id"]]])
        self.assertEqual(b.main_waits(),{child["id"]:parent["id"],stale["id"]:parent["id"]})
        b.update(parent,"paused","暂停")
        self.act(child,"detachDependency",parent=parent["id"])
        self.assertEqual(child["state"],"inbox")
        self.assertFalse(child["dependsOn"])

    def test_manual_priority_and_pause_release_the_recheck_turn(self):
        b = self.b
        b.sync_remote, b.synced = True, "confirmed"
        old = self.task("旧包","staged",base="1"*40,sha="a"*40,passed=32)
        urgent = self.task("紧急","packready",base="1"*40,sha="b"*40,passed=32,priority=True)
        b.migrate_outdated()
        self.assertEqual(b.main_waits()[old["id"]],urgent["id"])
        self.act(urgent,"pause")
        b.migrate_outdated()
        self.assertEqual(old["state"],"inbox")

    def test_explicit_nexus_prerequisite_across_modules_and_neutral_reference(self):
        parent=self.task("原需求","coding",touches=[self.file])
        child=self.task("基于 "+parent["id"]+" 增加一个新入口","planning",touches=["Sources/Other.swift"])
        self.assertEqual(merge.predecessor(child,self.b.jobs)[0],parent["id"])
        for hint in ("参考 ","不依赖 ","和 ","对比 "):
            job=dict(child,request=hint+parent["id"])
            self.assertEqual(merge.predecessor(job,self.b.jobs),("",[]))
