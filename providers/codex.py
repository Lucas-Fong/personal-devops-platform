"""Preserve durable app-server conversations and ephemeral Codex runs."""
import json
from pathlib import Path
import tempfile

import pipeline as p
import codex_chat

ID, NAME, EXE = "codex", "Codex", "codex"
IMAGES, CHAT_LINK = True, True


def run(*, work, text, rules, policy, fmt, readonly, stop, project, title, on_thread,
        thread_id, phase, images, timeout, **kwargs):
    if on_thread:
        return codex_chat.converse(project, work, title, policy, "【"+phase+"】\n"+text,
                                   fmt, readonly, stop, on_thread, thread_id,
                                   **({"images":images} if images else {}))
    with tempfile.TemporaryDirectory(dir=work.parent) as td:
        spec, last = Path(td)/"format.json", Path(td)/"answer.json"
        spec.write_text(json.dumps(fmt, ensure_ascii=False))
        args = [EXE, "exec", "--ignore-user-config", "--ignore-rules", "--ephemeral",
                "--enable", "respect_system_proxy", "--disable", "apps", "--disable", "plugins",
                "--disable", "hooks", "--disable", "multi_agent", "-c", 'web_search="disabled"',
                "--sandbox", "read-only" if readonly else "workspace-write", "--color", "never",
                "--output-schema", str(spec), "-o", str(last), "-"]
        if readonly and not project and phase == "执行":
            # One-shot connection and project preference prompts need no shell.
            args[-1:-1] = ["--disable", "shell_tool"]
        for image in images:
            args[-1:-1] = ["--image", image]
        p.run(args, work, inp=rules+"\n"+text, stop=stop, timeout=timeout,
              env={**p.ENV, "TMPDIR":tempfile.gettempdir()})
        return json.loads(last.read_text())


def receipt(work, entry, note, stop):
    codex_chat.converse(None, work, entry["title"],
        "本轮仅记录工作台已发生的事实。禁止调用工具、操作文件或执行任务。"
        "只用一句中文确认收到记录，不做验收、推送、授权或下一步操作。",
        note["text"], None, True, stop, lambda _: None, entry["id"], note["mark"])
