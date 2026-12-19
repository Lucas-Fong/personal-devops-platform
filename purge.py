"""Local, two-step removal of a cancelled job. All paths and refs are server-derived."""
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import stat
import tempfile
import time
import uuid

import attachments
import codex_chat
import pipeline as p


def check(ok, reason):
    if not ok:
        raise p.Invalid(reason)


def thread_ids(job):
    entries = [job.get("conversation"), *job.get("priorConversations", []), *job.get("sessions", [])]
    return sorted({x["id"] for x in entries if x and x.get("provider","codex")=="codex"})


def validate_path(root, path):
    # Reject even a symlink to another directory inside the same data root.
    check(path != root and not root.is_symlink() and path.is_relative_to(root)
          and path.resolve() == root.resolve() / path.relative_to(root)
          and not path.is_symlink(), "目录含链接或超出需求范围，已停止清理")


def status(work):
    # p.run normally returns only the tail of its log. Count all entries, including untracked files.
    with tempfile.TemporaryFile() as output:
        p.git(work, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all", dest=output)
        output.seek(0)
        names = [item[3:].decode(errors="replace") for item in output.read().split(b"\0") if item]
    return len(names), names[:30]


def registrations(repo):
    result = {}
    for entry in p.git(repo, "worktree", "list", "--porcelain", "-z").split("\0\0"):
        if not entry:
            continue
        props = dict(field.partition(" ")[::2] for field in entry.split("\0") if field)
        result[Path(props["worktree"]).resolve()] = props
    return result


def linked_ref(repo, path, branch, trees):
    ref = "refs/heads/" + branch
    owner = trees.get(path.resolve())
    check(not any(k != path.resolve() and v.get("branch") == ref for k, v in trees.items()),
          "需求分支正在其他目录使用，已停止清理")
    if owner:
        check(owner.get("branch") == ref and "locked" not in owner and "prunable" not in owner,
              "需求工作树已锁定、移动或更换分支")
        p.check_link(repo, path, branch)
    else:
        check(not path.exists(), "目录未登记为此需求的 Git 工作树，已停止清理")
    rows = p.git(repo, "for-each-ref", "--format=%(refname) %(objectname) %(symref)", ref).splitlines()
    if not rows:
        check(not owner, "找不到工作树对应的需求分支")
        return ""
    parts = rows[0].split()
    check(len(rows) == 1 and len(parts) == 2 and parts[0] == ref and re.fullmatch("[a-f0-9]{40}", parts[1])
          and (not owner or owner["HEAD"] == parts[1]), "无法确认本地需求分支")
    return parts[1]


class Plan:
    def __init__(self, board, job):
        self.board = board
        self.job = job
        self.digest = hashlib.sha256()
        self.inodes = set()
        self.targets = []
        self.refs = []
        self.cwds = set()
        self.items = []
        self.size = self.dirty = self.dmgs = 0
        key = job["id"]
        prefix = {"nexus":"N", "dev":"D", "work":"W", "manual":"T"}[job["kind"]]
        check(re.fullmatch(prefix + r"-[0-9]{3,}", key) and type(job["generation"]) is int
              and 0 < job["generation"] <= 10000, "需求编号或代次无效")
        self.others = [other for other in board.jobs.values() if other["id"] != key]
        self.protected = [board.repo, board.source, *[Path(x["repo"]) for x in board.projects.values() if x["repo"]]]
        for other in self.others:
            for name in ("artifact", "lastBackup", "releaseDir", "source"):
                if other.get(name):
                    self.protected.append(Path(other[name]))
            if other.get("carry"):
                self.protected.append(Path(other["carry"]["work"]))
        if board.target:
            self.protected.append(board.target)
        self.protected = [x.resolve() for x in self.protected]
        self.repos()
        for folder, title in (("tasks","独立工作目录"), ("releases","本地构建产物"),
                              ("beta","测试安装包"), ("backups","安装备份")):
            self.include(board.home, board.home / folder / key, title)
        self.manifests()
        self.files = []
        for meta in job.get("attachments", []):
            path = attachments.path_for(board.home, meta)
            check(not any(a["id"] == meta["id"] for j in self.others for a in j.get("attachments", [])),
                  "附件也被其他需求使用，已停止清理")
            if self.include(board.home, path, "附件 · " + meta["name"], file=True):
                attachments.read(board.home, meta)
                self.files.append(meta["name"])
        self.file_signature = self.digest.hexdigest()
        self.options()

    def scan(self, path):
        st = path.lstat()
        self.digest.update(repr((str(path), st.st_dev, st.st_ino, st.st_mode, st.st_size,
                                 st.st_ctime_ns, st.st_mtime_ns)).encode(errors="surrogateescape"))
        if stat.S_ISDIR(st.st_mode):
            check(not os.path.ismount(path), "删除范围包含挂载点，已停止清理")
            for child in sorted(path.iterdir()):
                self.scan(child)
        elif (st.st_dev, st.st_ino) not in self.inodes:
            self.inodes.add((st.st_dev, st.st_ino))
            self.size += st.st_blocks * 512
            if stat.S_ISREG(st.st_mode) and path.suffix.lower() == ".dmg":
                self.dmgs += 1

    def include(self, root, path, title, *, file=False, linked=False):
        validate_path(root, path)
        if not path.exists():
            return False
        check(path.is_file() if file else path.is_dir(), "删除范围内有异常文件或目录")
        check(not any(v.is_relative_to(path.resolve()) for v in self.protected), "该目录仍被项目或其他需求使用")
        start = self.size
        self.scan(path)
        self.items.append(dict(title=title, path=str(path), bytes=self.size-start))
        if not linked:
            self.targets.append((root, path, file))
        return True

    def repos(self):
        b, j = self.board, self.job
        nexus = j["kind"] == "nexus"
        linked = b.linked and nexus
        root = Path.home() / ".codex" / "worktrees"
        tasks = b.home / "tasks" / j["id"]
        validate_path(b.home, tasks)
        trees = registrations(b.repo) if linked else {}
        self.branches = []
        expected = set()
        for generation in range(1, j["generation"] + 1):
            version = dict(j, generation=generation)
            branch = b.branch(version) if nexus else "codex/" + j["id"].lower()
            expected.add(branch)
            work = b.work(version)
            self.cwds.add(work.resolve())
            if linked:
                validate_path(root, work)
                check(not any(o.get("branch") == branch for o in self.others), "分支仍被其他需求使用")
                sha = linked_ref(b.repo, work, branch, trees)
                if sha:
                    check(generation < j["generation"] or j.get("branch") == branch,
                          "发现同名分支，但此需求没有创建记录，已停止清理")
                    exists = self.include(root, work, "Git 工作树", linked=True)
                    self.refs.append((work, branch, sha, exists))
                    self.add_branch(work, branch, sha, "本地分支", exists)
            # A task may have both an old standalone snapshot and a newer linked tree.
            copy = tasks / str(generation) / ("Nexus" if nexus else "output")
            self.cwds.add(copy.resolve())
            self.inspect_copy(copy, {branch}, "独立副本")
        if j.get("branch"):
            check(j["branch"] in expected, "记录的分支与需求编号不符")
        if tasks.is_dir():
            for path in tasks.glob("release-*"):
                self.inspect_copy(path, expected, "发布副本")

    def inspect_copy(self, path, allowed, title):
        validate_path(self.board.home, path)
        git = path / ".git"
        if not git.exists() and not git.is_symlink():
            return
        check(git.is_dir() and not git.is_symlink()
              and Path(p.git(path, "rev-parse", "--show-toplevel")).resolve() == path.resolve()
              and set(registrations(path)) == {path.resolve()}, "独立副本包含其他工作树，已停止清理")
        branch = p.git(path, "symbolic-ref", "--short", "HEAD")
        refs = p.git(path, "for-each-ref", "--format=%(refname:strip=2)", "refs/heads").splitlines()
        check(branch in allowed and refs == [branch], "独立副本包含其他分支，已停止清理")
        self.add_branch(path, branch, p.head(path, "HEAD"), title, True)

    def add_branch(self, work, branch, sha, title, exists):
        count, names = status(work) if exists else (0, [])
        self.dirty += count
        self.branches.append(dict(name=branch, sha=sha, path=str(work) if exists else "",
                                  title=title, dirty=count, files=names))

    def manifests(self):
        # Retain empty build-number reservations. A manifest never supplies a path to unlink.
        if self.job["kind"] != "nexus":
            return
        catalog = self.board.home / "beta"
        validate_path(self.board.home, catalog)
        for folder in sorted(catalog.glob("Nexus-*-beta.*")):
            if not re.fullmatch(r"Nexus-\d+\.\d+\.\d+-beta\.\d+", folder.name):
                continue
            path = folder / "manifest.json"
            validate_path(self.board.home, path)
            if path.is_file():
                entry = json.loads(path.read_text())
                if entry.get("job") == self.job["id"]:
                    check(entry.get("name") == folder.name + ".dmg", "内测包清单与版本不符")
                    self.include(self.board.home, path, "内测包清单", file=True)

    def options(self):
        b, j = self.board, self.job
        link = j.get("link") or {}
        self.page = link.get("page", "")
        binding = b.projects[j["project"]].get("binding", {})
        can_trash = bool(self.page and b.notion and binding.get("enabled") and binding.get("source")
                         == link.get("source") and not any(
                             o.get("link", {}).get("page") == self.page for o in self.others))
        shared = {tid for other in self.others for tid in thread_ids(other)}
        self.threads = [tid for tid in thread_ids(j) if tid not in shared]
        self.legacy = {s["id"]: (b.repo.resolve(), s["title"]) for s in j.get("sessions", [])
                       if s["id"] in self.threads and s.get("phase") == "历史整理"
                       and s.get("title", "").startswith(j["id"] + " · ")}
        can_delete = b.linked and bool(self.threads) and all(str(uuid.UUID(t)) == t for t in self.threads)
        self.summary = dict(bytes=self.size, dirty=self.dirty, branches=self.branches, items=self.items,
                            attachments=len(self.files), dmgs=self.dmgs, installed=b.local.get("job") == j["id"],
                            notion=bool(self.page), canTrash=can_trash, chats=len(self.threads),
                            shared=len(thread_ids(j))-len(self.threads), canDeleteChats=can_delete,
                            legacy=[title for _, title in self.legacy.values()])
        self.digest.update(json.dumps([self.summary, link, self.threads], sort_keys=True).encode())
        self.signature = self.digest.hexdigest()

    def remove_local(self):
        b = self.board
        for path, branch, sha, exists in self.refs:
            root = Path.home() / ".codex" / "worktrees"
            validate_path(root, path)
            check(linked_ref(b.repo, path, branch, registrations(b.repo)) == sha,
                  "工作树或分支已变化，请重新预览")
            if exists:
                p.git(b.repo, "worktree", "remove", "--force", str(path), timeout=120)
                check(not path.exists() and linked_ref(b.repo, path, branch, registrations(b.repo)) == sha,
                      "工作树清理尚未完成，请重新预览")
            # Compare and delete the exact local ref. Never follow a symbolic ref to main.
            p.git(b.repo, "update-ref", "--no-deref", "-d", "refs/heads/" + branch, sha)
            if exists and not any(path.parent.iterdir()):
                path.parent.rmdir()
        for root, path, file in self.targets:
            validate_path(root, path)
            if file:
                path.unlink()
            else:
                shutil.rmtree(path)


def forget(board, job, page):
    key = job["id"]
    page_hash = hashlib.sha256(page.encode()).hexdigest() if page else None
    local = board.local
    if local.get("job") == key or (local.get("backup") and
            Path(local["backup"]).is_relative_to(board.home / "backups" / key)):
        # The installed binary and its fingerprint stay intact.
        local = dict(local, job="", sha="", backup="", before="")
    board.db.execute("BEGIN IMMEDIATE")
    try:
        if local is not board.local:
            board.save("installed", local)
        board.db.execute("INSERT INTO deleted VALUES (?,?)", (key, page_hash))
        board.db.execute("DELETE FROM records WHERE id=?", (key,))
        board.db.execute("COMMIT")
    except Exception:
        board.db.execute("ROLLBACK")
        raise
    board.local = local
    board.deleted[key] = page_hash
    board.jobs.pop(key)
    board.chat_retry.pop(key, None)
    board.wake.set()


def eligible(board, data):
    key = data.get("id")
    j = board.jobs.get(key)
    check(j and j["id"] == key and type(data.get("rev")) is int and data["rev"] == j["rev"]
          and j["state"] == "cancelled", "只能删除已取消且未变化的需求，请刷新后重试")
    check(not j.get("stopRequested") and not j.get("betaBuilding")
          and key not in board.running and key not in board.committing and key not in board.chat_sync
          and key not in board.purging, "任务正在收尾或清理，请稍后再试")
    return j


def handle(board, data):
    key = data.get("id")
    preview = data["action"] == "previewDelete"
    allowed = {"id", "rev", "action"} if preview else {"id", "rev", "action", "token", "confirm", "notion", "chats"}
    check(isinstance(key, str) and set(data) <= allowed, "删除请求包含无效参数")
    if preview:
        with board.lock:
            job = eligible(board, data)
            plan = Plan(board, job)
            token = secrets.token_urlsafe(32)
            board.delete_previews[key] = (token, job["rev"], plan.signature, time.monotonic()+300)
            return dict(plan.summary, token=token)
    check(data.get("confirm") == key and isinstance(data.get("token"), str) and
          all(type(data.get(x, False)) is bool for x in ("notion", "chats")), "请按预览输入完整需求编号")
    guard = board.notion.guard if board.notion else nullcontext()
    with guard:
        with board.lock:
            job = eligible(board, data)
            proof = board.delete_previews.get(key)
            check(proof and proof[0] == data["token"] and proof[1] == job["rev"] and time.monotonic() < proof[3],
                  "预览已失效，请重新预览")
            board.delete_previews.pop(key)
            plan = Plan(board, job)
            check(plan.signature == proof[2], "文件、分支或关联记录已变化，请重新预览")
            check(not data.get("notion") or plan.summary["canTrash"], "请核对 Notion 关联后重试")
            check(not data.get("chats") or plan.summary["canDeleteChats"], "不能删除这些 Codex 对话")
            board.purging.add(key)
        removed = 0
        local_started = False
        trashed = False
        try:
            def deleted(tid):
                # Persist successful deletions so a partial retry skips these threads.
                nonlocal removed
                removed += 1
                with board.lock:
                    for field in ("sessions", "priorConversations"):
                        if field in job:
                            job[field] = [v for v in job[field] if v["id"] != tid]
                    if (job.get("conversation") or {}).get("id") == tid:
                        job.update(conversation=None, chatPending=[])
                    board.save(key, job)

            if data.get("chats"):
                if data.get("notion"):
                    # Validate both destinations first. Recheck the page before a later write.
                    trashed = board.notion.requirement_in_trash(job)
                codex_chat.delete_threads(board.home, plan.threads, plan.cwds, deleted, plan.legacy)
            if data.get("notion"):
                board.notion.trash_requirement(job)
                trashed = True
            with board.tree_lock, board.lock:
                # External calls can take time. Check again before removing any local files.
                current = Plan(board, job)
                check((current.signature == proof[2] if not data.get("chats") else
                       not current.threads and current.items == plan.items and current.branches == plan.branches
                       and current.file_signature == plan.file_signature), "文件或分支已变化，请重新预览")
                local_started = True
                current.remove_local()
                forget(board, job, plan.page)
            return {"id": key, "notion": bool(data.get("notion")), "chats": len(plan.threads) if data.get("chats") else 0}
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, p.Invalid) as exc:
            detail = "需求记录已保留，部分本地内容可能已删除。" if local_started else "需求记录、文件和分支已保留。"
            if data.get("chats"):
                detail += f"已删除 {removed}/{len(plan.threads)} 个对话。"
            if trashed:
                detail += "Notion 需求已在回收站。"
            reason = str(exc).rstrip("。")
            retry = "" if "重新预览" in reason else "请重新预览。"
            raise p.Invalid(f"删除未完成。{detail}{reason}。{retry}") from exc
        finally:
            with board.lock:
                board.purging.discard(key)
