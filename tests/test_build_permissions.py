import plistlib
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from board import Board
import beta_dmg
from notion_sync import Notion
import pipeline as p


class BuildPermissions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root/"repo"
        self.repo.mkdir()
        p.git(self.repo, "init", "-q", "-b", "main")
        (self.repo/"Resources").mkdir()
        self.original = dict(CFBundleIdentifier="com.lucasfong.codex-notch", CFBundleExecutable="NotchUsage",
                             CFBundleVersion="19", CFBundleShortVersionString="1.13.1",
                             CFBundleName="Nexus", CFBundleDisplayName="Nexus")
        (self.repo/p.PLIST).write_bytes(plistlib.dumps(self.original))
        p.git(self.repo, "add", ".")
        p.commit(self.repo, "base")
        self.base = p.head(self.repo)
        self.b = Board(self.root/"board", self.repo)
        self.addCleanup(self.b.db.close)
        self.j = self.b.jobs[self.b.change(dict(action="add", text="更新本地版"))["id"]]
        self.b.update(self.j, "coding", "开始", base=self.base)
        self.w = self.b.work(self.j)
        p.snapshot(self.repo, self.w, self.base, "codex/local")

    def act(self, action, origin="local", **kw):
        return self.b.change(dict(id=self.j["id"], rev=self.j["rev"], action=action, **kw), origin=origin)

    def write(self, name, content):
        f = self.w/name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(content if isinstance(content, bytes) else content.encode())

    def draft(self):
        self.write("Scripts/build-app.sh", "echo hi\n")
        self.write("Package.swift", "// hello\n")
        with patch.object(self.b, "ask", return_value=dict(question="", summary="更新构建方式", notes=[])):
            self.b.code(self.j, threading.Event())
        self.assertEqual(self.j["state"], "waiting")
        self.assertIsNone(self.b.select())
        self.assertEqual(self.j["buildReview"]["files"], ["Package.swift", "Scripts/build-app.sh"])
        self.assertEqual(p.head(self.w, "HEAD"), self.base)
        return self.j["buildReview"]["key"]

    def test_local_review_is_persistent_and_does_not_grant_release(self):
        key = self.draft()
        self.assertIn("+echo hi", self.j["buildReview"]["preview"])
        self.assertNotIn("echo hi", str(Notion.progress(self.j)))
        for origin, token in (("notion", key), ("auto", key), ("local", "other")):
            with self.assertRaises(p.Invalid):
                self.act("approveBuild", origin=origin, key=token)
        restored = Board(self.b.home, self.repo)
        self.addCleanup(restored.db.close)
        self.b, self.j = restored, restored.jobs[self.j["id"]]
        with patch.object(self.b, "ask", side_effect=AssertionError):
            self.act("approveBuild", key=key)
        self.assertEqual(self.b.select()[1], "testing")
        self.assertEqual(self.j["buildGrant"], key)
        self.assertEqual(self.j["events"][-1]["origin"], "local")
        self.assertFalse(self.j["accepted"] or self.j["releaseSHA"] or self.j["buildReview"])
        self.assertEqual(p.build_scope(self.w, self.base, self.j["sha"])[2], key)
        with self.assertRaises(p.Invalid):
            self.act("release", text="1.13.2")
        self.write("Sources/Edit.swift", "// unrelated change\n")
        self.b.save_candidate(self.j, {})
        self.assertEqual(self.j["state"], "verify")

    def test_new_diff_invalidates_approval_even_after_restart_or_chat_reply(self):
        key = self.draft()
        self.write("Scripts/build-app.sh", "echo changed\n")
        self.act("approveBuild", key=key)
        self.assertEqual(self.j["state"], "waiting")
        self.assertNotEqual(self.j["buildReview"]["key"], key)
        self.assertEqual(p.head(self.w, "HEAD"), self.base)
        self.act("feedback", text="同意", origin="notion")
        self.assertFalse(self.j.get("buildGrant") or self.j.get("buildReview"))
        self.b.save_candidate(self.j, {})
        self.assertEqual(self.j["state"], "waiting")

    def test_resources_local_name_and_channel_isolation(self):
        local = dict(CFBundleName="Nexus（本地开发版）", CFBundleDisplayName="Nexus（本地开发版）", NexusEdition="local")
        self.write(p.LOCAL_PLIST, plistlib.dumps(local))
        self.write("Resources/AppIcon.icns", b"icns\0")
        self.write("docs/distribution/beta.plist", plistlib.dumps(beta_dmg.IDENTITY))
        self.write("Sources/NotchUsageCore/NexusEdition.swift", "// editions")
        self.b.save_candidate(self.j, {})
        self.assertEqual(self.j["state"], "verify")
        for beta in [True, False]:
            dest = self.root/str(beta)
            p.export_tree(self.w, dest, self.j["sha"])
            if beta:
                info = beta_dmg.prepare(dest, ("1.13.1", "19"), "1")
                self.assertEqual(info["CFBundleName"], "Nexus（内测版）")
            else:
                p.local_settings(dest)
                self.assertEqual(plistlib.loads((dest/p.PLIST).read_bytes()), {**self.original, **local})
        self.assertEqual(plistlib.loads((self.w/p.PLIST).read_bytes()), self.original)
        self.write(p.LOCAL_PLIST, plistlib.dumps(dict(local, CFBundleVersion="99")))
        with self.assertRaises(p.Invalid):
            p.local_settings(self.w)

    def test_protected_identity_and_permissions(self):
        for k in ("CFBundleVersion", "CFBundleIdentifier", "CFBundleShortVersionString", "CFBundleExecutable"):
            self.write(p.PLIST, plistlib.dumps(dict(self.original, **{k:"changed"})))
            with self.assertRaisesRegex(p.Invalid, "流水线管理"):
                self.b.save_candidate(self.j, {})
        self.write(p.PLIST, plistlib.dumps(dict(self.original, NSUsage="新说明")))
        self.b.save_candidate(self.j, {})
        self.assertEqual(self.j["buildReview"]["files"], [p.PLIST])
        self.write("Resources/PicGoCoreWorker.cjs", "run()\n")
        self.b.save_candidate(self.j, {})
        self.assertIn("Resources/PicGoCoreWorker.cjs", self.j["buildReview"]["files"])

    def test_retry_policy_keeps_history_and_previous_work(self):
        self.b.update(self.j, "waiting", "旧权限", question="需要打包配置权限", conversation={"id":"old"})
        (self.repo/"README.md").write_text("new")
        p.git(self.repo, "add", ".")
        p.commit(self.repo, "new")
        self.b.refresh()
        self.act("retryPolicy")
        self.assertEqual(self.j["state"], "inbox")
        self.assertEqual(self.j["generation"], 2)
        self.assertTrue(self.w.is_dir())
        self.assertEqual(self.j["priorConversations"], [{"id":"old"}])
        self.assertIsNone(self.j["conversation"])
        self.assertFalse(self.j.get("buildGrant"))
