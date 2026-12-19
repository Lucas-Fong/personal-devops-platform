"""One durable Codex thread per requirement, with a separate sandbox per turn."""
from contextlib import contextmanager
from graphlib import CycleError, TopologicalSorter
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import tempfile
import time
import uuid

import pipeline as p


class WriterBusy(p.Invalid):
    """No turn was submitted. The existing thread still belongs to another client."""


class Client:
    def __init__(self, proc, stop, timeout):
        self.proc, self.stop = proc, stop
        self.deadline = time.monotonic() + timeout
        self.pending = b""
        self.seq = 0
        self.answer = ""
        self.finished = None

    def send(self, **message):
        self.proc.stdin.write((json.dumps(message, ensure_ascii=False)+"\n").encode())
        self.proc.stdin.flush()

    def read(self):
        while True:
            if self.stop and self.stop.is_set():
                raise p.Stopped()
            if time.monotonic() > self.deadline:
                raise p.Invalid("Codex 会话超时，请在任务卡中查看进度")
            if b"\n" in self.pending:
                raw, self.pending = self.pending.split(b"\n", 1)
                return json.loads(raw)
            if select.select([self.proc.stdout], [], [], 0.3)[0]:
                data = os.read(self.proc.stdout.fileno(), 65536)
                if not data:
                    raise p.Invalid("Codex 连接中断，已保留本轮记录")
                self.pending += data
                if len(self.pending) > 32 * 1024 * 1024:
                    raise p.Invalid("Codex 事件过大，已暂停")

    def receive(self):
        event = self.read()
        method, data = event.get("method"), event.get("params", {})
        if method and "id" in event:
            # Never grant file, command, tool or authentication requests on the user's behalf.
            self.send(id=event["id"], error={"code":-32601, "message":"Interactive approvals disabled"})
        elif method == "item/completed":
            item = data["item"]
            if item["type"] == "agentMessage" and item.get("phase") != "commentary":
                self.answer = item["text"]
        elif method == "turn/completed":
            self.finished = data["turn"]
        return event

    def call(self, method, **params):
        self.seq += 1
        self.send(id=self.seq, method=method, params=params)
        while True:
            event = self.receive()
            if "method" not in event and event.get("id") == self.seq:
                if "error" in event:
                    message = p.clean(event["error"]["message"])[:500]
                    if (method == "thread/resume" and
                            message == f"thread {params['threadId']} already has an active writer"):
                        raise WriterBusy(method + " · " + message)
                    raise p.Invalid(method + " · " + message)
                return event["result"]

    def project_id(self, project):
        cursor = None
        while True:
            page = self.call("project/list", limit=100, cursor=cursor)
            for candidate in page["data"]:
                if any(Path(root["path"]) == project for root in candidate["roots"]):
                    return candidate["id"]
            cursor = page.get("nextCursor")
            if not cursor:
                return None

    def idle_tip(self, tid):
        # A fresh app-server reports notLoaded even when the desktop owns the
        # writer. Check the persisted turns as well as the local thread status.
        thread = self.call("thread/read", threadId=tid, includeTurns=True)["thread"]
        turns = thread.get("turns") or []
        if (thread.get("id") != tid or thread.get("status", {}).get("type") not in ("idle", "notLoaded")
                or not turns or any(t.get("status") not in ("completed", "interrupted", "failed") for t in turns)
                or not turns[-1].get("id")):
            raise WriterBusy("Codex 原对话仍在执行或无法确认已结束，未重复提交")
        return turns[-1]["id"]

    def initialize(self):
        self.call("initialize", capabilities={"experimentalApi":True},
                  clientInfo={"name":"nexus_devops","title":"Nexus DevOps","version":"1.0"})
        self.send(method="initialized", params={})

    def run(self, project, work, title, instructions, text, fmt, plan, on_thread,
            thread_id=None, receipt=None, images=(), model=""):
        self.initialize()
        # Only use the names to turn off inherited MCP servers for this isolated worker.
        names = self.call("config/read", cwd=str(work), includeLayers=False)["config"].get("mcp_servers") or {}
        cfg = {f"mcp_servers.{name}.enabled":False for name in names}
        cfg.update({"sandbox_workspace_write.writable_roots":[], "sandbox_workspace_write.network_access":False})
        roots = [str(work)]
        options = dict(cwd=str(work), runtimeWorkspaceRoots=roots, config=cfg,
                       developerInstructions=instructions, approvalPolicy="never",
                       sandbox="read-only" if plan else "workspace-write")
        if model:
            options["model"] = model
        forked_from = None
        if thread_id:
            if receipt:
                history = self.call("thread/read", threadId=thread_id, includeTurns=True)["thread"]
                for turn in reversed(history["turns"]):
                    if any(content.get("text","").startswith(receipt) for item in turn["items"]
                           if item["type"] == "userMessage" for content in item["content"]):
                        return {}
            try:
                started = self.call("thread/resume", threadId=thread_id, **options)
            except WriterBusy:
                # Only a rejected resume may branch. Never replay turn/start,
                # interrupt the desktop, or create a thread just to log a receipt.
                if receipt:
                    raise
                tip = self.idle_tip(thread_id)
                started = self.call("thread/fork", threadId=thread_id, lastTurnId=tip,
                                    ephemeral=False, deferGoalContinuation=True, **options)
                if (started["thread"].get("forkedFromId") != thread_id
                        or started["thread"]["id"] == thread_id
                        or started["thread"].get("ephemeral") is not False):
                    raise p.Invalid("无法核实接续对话的来源，已停止")
                if self.idle_tip(thread_id) != tip:
                    raise WriterBusy("Codex 原对话已有新进展，未重复提交")
                forked_from = thread_id
                title += " · 接续"
        else:
            if receipt:
                raise p.Invalid("没有可续接的对话，不能另开记录")
            started = self.call("thread/start", projectId=self.project_id(project) if project else None,
                                ephemeral=False, **options)
        policy = started["sandbox"]
        if (started["runtimeWorkspaceRoots"] != roots or started["cwd"] != str(work)
                or policy["type"] != ("readOnly" if plan else "workspaceWrite")
                or policy.get("networkAccess") or any(x not in roots for x in policy.get("writableRoots", []))):
            raise p.Invalid("Codex 工作目录或沙箱与需求不符，已停止")
        tid = str(uuid.UUID(started["thread"]["id"]))
        if thread_id and not forked_from and thread_id != tid:
            raise p.Invalid("Codex 返回了不同的需求对话，已停止")
        if receipt:
            prompt = receipt + "\n" + text + "\n\n仅确认收到这条记录，不执行任何操作。"
        else:
            prompt = text
        inputs = [{"type":"text", "text":prompt}]
        if not receipt:
            inputs.extend({"type":"localImage", "path":path} for path in images)
        self.call("turn/start", threadId=tid, input=inputs,
                  outputSchema=fmt, runtimeWorkspaceRoots=roots, cwd=str(work),
                  **({"effort":"low"} if receipt else {}),
                  **({"model":model} if model else {}))
        if forked_from:
            on_thread(tid, forked_from=forked_from, **({"model":model} if model else {}))
        elif model:
            on_thread(tid, model=model)
        else:
            on_thread(tid)
        # On first persistence the rollout may not yet exist. The first message also starts with the title.
        rename_after = time.monotonic() + 1
        named = False
        while self.finished is None:
            self.receive()
            if not named and (time.monotonic() >= rename_after or self.finished):
                try:
                    self.call("thread/name/set", threadId=tid, name=title)
                    named = True
                except p.Invalid:
                    rename_after = time.monotonic() + 5
        if self.finished["status"] != "completed":
            error = self.finished.get("error") or {}
            message = p.clean(error.get("message") or self.finished["status"])
            hint = message.lower()
            if any(k in hint for k in ("quota", "usage limit", "rate limit", "balance", "limit exceeded",
                                       "额度", "insufficient", "429", "exhausted", "credit")):
                raise p.Invalid("Codex 额度不足或调用受限，可稍后重试、切换模型或更换 AI")
            raise p.Invalid("Codex 未完成 · " + message[:650])
        return {} if receipt else json.loads(self.answer)


def converse(project, work, title, instructions, text, fmt, plan, stop, on_thread,
             thread_id=None, receipt=None, images=(), model=""):
    if stop and stop.is_set():
        raise p.Stopped()
    with session(work, stop, 90 if receipt else 240 if plan else 1800, bool(receipt)) as client:
        return client.run(project, work, title, instructions, text, fmt, plan, on_thread,
                          thread_id, receipt, images, model)


def check_deletion(client, ids, workdirs, legacy):
    # A fork pins its original. Only order the approved IDs, never expand the deletion scope.
    selected = dict.fromkeys(ids)
    order = TopologicalSorter()
    for tid in selected:
        order.add(tid)
    for tid in selected:
        thread = client.call("thread/read", threadId=tid, includeTurns=True)["thread"]
        cwd = Path(thread.get("cwd", "")).resolve()
        # The oldest imported planning chat may predate the first worktree.
        known = cwd in workdirs or (tid in legacy and legacy[tid] == (cwd, thread.get("name")))
        if thread.get("id") != tid or str(uuid.UUID(tid)) != tid or not known:
            raise p.Invalid("Codex 对话与需求工作目录不匹配，已停止删除")
        if (thread.get("status", {}).get("type") not in ("idle", "notLoaded") or
                any(t.get("status") not in ("completed", "failed", "interrupted")
                    for t in thread["turns"])):
            raise WriterBusy("Codex 对话仍在执行，请结束后再试")
        parent = thread.get("forkedFromId")
        if parent in selected:
            order.add(parent, tid)
    try:
        return list(order.static_order())
    except CycleError as exc:
        raise p.Invalid("Codex 对话接续关系异常，已停止删除") from exc


def delete_threads(home, ids, workdirs, deleted, legacy=None):
    with session(home, None, 120, True) as client:
        client.initialize()
        # Check every thread before issuing the first destructive command.
        order = check_deletion(client, ids, workdirs, legacy or {})
        for tid in order:
            try:
                client.call("thread/delete", threadId=tid)
            except p.Invalid as exc:
                if "forked history still references it" in str(exc):
                    raise p.Invalid("仍有接续对话引用原对话。若要保留剩余对话，重新预览时请勿勾选删除对话。") from exc
                raise
            deleted(tid)


@contextmanager
def session(work, stop, timeout, disable_shell):
    args = ["codex", "app-server", "--disable", "apps", "--disable", "plugins", "--disable", "hooks",
            "--disable", "multi_agent", "--enable", "respect_system_proxy", "-c", 'web_search="disabled"']
    if disable_shell:
        args.extend(["--disable", "shell_tool"])
    with subprocess.Popen(args, cwd=work, env={**p.ENV, "TMPDIR":tempfile.gettempdir()},
                          start_new_session=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        try:
            yield Client(proc, stop, timeout)
        finally:
            try:
                proc.stdin.close()
                proc.wait(timeout=2)
            except (BrokenPipeError, subprocess.TimeoutExpired):
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
