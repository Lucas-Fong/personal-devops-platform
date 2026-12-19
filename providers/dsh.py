"""DeepSeek Harness non-interactive profile. Disable unrelated tools per invocation."""
import re
from pathlib import Path
import tempfile

import pipeline as p
from . import common

ID, NAME, EXE = "dsh", "DeepSeek Harness", "dsh"
IMAGES, CHAT_LINK = False, False
DISABLE = ("tool-bash tool-pwsh tool-working-directory tool-web tool-plugin-manager tool-workflow "
           "tool-skill tool-subagent tool-subagent-control tool-subagent-fork tool-goal tool-jobs "
           "tool-todo skill-filesystem agent-instructions mcp-resources tool-executor-ptc").split()


def run(*, work, text, rules, fmt, readonly, stop, on_thread, thread_id, phase, files, timeout, **kwargs):
    sid, response = None, None

    def event(row):
        nonlocal sid, response
        kind = row.get("type")
        if kind == "error":
            raise common.failure(NAME,row)
        if kind == "session":
            sid = row.get("sessionId")
            if (not isinstance(sid,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,150}",sid)
                    or (thread_id and sid != thread_id) or Path(row.get("cwd","")).resolve()!=work.resolve()):
                raise p.Invalid("DeepSeek Harness 会话或目录与需求不符")
        if kind == "final":
            reason = row.get("reason") or {}
            if not sid or row.get("sessionId") != sid or not isinstance(reason, dict) or reason.get("kind") != "completed":
                raise common.failure(NAME,reason)
            response = row.get("text")

    with tempfile.TemporaryDirectory(prefix="devops-dsh-") as temp:
        patch = Path(temp).resolve()/"task.yml"
        patch.write_text("".join(f"- id: {key}\n  disabled: true\n" for key in DISABLE))
        args = [EXE, "headless", "--patch", str(patch), "--json", "--permission-mode",
                "read-only" if readonly else "workspace-write", "--approval-policy","never"]
        if thread_id:
            args += ["--session-id", thread_id]
        common.invoke([*args,"-"],work,Path(temp),name=NAME,profile=".dsh",readonly=readonly,
                      files=files,text=common.prompt(rules,text,fmt,phase),timeout=timeout,stop=stop,event=event)
    if not sid or not response:
        raise p.Invalid("DeepSeek Harness 缺少完成记录")
    if on_thread:
        on_thread(sid)
    return common.result(response)
