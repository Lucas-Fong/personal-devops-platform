"""Historical code lookup stays read-only and isolated per project."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.parse
import urllib.request

from board import Board
import history
import pipeline as p
from server import Handler, ThreadingHTTPServer


class History(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root/"repo"
        self.repo.mkdir()
        p.git(self.repo, "init", "-q", "-b", "main")
        (self.repo/"src").mkdir()
        (self.repo/"src/app.py").write_text("version = 1\n")
        p.git(self.repo, "add", ".")
        p.commit(self.repo, "base")
        self.base = p.head(self.repo,"HEAD")

        p.git(self.repo, "checkout", "-q", "-b", "fix/timeout")
        (self.repo/"src/app.py").write_text("version = 2\n# timeout fix\n")
        p.git(self.repo, "add", ".")
        p.commit(self.repo, "fix timeout on old branch")
        self.fix = p.head(self.repo,"HEAD")

        p.git(self.repo, "checkout", "-q", "main")
        p.git(self.repo, "checkout", "-q", "-b", "feature/content")
        (self.repo/"src/feature.py").write_text("magic_old_fix = True\n")
        p.git(self.repo, "add", ".")
        p.commit(self.repo, "调整逻辑")
        self.content = p.head(self.repo,"HEAD")

        p.git(self.repo, "checkout", "-q", "main")
        (self.repo/"README.md").write_text("main moves on\n")
        (self.repo/"image.bin").write_bytes(b"\x00\x01binary")
        (self.repo/".env").write_text("SECRET=value\n")
        p.git(self.repo, "add", ".")
        p.commit(self.repo, "main moves on")
        self.main = p.head(self.repo,"HEAD")

        self.board = Board(self.root/"board", self.repo)
        self.addCleanup(self.board.db.close)
        self.project = self.board.change(dict(action="project", name="测试软件", kind="dev",
                                              repo=str(self.repo), background="", config=""))["id"]

    def add_job(self, text, **changes):
        ident = self.board.change(dict(action="add", project=self.project, text=text))["id"]
        job = self.board.jobs[ident]
        if changes:
            self.board.update(job, "review", "已记录", **changes)
        return job

    def test_git_history_includes_branch_commits_and_project_isolation(self):
        result = self.board.history_search(self.project, query="timeout")
        found = next(c for c in result["commits"] if c["sha"] == self.fix)
        self.assertIn("fix/timeout", [ref["name"] for ref in found["refs"]])
        self.assertIn("src/app.py", found["files"])
        self.assertEqual(result["project"]["repo"], str(self.repo))

        by_ref = self.board.history_search(self.project, ref="fix/timeout")
        self.assertIn(self.fix, [c["sha"] for c in by_ref["commits"]])
        self.assertNotIn(self.main, [c["sha"] for c in by_ref["commits"]])
        self.assertIn("fix/timeout", [ref["name"] for c in by_ref["commits"]
                                      if c["sha"] == self.fix for ref in c["refs"]])
        by_path = self.board.history_search(self.project, path="src/app.py")
        self.assertTrue(any(c["sha"] == self.fix for c in by_path["commits"]))
        by_sha = self.board.history_search(self.project, query=self.fix[:8])
        self.assertTrue(any(c["sha"] == self.fix for c in by_sha["commits"]))
        by_content = self.board.history_search(self.project, query="magic_old_fix")
        self.assertIn(self.content, [c["sha"] for c in by_content["commits"]])
        self.assertIn("feature/content", [ref["name"] for c in by_content["commits"]
                                          if c["sha"] == self.content for ref in c["refs"]])

        job = self.add_job("修复 timeout 问题", base=self.base, sha=self.fix,
                           branch="fix/timeout", files=["src/app.py"])
        task_result = self.board.history_search(self.project, query=job["id"])
        task = next(t for t in task_result["tasks"] if t["id"] == job["id"])
        self.assertTrue(task["available"])
        self.assertEqual(task["source"], "project")
        self.assertTrue(any(c["sha"] == self.fix and c.get("task", {}).get("id") == job["id"]
                            for c in task_result["commits"]))

        other_repo = self.root/"other"
        other_repo.mkdir()
        p.git(other_repo, "init", "-q", "-b", "main")
        (other_repo/"README.md").write_text("other\n")
        p.git(other_repo, "add", ".")
        p.commit(other_repo, "other project")
        other = self.board.change(dict(action="project", name="另一个项目", kind="dev",
                                       repo=str(other_repo), background="", config=""))["id"]
        isolated = self.board.history_search(other, query="timeout")
        self.assertFalse(any(c["sha"] == self.fix for c in isolated["commits"]))
        self.assertFalse(any(t["id"] == job["id"] for t in isolated["tasks"]))

    def test_file_view_compare_and_safe_errors(self):
        old = self.board.history_file(self.project, "project", self.base, "src/app.py")
        new = self.board.history_file(self.project, "project", self.fix, "src/app.py")
        self.assertIn("version = 1", old["content"])
        self.assertIn("timeout fix", new["content"])

        diff = self.board.history_compare(self.project, "project", self.base,
                                          "project", self.fix, "src/app.py")
        self.assertFalse(diff["identical"])
        self.assertIn("-version = 1", diff["diff"])
        self.assertIn("+version = 2", diff["diff"])
        self.assertGreaterEqual(diff["added"], 1)
        self.assertEqual(diff["path"], "src/app.py")

        same = self.board.history_compare(self.project, "project", self.base,
                                          "project", self.base, "src/app.py")
        self.assertTrue(same["identical"])
        self.assertEqual(same["diff"], "")

        binary = self.board.history_file(self.project, "project", self.main, "image.bin")
        self.assertTrue(binary["binary"])
        self.assertEqual(binary["content"], "")
        binary_diff = self.board.history_compare(self.project, "project", self.base,
                                                 "project", self.main, "image.bin")
        self.assertTrue(binary_diff["binary"])
        self.assertIn("二进制", binary_diff["message"])

        missing = self.board.history_file(self.project, "project", self.fix, "README.md")
        self.assertFalse(missing["exists"])
        with self.assertRaises(p.Invalid):
            self.board.history_compare(self.project, "project", self.base,
                                       "project", self.fix, "README.md")
        for call in (
            lambda: self.board.history_search(self.project, path="../secret"),
            lambda: self.board.history_search(self.project, ref="-bad"),
            lambda: self.board.history_search(self.project, ref="bad..ref"),
            lambda: self.board.history_file(self.project, "project", "--help", "src/app.py"),
            lambda: self.board.history_file(self.project, "project", self.fix, ".env"),
            lambda: self.board.history_file(self.project, "project", self.fix, "/etc/passwd"),
            lambda: self.board.history_file(self.project, "project", self.fix, "src"),
            lambda: self.board.history_compare(self.project, "project", self.base,
                                               "project", self.fix, ".env"),
        ):
            with self.assertRaises(p.Invalid):
                call()

    def test_task_worktree_history_and_unavailable_records(self):
        job = self.add_job("独立任务修复")
        work = self.board.work(job)
        p.snapshot(self.repo, work, self.base, "codex/" + job["id"].lower())
        (work/"src/app.py").write_text("version = 3\n# task fix\n")
        sha, files, _ = p.record_changes(work, self.base, self.base, "task fix", generic=True)
        self.board.update(job, "review", "改动已提交", base=self.base, sha=sha,
                          branch="codex/" + job["id"].lower(), files=files)
        result = self.board.history_search(self.project, query=job["id"])
        task = next(t for t in result["tasks"] if t["id"] == job["id"])
        self.assertTrue(task["available"])
        self.assertEqual(task["source"], "task:" + job["id"])
        view = self.board.history_file(self.project, task["source"], task["sha"], "src/app.py")
        self.assertIn("task fix", view["content"])
        diff = self.board.history_compare(self.project, "project", self.base,
                                          task["source"], task["sha"], "src/app.py")
        self.assertIn("+version = 3", diff["diff"])

        legacy = self.add_job("旧记录已清理", base=self.base, sha="f" * 40,
                              branch="codex/old", files=["src/app.py"])
        old = self.board.history_search(self.project, query=legacy["id"])
        row = next(t for t in old["tasks"] if t["id"] == legacy["id"])
        self.assertFalse(row["available"])
        self.assertIn("清理", row["note"])
        with self.assertRaises(p.Invalid):
            self.board.history_file(self.project, "task:" + legacy["id"], legacy["sha"], "src/app.py")
        with self.assertRaises(p.Invalid):
            self.board.history_file(self.project, "task:" + job["id"], legacy["sha"], "src/app.py")

    def test_ai_context_is_injected_without_modifying_repository(self):
        job = self.add_job("修复 timeout 问题", base=self.base, sha=self.fix,
                           branch="fix/timeout", files=["src/app.py"])
        refs_before = p.git(self.repo, "for-each-ref", "--format=%(refname) %(objectname)")
        status_before = p.git(self.repo, "status", "--porcelain")
        head_before = p.head(self.repo,"HEAD")

        self.board.history_search(self.project, query="timeout")
        self.board.history_file(self.project, "project", self.fix, "src/app.py")
        self.board.history_compare(self.project, "project", self.base,
                                   "project", self.fix, "src/app.py")
        context = history.ai_context(self.board, self.project, job)
        self.assertIn("匹配", context)
        match = next(item for item in context["匹配"] if item["提交"].startswith(self.fix[:8]))
        self.assertIn("fix/timeout", match["分支"])
        self.assertIn("timeout fix", match["差异"])

        with patch.object(p, "ask", return_value={"title": "标题", "area": "其他",
                                                  "steps": ["步骤"], "checks": ["验收"], "question": ""}) as ask:
            self.board.ask(job, {"需求": job["request"]}, threading.Event(), plan=True)
        sent = ask.call_args.args[1]
        self.assertIn("历史代码参考", sent)
        self.assertIn("匹配", sent["历史代码参考"])

        self.assertEqual(p.git(self.repo, "for-each-ref", "--format=%(refname) %(objectname)"), refs_before)
        self.assertEqual(p.git(self.repo, "status", "--porcelain"), status_before)
        self.assertEqual(p.head(self.repo,"HEAD"), head_before)

    def test_read_only_http_endpoints(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.host = "127.0.0.1:" + str(server.server_port)
        server.board = self.board
        server.secret = "test"
        server.demo = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = "http://" + server.host

        def get(path, token="board"):
            headers = {"X-Nexus": token} if token else {}
            return urllib.request.urlopen(urllib.request.Request(url + path, headers=headers), timeout=5)

        params = urllib.parse.urlencode({"project": self.project, "q": "timeout"})
        with get("/api/history/search?" + params) as response:
            data = json.load(response)
        self.assertTrue(any(c["sha"] == self.fix for c in data["commits"]))

        params = urllib.parse.urlencode({"project": self.project, "source": "project",
                                         "sha": self.fix, "path": "src/app.py"})
        with get("/api/history/file?" + params) as response:
            self.assertIn("timeout fix", json.load(response)["content"])

        params = urllib.parse.urlencode({"project": self.project, "fromSource": "project",
                                         "from": self.base, "toSource": "project",
                                         "to": self.fix, "path": "src/app.py"})
        with get("/api/history/compare?" + params) as response:
            self.assertIn("+version = 2", json.load(response)["diff"])

        with self.assertRaises(urllib.error.HTTPError) as error:
            get("/api/history/search?" + params, token="")
        self.assertEqual(error.exception.code, 403)
        error.exception.close()

        bad = urllib.parse.urlencode({"project": self.project, "source": "project",
                                      "sha": self.fix, "path": "../secret"})
        with self.assertRaises(urllib.error.HTTPError) as error:
            get("/api/history/file?" + bad)
        self.assertEqual(error.exception.code, 400)
        error.exception.close()


if __name__ == "__main__":
    unittest.main()
