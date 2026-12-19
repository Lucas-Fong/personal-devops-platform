"""Local, trusted adapters. Only registered IDs can come from the browser."""
import shutil
import tempfile
from pathlib import Path

import pipeline as p
from . import codex, codebuddy, dsh

REGISTRY = {module.ID: module for module in (codex, codebuddy, dsh)}
DEFAULT = codex.ID


def get(key):
    if not isinstance(key, str) or key not in REGISTRY:
        raise p.Invalid("请选择已接入的 AI")
    return REGISTRY[key]


def choice(key, *, inherit=False):
    return "" if inherit and key == "" else get(key).ID


def resolve(settings, project, override=""):
    if override != "":
        return choice(override)
    return choice(project.get("provider") or settings.get("provider", DEFAULT))


def for_job(job):
    # Missing IDs predate provider selection. Never re-route them through a new default.
    return get(job.get("provider", DEFAULT))


def check_attachments(key, attachments):
    provider = get(key)
    if not provider.IMAGES and any(a["type"].startswith("image/") for a in attachments):
        raise p.Invalid(provider.NAME + " 暂不支持图片附件，请选择支持图片的 AI")


def catalog():
    return [dict(id=m.ID, name=m.NAME, installed=bool(shutil.which(m.EXE, path=p.PATH)),
                 images=m.IMAGES, chatLink=m.CHAT_LINK) for m in REGISTRY.values()]


def limits(raw):
    if (not isinstance(raw, dict) or not raw.keys() <= REGISTRY.keys()
            or any(type(n) is not int or not 1 <= n <= 4 for n in raw.values())):
        raise p.Invalid("每个 AI 的并行上限为 1 至 4")
    return dict(raw)


def probe(key):
    """Never send a real project, prompt or attachment in a connection test."""
    provider = get(key)
    with tempfile.TemporaryDirectory(prefix="devops-probe-") as tmp:
        root = Path(tmp).resolve()
        p.git(root, "init", "-q", "-b", "main")
        result = p.ask(root, {"request": '只返回 {"text":"OK"}'}, provider=key,
                       instructions="仅测试连接。禁止读取文件、使用工具或修改任何内容。",
                       output=p.schema(text=p.TEXT), read_only=True, timeout=75)
        if result["text"].strip() != "OK":
            raise p.Invalid(provider.NAME + " 未返回约定的测试结果")
    return {"provider":key, "ok":True}
