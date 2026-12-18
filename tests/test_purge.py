"""Deletion exercises disposable databases, local Git refs, and external API doubles only."""
from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

import attachments
from board import Board
import codex_chat
from notion_sync import Notion, properties
import pipeline as p


def commit(path, branch):
    path.mkdir(parents=True)
    p.git(path, "init", "-q", "-b", branch)
    p.git(path, "-c", "user.name=Test", "-c", "user.email=test@localhost",
          "commit", "-q", "--allow-empty", "-m", "start")
    return p.head(path, "HEAD")


class Deletion(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "data"
        self.b = self.open()
        self.j = self.add("临时需求", attachments=[dict(name="note.txt", data="YWJj")])
        self.key = self.j["id"]
        self.act("cancel", confirm=self.key)
        self.file = attachments.path_for(self.home, self.j["attachments"][0])

    def open(self):
        with patch.object(Board, "refresh"):
            b = Board(self.home, self.root / "source")
        self.addCleanup(b.db.close)
        return b

    def add(self, text, **changes):
        return self.b.jobs[self.b.change(dict(action="add", text=text, **changes))["id"]]

    def act(self, action, **changes):
        return self.b.change(dict(dict(id=self.key, rev=self.j["rev"], action=action), **changes))

    def preview(self):
        self.plan = self.act("previewDelete")
        return self.plan

    def purge(self, **changes):
        return self.act("purge", **dict(dict(confirm=self.key, token=self.plan["token"]), **changes))

    def test_files_dirty_copies_install_and_retired_id(self):
        b, j = self.b, self.j
        j.update(generation=2)
        for n in (1, 2):
            version = dict(j, generation=n)
            work = b.work(version)
            commit(work, b.branch(version))
            (work/"未提交.txt").write_text("abc")
            (work/"暂存.txt").write_text("def")
            p.git(work, "add", "暂存.txt")
        (work/"copy.dmg").write_bytes(b"x"*8096)
        for folder in ("backups", "releases"):
            path = self.home / folder / self.key
            path.mkdir(parents=True)
            (path/"test.app").write_text("demo")
        backup = self.home / "backups" / self.key / "test.app"
        self.b.local = dict(job=self.key, backup=str(backup), hash="installed", sha="123")
        b.target = self.root / "installed.app"
        b.target.write_text("real")
        beta = self.home / "beta" / "Nexus-1.2.3-beta.1"
        beta.mkdir(parents=True)
        (beta/"manifest.json").write_text(json.dumps(dict(job=self.key, name=beta.name+".dmg")))
        plan = self.preview()
        self.assertEqual((plan["dirty"], plan["attachments"], plan["dmgs"]), (5,1,1))
        self.assertEqual(len(plan["branches"]), 2)
        self.assertGreater(plan["bytes"], 8000)
        self.assertTrue(self.file.exists() and backup.exists() and work.exists())
        self.purge()
        self.assertTrue(b.target.is_file() and beta.is_dir())
        self.assertEqual(list(beta.iterdir()), [])
        self.assertFalse(self.file.exists() or work.exists() or backup.exists() or path.exists())
        reopened = self.open()
        self.assertNotIn(self.key, reopened.jobs)
        self.assertEqual(reopened.local["hash"], "installed")
        self.assertFalse(reopened.local["job"] or reopened.local["backup"])
        self.assertEqual(reopened.change(dict(action="add", text="next"))["id"], "N-002")

    def test_only_cancelled_local_exact_confirmation(self):
        for state in ("published", "archived", "review", "paused", "coding", "shelved"):
            self.j["state"] = state
            with self.assertRaises(p.Invalid):
                self.preview()
        self.j["state"] = "cancelled"
        for guard in ({"origin":"notion"}, {"origin":"auto"}, {"remote":{"page":"x"}}):
            with self.assertRaises(p.Invalid):
                self.b.change(dict(action="previewDelete", id=self.key, rev=self.j["rev"]), **guard)
        self.b.running[self.key] = Mock()
        with self.assertRaises(p.Invalid):
            self.preview()
        self.b.running.clear()
        self.preview()
        for bad in ({"confirm":"N-000"}, {"token":"invalid"}, {"notion":"false"}, {"path":str(self.root)},
                    {"rev":0}, {"branch":"main"}, {"confirm":True}):
            with self.assertRaises(p.Invalid):
                self.purge(**bad)
        with patch("purge.time.monotonic", return_value=10**15), self.assertRaisesRegex(p.Invalid, "失效"):
            self.purge()
        self.assertIn(self.key, self.b.jobs)
        self.assertTrue(self.file.exists())

    def test_file_changed_after_preview_and_replay(self):
        work = self.b.work(self.j)
        work.mkdir(parents=True)
        old = work/"note"
        old.write_text("a")
        self.preview()
        old.write_text("modified")
        with self.assertRaisesRegex(p.Invalid, "变化"):
            self.purge()
        with self.assertRaisesRegex(p.Invalid, "失效"):
            self.purge()
        self.assertTrue(self.file.exists() and old.exists())

    def test_symlink_root_and_shared_resource_guards(self):
        root = self.home / "tasks"
        root.symlink_to(self.root)
        with self.assertRaises(p.Invalid):
            self.preview()
        root.unlink()
        other = self.add("other")
        other["attachments"] = self.j["attachments"]
        with self.assertRaises(p.Invalid):
            self.preview()
        other["attachments"] = []
        work = self.b.work(self.j)
        work.mkdir(parents=True)
        other["source"] = str(work)
        with self.assertRaises(p.Invalid):
            self.preview()
        other.pop("source")
        safe = self.root/"safe"
        safe.write_text("preserve")
        (work/"symlink").symlink_to(safe)
        self.preview()
        self.purge()
        self.assertEqual(safe.read_text(), "preserve")
        self.assertIn(other["id"], self.b.jobs)

    def test_orphaned_history_refs_delete_only_local_expected_refs(self):
        repo = self.b.repo
        sha = commit(repo, "main")
        self.j["generation"] = 2
        self.j["branch"] = self.b.branch(self.j)
        for branch in ("codex/nexus-n-001", "codex/nexus-n-001-r2", "codex/nexus-n-001-extra", "codex/nexus-n-002"):
            p.git(repo, "branch", branch)
        p.git(repo, "update-ref", "refs/remotes/origin/codex/nexus-n-001", sha)
        self.b.linked = True
        with patch("pathlib.Path.home", return_value=self.root):
            self.assertEqual(len(self.preview()["branches"]), 2)
            p.git(repo, "switch", "-q", "codex/nexus-n-001")
            with self.assertRaises(p.Invalid):
                self.purge()
            p.git(repo, "switch", "-q", "main")
            self.preview()
            self.purge()
        self.assertEqual(p.head(repo), sha)
        self.assertEqual(set(p.git(repo,"for-each-ref","--format=%(refname)").splitlines()), {
            "refs/heads/main", "refs/heads/codex/nexus-n-001-extra", "refs/heads/codex/nexus-n-002",
            "refs/remotes/origin/codex/nexus-n-001"})

    def test_manual_and_document_jobs_no_source_deleted(self):
        for kind in ("manual", "work", "dev"):
            proj = self.b.change(dict(action="project", kind=kind, name=kind))["id"]
            self.j = self.add("测试", project=proj)
            self.key = self.j["id"]
            if kind != "manual":
                work = self.b.work(self.j)
                commit(work, "codex/"+self.key.lower())
                (work/"draft.md").write_text("x")
            self.act("cancel", confirm=self.key)
            self.assertEqual(self.preview()["dirty"], int(kind != "manual"))
            self.purge()
            self.assertNotIn(self.key, self.b.jobs)
        self.assertTrue(self.file.exists())

    def test_partial_failure_keeps_record_and_allows_repreview(self):
        self.b.work(self.j).mkdir(parents=True)
        self.preview()
        with patch("purge.shutil.rmtree", side_effect=OSError("locked")), self.assertRaisesRegex(p.Invalid, "已保留"):
            self.purge()
        self.assertIn(self.key, self.open().jobs)
        self.preview()
        self.purge()
        self.assertFalse(self.open().jobs)

    def external(self):
        b = self.b
        b.linked = True
        self.j["kind"] = "work"  # No external project checkouts or app-server calls.
        self.j["id"] = self.key = "W-001"
        b.jobs[self.key] = b.jobs.pop("N-001")
        b.db.execute("DELETE FROM records WHERE id='N-001'")
        source, page = str(uuid.uuid4()), str(uuid.uuid4())
        b.projects["nexus"]["binding"] = dict(enabled=True, source=source)
        self.j["link"] = dict(page=page, source=source)
        self.j["conversation"] = dict(id=str(uuid.uuid4()))
        self.j["sessions"] = [dict(id=str(uuid.uuid4()))]
        self.j["priorConversations"] = [dict(id=str(uuid.uuid4()))]
        b.save(self.key, self.j)
        row = dict(id=page, parent=dict(data_source_id=source), properties=properties({"工作台编号":self.key}))
        b.notion = Notion(b, Mock(return_value=row))
        return row

    def test_integrations_default_off_and_page_protected_after_restart(self):
        row = self.external()
        with patch("codex_chat.delete_threads") as delete:
            self.assertEqual(self.preview()["chats"], 3)
            self.purge()
            delete.assert_not_called()
        self.b.notion.call.assert_not_called()
        b = self.open()
        n = Notion(b, Mock(return_value=row))
        from notion_sync import FIELDS
        row["properties"] = properties({k:False if typ=="checkbox" else "" for k,typ in FIELDS.items()})
        row["properties"].update(properties({"需求":"不要重新创建","操作":"派发"}))
        n.receive(self.b.projects["nexus"], row)
        self.assertFalse(b.jobs)

    def test_notion_only_explicit_matching_page_and_database(self):
        row = self.external()
        self.preview()
        call = self.b.notion.call
        call.return_value = dict(row, parent=dict(data_source_id=str(uuid.uuid4())))
        with self.assertRaises(p.Invalid):
            self.purge(notion=True)
        self.assertEqual(call.call_count, 1)
        self.assertTrue(self.file.exists())
        self.preview()
        call.side_effect = [row, dict(row, in_trash=True)]
        self.purge(notion=True)
        call.assert_called_with("pages/"+row["id"], "PATCH", {"in_trash":True})

    def test_chat_only_explicit_idle_owned_threads(self):
        self.external()
        ids = [self.j["conversation"]["id"], self.j["priorConversations"][0]["id"]]
        other = self.add("其他记录")
        other["conversation"] = self.j["sessions"][0]
        client = Mock()
        state = "active"
        def rpc(method, threadId, **params):
            if method == "thread/read":
                return {"thread": dict(id=threadId, status={"type":state}, turns=[],
                                       cwd=str(self.b.work(self.j)))}
            return {}
        client.call.side_effect = rpc
        with patch("codex_chat.session", return_value=nullcontext(client)):
            self.assertEqual(self.preview()["shared"], 1)
            with self.assertRaisesRegex(p.Invalid, "仍在执行"):
                self.purge(chats=True)
            self.assertTrue(self.file.exists())
            state = "idle"
            self.preview()
            self.purge(chats=True)
        self.assertEqual([c.kwargs["threadId"] for c in client.call.call_args_list if c.args[0]=="thread/delete"],
                         sorted(ids))
        self.b.notion.call.assert_not_called()

    def fork_client(self, parents, blocked=None):
        client = Mock()
        removed = []
        def rpc(method, threadId, **params):
            self.assertIn(threadId, parents)
            if method == "thread/read":
                self.assertFalse(removed)
                return {"thread": dict(id=threadId, forkedFromId=parents[threadId],
                                       cwd=str(self.b.work(self.j)), status={"type":"notLoaded"}, turns=[])}
            self.assertEqual(method, "thread/delete")
            self.assertNotIn(threadId, removed)
            if threadId == blocked or any(parent == threadId and k not in removed for k, parent in parents.items()):
                raise p.Invalid(f"thread/delete · cannot delete thread {threadId}: forked history still references it")
            removed.append(threadId)
            return {}
        client.call.side_effect = rpc
        return patch("codex_chat.session", return_value=nullcontext(client)), removed

    def test_multilevel_forks_precede_original_and_notion(self):
        row = self.external()
        root, tip, middle, sibling = sorted(str(uuid.uuid4()) for _ in range(4))
        self.j.update(conversation=dict(id=tip), priorConversations=[dict(id=root),dict(id=middle)],
                      sessions=[dict(id=sibling),dict(id=root)])
        parents = {root:str(uuid.uuid4()), tip:middle, middle:root, sibling:root}
        session, removed = self.fork_client(parents)
        def notion(path, method="GET", data=None):
            if method == "PATCH":
                self.assertEqual(removed[-1], root)
                return dict(row, in_trash=True)
            return row
        self.b.notion.call.side_effect = notion
        with session:
            self.assertEqual(self.preview()["chats"], 4)
            self.assertEqual(self.purge(chats=True, notion=True)["chats"], 4)
        self.assertCountEqual(removed, parents)
        self.assertLess(removed.index(tip), removed.index(middle))
        self.assertFalse(self.file.exists())

    def test_external_reference_preserves_files_and_notion_on_partial_failure(self):
        row = self.external()
        root, middle, tip = sorted(entry["id"] for entry in
                                   [self.j["conversation"], *self.j["sessions"], *self.j["priorConversations"]])
        session, removed = self.fork_client({root:None, middle:root, tip:middle}, blocked=root)
        with session:
            self.preview()
            with self.assertRaisesRegex(p.Invalid, "接续对话") as err:
                self.purge(chats=True, notion=True)
        self.assertIn("已删除 2/3 个对话", str(err.exception))
        self.assertNotIn("thread/delete", str(err.exception))
        self.assertEqual(removed, [tip, middle])
        self.assertTrue(self.file.exists())
        self.b.notion.call.assert_called_once_with("pages/"+row["id"])
        self.assertEqual(self.preview()["chats"], 1)
        self.b.notion.call.reset_mock()
        self.b.notion.call.return_value = dict(row, in_trash=True)
        self.purge(notion=True)
        self.b.notion.call.assert_called_once_with("pages/"+row["id"])

    def test_cycle_and_mismatched_notion_stop_before_first_delete(self):
        row = self.external()
        a, b, c = [self.j["conversation"]["id"], self.j["sessions"][0]["id"],
                   self.j["priorConversations"][0]["id"]]
        session, removed = self.fork_client({a:b, b:a, c:None})
        with session:
            self.preview()
            with self.assertRaisesRegex(p.Invalid, "接续关系"):
                self.purge(chats=True)
        self.assertFalse(removed)
        self.b.notion.call.return_value = dict(row, parent=dict(data_source_id=str(uuid.uuid4())))
        with patch("codex_chat.delete_threads") as delete:
            self.preview()
            with self.assertRaisesRegex(p.Invalid, "已移动"):
                self.purge(chats=True, notion=True)
            delete.assert_not_called()
        self.assertTrue(self.file.exists())

    def test_linked_tree_scope_lock_and_branch_change(self):
        repo = self.b.repo
        sha = commit(repo, "main")
        self.b.linked = True
        branch = self.j["branch"] = self.b.branch(self.j)
        p.git(repo, "branch", branch)
        ref = "refs/heads/" + branch
        original_git = p.git
        with patch("pathlib.Path.home", return_value=self.root):
            work = self.b.work(self.j)
            work.mkdir(parents=True)
            (work/"changed").write_text("keep until confirmation")
            trees = {work: {"branch":ref, "HEAD":sha, "locked":"protected"}}
            commands = []
            def run(cwd, *args, **opts):
                if args[:2] == ("worktree","remove"):
                    self.assertEqual(cwd, repo)
                    self.assertEqual(args[2:], ("--force",str(work)))
                    commands.append(args)
                    (work/"changed").unlink()
                    work.rmdir()
                    trees.pop(work)
                    return ""
                return original_git(cwd,*args,**opts)
            with patch("purge.registrations", return_value=trees), patch.object(p, "check_link"), \
                 patch("purge.status", return_value=(1, ["changed"])), patch.object(p,"git",side_effect=run):
                with self.assertRaisesRegex(p.Invalid, "锁定"):
                    self.preview()
                trees[work].pop("locked")
                self.assertEqual(self.preview()["dirty"], 1)
                trees[work]["branch"] = "refs/heads/main"
                with self.assertRaises(p.Invalid):
                    self.purge()
                self.assertTrue(work.exists())
                self.assertEqual(commands, [])
                trees[work]["branch"] = ref
                self.preview()
                self.purge()
                self.assertFalse(work.exists())
                self.assertEqual(len(commands), 1)
                self.assertEqual(p.head(repo), sha)
                self.assertFalse(p.git(repo,"branch","--list",branch))

    def test_legacy_root_thread_must_match_registered_title(self):
        tid = str(uuid.uuid4())
        client = Mock()
        thread = dict(id=tid, cwd=str(self.root), name="其他项目", status={"type":"idle"}, turns=[])
        client.call.return_value = {"thread":thread}
        legacy = {tid:(self.root,"N-001 · 拆解")}
        with self.assertRaisesRegex(p.Invalid, "不匹配"):
            codex_chat.check_deletion(client, [tid], set(), legacy)
        thread.update(name="N-001 · 拆解")
        codex_chat.check_deletion(client, [tid], set(), legacy)
        thread.update(turns=[{"status":"inProgress"}])
        with self.assertRaisesRegex(p.Invalid, "仍在执行"):
            codex_chat.check_deletion(client, [tid], set(), legacy)

    def test_external_partial_failure_skips_deleted_threads_on_retry(self):
        self.external()
        self.assertEqual(self.preview()["chats"], 3)
        def partial(home, ids, workdirs, deleted, legacy):
            deleted(ids[0])
            raise p.Invalid("busy")
        with patch.object(codex_chat, "delete_threads", side_effect=partial), self.assertRaises(p.Invalid):
            self.purge(chats=True)
        self.assertTrue(self.file.exists())
        self.assertEqual(self.preview()["chats"], 2)
        self.assertFalse(self.b.purging)

    def test_not_trusting_a_same_name_branch_for_unstarted_job(self):
        repo = self.b.repo
        commit(repo, "main")
        branch = self.b.branch(self.j)
        p.git(repo, "branch", branch)
        self.b.linked = True
        with patch("pathlib.Path.home", return_value=self.root), self.assertRaisesRegex(p.Invalid, "没有创建记录"):
            self.preview()
        self.assertTrue(p.git(repo,"branch","--list",branch))
