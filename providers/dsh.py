"""DeepSeek Harness non-interactive profile. Disable unrelated tools per invocation."""
import json
import re
import subprocess
from pathlib import Path
import tempfile

import pipeline as p
from . import common

ID, NAME, EXE = "dsh", "DeepSeek Harness", "dsh"
IMAGES, CHAT_LINK = False, False
DISABLE = ("tool-bash tool-pwsh tool-working-directory tool-web tool-plugin-manager tool-workflow "
           "tool-skill tool-subagent tool-subagent-control tool-subagent-fork tool-goal tool-jobs "
           "tool-todo skill-filesystem agent-instructions mcp-resources tool-executor-ptc").split()


def models():
    """Ask the installed headless bundle for the API route's catalog, never its secrets."""
    with tempfile.TemporaryDirectory(prefix="devops-dsh-models-") as root:
        out = subprocess.run([EXE, "headless", "--dump-config-schema"], cwd=root,
                             env={**p.ENV, "DSH_HOME": root}, capture_output=True, text=True,
                             timeout=5)
    # Some releases exit 1 for a config-schema warning but still emit valid JSON.
    if out.returncode not in (0, 1):
        return []
    schema = json.loads(out.stdout)
    for entry in schema.get("x-cordis", {}).get("entries", []):
        if entry.get("id") != "llm-deepseek":
            continue
        # Definition numbers change across releases. Resolve the plugin's own reference.
        key = entry.get("configRef", "").removeprefix("#/$defs/")
        cfg = schema.get("$defs", {}).get(key, {})
        for variant in [cfg, *cfg.get("anyOf", [])]:
            items = variant.get("properties", {}).get("models", {}).get("default")
            if isinstance(items, list):
                return [(m["id"], m.get("name") or m["id"]) for m in items
                        if isinstance(m, dict) and isinstance(m.get("id"), str)]
    return []


def failure(reason):
    # The desktop account and the API key are independent authentication routes.
    hint = str(reason).lower()
    if "account_sign_in_required" in hint:
        return p.Invalid(NAME + " 的桌面账号在后台未登录，请核对 headless 的账号设置或使用本机 API 配置")
    if "missing_cred" in hint or "no api key" in hint:
        return p.Invalid(NAME + " 未取得本机 API 凭证，请在 Harness 的模型设置中检查 DeepSeek API 配置。桌面账号登录与 API 认证分开。")
    return common.failure(NAME, reason)


def run(*, work, text, rules, fmt, readonly, stop, on_thread, thread_id, phase, files, timeout,
        model="", **kwargs):
    sid, response = None, None

    def event(row):
        nonlocal sid, response
        kind = row.get("type")
        if kind == "error":
            raise failure(row)
        if kind == "session":
            sid = row.get("sessionId")
            if (not isinstance(sid,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,150}",sid)
                    or (thread_id and sid != thread_id) or Path(row.get("cwd","")).resolve()!=work.resolve()):
                raise p.Invalid("DeepSeek Harness 会话或目录与需求不符")
        if kind == "final":
            reason = row.get("reason") or {}
            if not sid or row.get("sessionId") != sid or not isinstance(reason, dict) or reason.get("kind") != "completed":
                raise failure(reason)
            response = row.get("text")

    with tempfile.TemporaryDirectory(prefix="devops-dsh-") as temp:
        patch = Path(temp).resolve()/"task.yml"
        patch_text = "".join(f"- id: {key}\n  disabled: true\n" for key in DISABLE)
        # Let Harness resolve credentials from its own store for this process only.
        patch_text += "- id: credentials\n  disabled: false\n"
        if model:
            patch_text += ("- id: agent-default-model\n  config:\n    provider: deepseek-official\n"
                           "    model: " + json.dumps(model) + "\n")
        patch.write_text(patch_text)
        args = [EXE, "headless", "--patch", str(patch), "--json", "--permission-mode",
                "read-only" if readonly else "workspace-write", "--approval-policy","never"]
        if thread_id:
            args += ["--session-id", thread_id]
        common.invoke([*args,"-"],work,Path(temp),name=NAME,profile=".dsh",readonly=readonly,
                      files=files,text=common.prompt(rules,text,fmt,phase),timeout=timeout,stop=stop,event=event)
    if not sid or not response:
        raise p.Invalid("DeepSeek Harness 缺少完成记录")
    if on_thread:
        if model:
            on_thread(sid, model=model)
        else:
            on_thread(sid)
    return common.result(response)
