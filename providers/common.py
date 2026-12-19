"""Bounded CLI transport. Model tools have no shell, approval or Git authority."""
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time

import pipeline as p


def prompt(rules, text, fmt, phase):
    return (rules + "\n【" + phase + "】\n" + text +
            "\n\n完成本环节后，最后一条回答只输出一个严格符合以下 JSON Schema 的 JSON 对象。"
            "禁止 Markdown 包裹、解释或额外字段。字符串内部换行须转义。\n" +
            json.dumps(fmt, ensure_ascii=False))


def result(value):
    if isinstance(value, dict):
        return value
    if not isinstance(value, str):
        raise ValueError("missing result")
    body = value.strip()
    if body.startswith("```") and body.endswith("```"):
        body = re.sub(r"^```(?:json)?\s*", "", body[:-3], flags=re.I)
    return json.loads(body)


def command(args, work, temp, readonly, profile, files):
    # Unlike interactive clients, never allow edits outside the current task.
    # CLI-owned account/session storage must remain accessible to the CLI itself.
    params = {"WORK":work.resolve(), "TEMP":temp.resolve(), "HOME":Path.home().resolve(),
              "PROFILE":Path.home()/profile,"CONFIG":Path.home()/(profile+".json"), "GIT":work.resolve()/".git"}
    sb = """(version 1)
(allow default)
(deny file-write*)
(deny file-read-data (subpath (param "HOME")) (subpath "/private/var/folders") (subpath "/private/tmp"))
(allow file-read-data (subpath (param "WORK")) (subpath (param "TEMP")) (subpath (param "PROFILE")) (literal (param "CONFIG")))
(allow file-write* (literal "/dev/null") (literal "/dev/tty") (subpath (param "TEMP")) (subpath (param "PROFILE")))
"""
    if profile == ".codebuddy":
        params["EXT"] = Path.home()/"Library/Application Support/CodeBuddyExtension"
        sb += '(allow file-read-data file-write* (subpath (param "EXT")))\n'
    for i, parent in enumerate(work.resolve().parents):
        params[f"PARENT{i}"] = parent
        sb += f'(allow file-read-data (literal (param "PARENT{i}")))\n'
    if not readonly:
        sb += '(allow file-write* (subpath (param "WORK")))\n'
    sb += '(deny file-write* (subpath (param "GIT")))\n'
    for i, f in enumerate(files):
        params[f"READ{i}"] = Path(f).resolve()
        sb += f'(allow file-read-data (literal (param "READ{i}")))\n'
    return ["/usr/bin/sandbox-exec", *[v for k,path in params.items() for v in ("-D",k+"="+str(path))],
            "-p",sb,*args]


def invoke(args, work, temp, *, name, profile, text, readonly, files, timeout, stop, event):
    """Parse only provider events, never persist tool traces, reasoning or raw stderr."""
    if stop and stop.is_set():
        raise p.Stopped()
    if not shutil.which(args[0], path=p.PATH):
        raise p.Invalid(name+" 未安装或不在工作台的命令搜索路径中")
    cmd = command(args,work,temp,readonly,profile,files)
    env = {**p.ENV, "TMPDIR":str(temp.resolve())+"/", "LANG":"en_US.UTF-8"}
    deadline = time.monotonic()+timeout
    with tempfile.TemporaryFile() as src, tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as err:
        src.write(text.encode())
        src.seek(0)
        with subprocess.Popen(cmd, cwd=work, env=env, stdin=src, stdout=stdout, stderr=err,
                              start_new_session=True) as proc:
            offset, pending = 0, b""
            try:
                while True:
                    if stop and stop.is_set():
                        raise p.Stopped()
                    if time.monotonic() > deadline:
                        raise p.Invalid(name + " 执行超时，已保留任务目录，可重试或更换 AI")
                    done = proc.poll() is not None
                    block = os.pread(stdout.fileno(), 262144, offset)
                    if block:
                        offset += len(block)
                        pending += block
                        if len(pending) > 16*1024*1024 or offset > 128*1024*1024:
                            raise p.Invalid(name+" 返回内容过大，已停止")
                    elif not done:
                        time.sleep(.12)
                        continue
                    elif pending:
                        pending += b"\n"
                    else:
                        break
                    *lines, pending = pending.split(b"\n")
                    for line in lines:
                        if line.strip().startswith(b"{"):
                            row = json.loads(line)
                            if isinstance(row, dict):
                                event(row)
            except BaseException:
                if proc.poll() is None:
                    try:
                        os.killpg(proc.pid,signal.SIGTERM)
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        os.killpg(proc.pid,signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                raise
            if proc.returncode:
                raise p.Invalid(f"{name} 退出码 {proc.returncode}，请核对本机 CLI 登录、模型和连接")


def failure(name, message):
    if isinstance(message, dict):
        message = {k: v for k, v in message.items() if k not in ("session_id", "sessionId")}
    hint = str(message).lower()
    if "missing_cred" in hint or "no api key" in hint:
        return p.Invalid(name + " 缺少后台凭证，请在该工具的模型设置中完成认证后重新测试")
    if any(k in hint for k in ("quota","balance","limit exceeded","额度","insufficient","429",
                               "usage limit","rate limit","exhausted","credit")):
        return p.Invalid(name + " 额度不足或调用受限，可稍后重试、切换模型或更换 AI")
    if any(k in hint for k in ("session","resume","会话")):
        return p.Invalid(name + " 会话无法接续，请检查是否被占用，或更换 AI 接手")
    return p.Invalid(name+" 未完成，请核对本机 CLI 登录、模型、额度和网络")
