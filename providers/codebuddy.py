"""CodeBuddy Code CLI, scoped to native file tools in one checked task directory."""
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
import uuid

import pipeline as p
from . import common

ID, NAME, EXE = "codebuddy", "CodeBuddy", "codebuddy"
IMAGES, CHAT_LINK = False, False


def models():
    """Model IDs advertised by the installed CodeBuddy CLI; cached by providers.models."""
    exe = shutil.which(EXE, path=p.PATH)
    if not exe:
        return []
    try:
        with tempfile.TemporaryDirectory(prefix="devops-codebuddy-models-") as work:
            done = subprocess.run([exe, "--help"], cwd=work, capture_output=True, text=True,
                                  timeout=5, env=p.ENV, check=True)
    except (OSError, subprocess.SubprocessError):
        return []
    match = re.search(r"Currently supported:\s*\(([^)]*)\)", done.stdout or "")
    if not match:
        return []
    return [(name, name) for name in (part.strip() for part in match.group(1).split(",")) if name]


def run(*, work, text, rules, fmt, readonly, stop, on_thread, thread_id, phase, files, timeout,
        model="", **kwargs):
    sid = str(uuid.UUID(thread_id)) if thread_id else str(uuid.uuid4())
    tools = "Read,Glob,Grep" + ("" if readonly else ",Edit,Write")
    restrictions = ("Bash,PowerShell,Agent,Task,Skill,WebFetch,WebSearch,SendMessage,"
                    "Workflow,REPL,NotebookEdit,EnterWorktree,ComputerUse,LibraryUpload")
    if readonly:
        restrictions += ",Edit,Write"
    settings = {"disableAllHooks":True, "memory":{"autoMemoryEnabled":False,
                "memoryExtraction":False,"parentDiscovery":False}}
    args = [EXE, "-p", "--output-format", "stream-json", "--verbose",
            "--resume" if thread_id else "--session-id", sid,
            "--strict-mcp-config", "--setting-sources", "user", "--settings", json.dumps(settings),
            "--permission-mode", "dontAsk" if readonly else "acceptEdits", "--tools", tools, "--allowedTools", *tools.split(","),
            "--disallowedTools", *restrictions.split(","), "--max-turns", "80"]
    if model:
        args += ["--model", model]
    if not on_thread:
        args.append("--no-session-persistence")
    response = None
    remembered = False

    def event(row):
        nonlocal response, remembered
        if row.get("type") == "result" and (row.get("is_error") or row.get("subtype") != "success"):
            raise common.failure(NAME,row)
        if row.get("type") == "result" or (row.get("type")=="system" and row.get("subtype")=="init"):
            if row.get("session_id") != sid:
                raise p.Invalid("CodeBuddy 返回的会话与需求不符")
            if on_thread and not remembered:
                on_thread(sid, model=row.get("model","") or model)
                remembered = True
            if row["type"] == "result":
                response = row.get("structured_output") or row.get("result")

    with tempfile.TemporaryDirectory(prefix="devops-codebuddy-") as temp:
        common.invoke(args,work,Path(temp),name=NAME,profile=".codebuddy",readonly=readonly,
                      files=files,text=common.prompt(rules,text,fmt,phase),timeout=timeout,stop=stop,event=event)
    return common.result(response)
