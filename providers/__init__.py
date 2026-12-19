"""Local, trusted adapters. Only registered IDs can come from the browser."""
from pathlib import Path
import re
import shutil
import tempfile
import time

import pipeline as p
from . import codex, codebuddy, dsh

REGISTRY = {module.ID: module for module in (codex, codebuddy, dsh)}
DEFAULT = codex.ID
MODELS_TTL = 900
MODELS_ERROR_TTL = 60
_model_cache = {}


def get(key):
    if not isinstance(key, str) or key not in REGISTRY:
        raise p.Invalid("请选择已接入的 AI")
    return REGISTRY[key]


def choice(key, *, inherit=False):
    return "" if inherit and key == "" else get(key).ID


def model(raw):
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise p.Invalid("模型名称格式无效")
    text = raw.strip()
    if len(text) > 100 or re.search(r"[\x00-\x1f\x7f]", text):
        raise p.Invalid("模型名称请控制在 100 字以内，且不含控制字符")
    return text


def provider_models(raw):
    if not isinstance(raw, dict) or not raw.keys() <= REGISTRY.keys():
        raise p.Invalid("请选择已接入 AI 的默认模型")
    return {key: model(value) for key, value in raw.items()}


def pool(raw):
    """Validate an ordered execution pool: unique AIs, each with model and 1-4 slots."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= len(REGISTRY):
        raise p.Invalid("执行 AI 池至少保留 1 个 AI，且不能重复")
    out, seen = [], set()
    for item in raw:
        if not isinstance(item, dict) or set(item) - {"provider", "model", "limit"}:
            raise p.Invalid("执行 AI 格式无效")
        key = get(item.get("provider")).ID
        if key in seen:
            raise p.Invalid("执行 AI 不能重复")
        seen.add(key)
        limit = item.get("limit")
        if type(limit) is not int or not 1 <= limit <= 4:
            raise p.Invalid("每个 AI 的并行上限为 1 至 4")
        out.append(dict(provider=key, model=model(item.get("model", "")), limit=limit))
    return out


def global_pool(settings):
    """Configured execution pool, deriving one from legacy single-AI settings if needed."""
    raw = settings.get("executePool")
    if isinstance(raw, list) and raw:
        return pool(raw)
    key = choice(settings.get("provider") or DEFAULT)
    slots = limits(settings.get("providerLimits", {}))
    total = settings.get("limit", 2)
    out = [dict(provider=key, model=model(settings.get("executeModel", "")), limit=slots.get(key) or total)]
    for name, count in slots.items():
        if name != key:
            out.append(dict(provider=name, model="", limit=count))
    return out


def project_pool(settings, project):
    """Effective execution pool for one project: subset of global entries, legacy overrides kept."""
    base = global_pool(settings)
    if not project:
        return base
    raw = project.get("executePool")
    known = {item["provider"]: item for item in base}
    if isinstance(raw, list):
        out = []
        for item in raw:
            if not isinstance(item, dict) or item.get("provider") not in known:
                continue
            entry = known[item["provider"]]
            limit = item.get("limit") or entry["limit"]
            if type(limit) is not int or not 1 <= limit <= 4:
                raise p.Invalid("每个 AI 的并行上限为 1 至 4")
            chosen = model(item.get("model", "")) or entry["model"]
            out.append(dict(provider=entry["provider"], model=chosen, limit=limit))
        if out:
            return out
    elif project.get("provider"):
        target = project["provider"]
        entry = known.get(target, dict(provider=target, model="", limit=settings.get("limit", 2)))
        return [dict(entry, model=model(project.get("executeModel", "")) or entry["model"])]
    elif project.get("executeModel"):
        out = [dict(item) for item in base]
        out[0]["model"] = model(project["executeModel"])
        return out
    return base


def project_pool_input(raw, base):
    """Validate a project's subset of the global pool. Empty model/limit inherit the global entry."""
    if raw is None:
        return None
    if not isinstance(raw, list) or not 1 <= len(raw) <= len(base):
        raise p.Invalid("项目执行 AI 只能从全局执行池中选择")
    known = {item["provider"]: item for item in base}
    out, seen = [], set()
    for item in raw:
        if not isinstance(item, dict) or set(item) - {"provider", "model", "limit"}:
            raise p.Invalid("项目执行 AI 格式无效")
        key = get(item.get("provider")).ID
        if key not in known or key in seen:
            raise p.Invalid("项目执行 AI 只能从全局执行池中选择，且不能重复")
        seen.add(key)
        limit = item.get("limit", 0) or 0
        if type(limit) is not int or not 0 <= limit <= 4:
            raise p.Invalid("每个 AI 的并行上限为 1 至 4")
        out.append(dict(provider=key, model=model(item.get("model", "")), limit=limit))
    return out


def default_entry(settings, project, attachments=()):
    entries = project_pool(settings, project)
    images = has_images(attachments)
    for item in entries:
        if not images or get(item["provider"]).IMAGES:
            return item
    raise p.Invalid("执行池中没有支持图片附件的 AI")


def pool_limit(settings, project, key):
    for item in project_pool(settings, project):
        if item["provider"] == key:
            return item["limit"]
    else:
        return limits(settings.get("providerLimits", {})).get(key, settings.get("limit", 2))


def role(settings, project, name):
    """Effective provider and model for a role (execution uses the pool's first AI)."""
    if name == "dispatch":
        key = project.get("dispatchProvider") or settings.get("dispatchProvider") or DEFAULT
        value = (project.get("dispatchModel", "") if project.get("dispatchProvider") else
                 project.get("dispatchModel") or settings.get("dispatchModel", ""))
        return get(key).ID, model(value)
    if name == "execute":
        first = project_pool(settings, project)[0]
        return get(first["provider"]).ID, model(first["model"])
    raise ValueError(name)


def resolve(settings, project, override=""):
    if override != "":
        return choice(override)
    return role(settings, project, "execute")[0]


def for_job(job):
    # Missing IDs predate provider selection. Never re-route them through a new default.
    return get(job.get("provider", DEFAULT))


def model_for(settings, project, provider, job=None):
    """Configured model for a provider: frozen job value, then pool entry, then role config."""
    provider = get(provider).ID
    if job is not None and job.get("provider") == provider and "model" in job:
        return model(job.get("model", ""))
    for item in project_pool(settings, project):
        if item["provider"] == provider:
            return item["model"]
    if provider in settings.get("providerModels", {}):
        return model(settings["providerModels"][provider])
    for name in ("dispatch",):
        key, value = role(settings, project, name)
        if key == provider:
            return value
    # A provider selected by hand (not the project override) still uses its global role model.
    key, value = role(settings, {}, "dispatch")
    if key == provider:
        return value
    return ""


def has_images(attachments):
    return any(str(a.get("type", "")).startswith("image/") for a in attachments)


def compatible(attachments):
    images = has_images(attachments)
    return [m for m in REGISTRY.values() if m.IMAGES or not images]


def installed(key):
    return bool(shutil.which(get(key).EXE, path=p.PATH))


def dispatch_candidates(settings, project, attachments):
    pool = [get(item["provider"]) for item in project_pool(settings, project)]
    images = has_images(attachments)
    allowed = [m for m in pool if m.IMAGES or not images]
    ready = [m for m in allowed if installed(m.ID)]
    return ready or allowed


def check_attachments(key, attachments):
    provider = get(key)
    if not provider.IMAGES and has_images(attachments):
        raise p.Invalid(provider.NAME + " 暂不支持图片附件，请选择支持图片的 AI")


def models(key):
    """Cached model choices for one AI; failures degrade to an empty list."""
    provider = get(key)
    now = time.monotonic()
    hit = _model_cache.get(provider.ID)
    if hit and hit[0] > now:
        return list(hit[1])
    try:
        found = provider.models()
    except Exception:
        found = []
        ttl = MODELS_ERROR_TTL
    else:
        ttl = MODELS_TTL if found else MODELS_ERROR_TTL
    out, seen = [], set()
    for item in found if isinstance(found, (list, tuple)) else ():
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        try:
            mid = model(item[0])
        except p.Invalid:
            continue
        if not mid or mid in seen:
            continue
        seen.add(mid)
        label = p.clean(str(item[1]))[:100].strip() or mid
        out.append(dict(id=mid, name=label))
    _model_cache[provider.ID] = (now + ttl, out)
    return list(out)


def catalog():
    return [dict(id=m.ID, name=m.NAME, installed=installed(m.ID),
                 images=m.IMAGES, chatLink=m.CHAT_LINK, models=models(m.ID)) for m in REGISTRY.values()]


def limits(raw):
    if (not isinstance(raw, dict) or not raw.keys() <= REGISTRY.keys()
            or any(type(n) is not int or not 1 <= n <= 4 for n in raw.values())):
        raise p.Invalid("每个 AI 的并行上限为 1 至 4")
    return dict(raw)


def probe(key, model_name=""):
    """Never send a real project, prompt or attachment in a connection test."""
    provider = get(key)
    model_name = model(model_name)
    with tempfile.TemporaryDirectory(prefix="devops-probe-") as tmp:
        root = Path(tmp).resolve()
        p.git(root, "init", "-q", "-b", "main")
        result = p.ask(root, {"request": '只返回 {"text":"OK"}'}, provider=key, model=model_name,
                       instructions="仅测试连接。禁止读取文件、使用工具或修改任何内容。",
                       output=p.schema(text=p.TEXT), read_only=True, timeout=75)
        if result["text"].strip() != "OK":
            raise p.Invalid(provider.NAME + " 未返回约定的测试结果")
    return {"provider": key, "ok": True}


def dispatch(settings, project, job, context, attachments=(), stop=None, timeout=75):
    """Read-only routing decision: pick one execution AI for a new requirement."""
    key, dispatch_model = role(settings, project, "dispatch")
    options = dispatch_candidates(settings, project, attachments)
    ids = [m.ID for m in options]
    if not ids:
        raise p.Invalid("执行池中没有可处理该附件的 AI")
    execute_key, _ = role(settings, project, "execute")
    output = p.schema(provider={"type": "string", "enum": ids}, reason=p.TEXT)
    lines = []
    for item in options:
        images = "支持图片" if item.IMAGES else "不支持图片"
        configured = model_for(settings, project, item.ID) or "CLI 默认"
        limit = pool_limit(settings, project, item.ID)
        lines.append(f"- {item.ID}（{item.NAME}）：可用，{images}，并行上限 {limit} 项，模型 {configured}")
    hint = job.get("dispatchHint", "")
    prompt = (
        "你是工作台的调度 AI。只读检查这条新需求，为它选择最合适的执行 AI。"
        "只能从以下可用候选中选择一个：" + "、".join(ids) + "。\n"
        "考虑需求内容、附件（含图片时只能交给支持图片的 AI）、项目资料、人工建议、各 AI 能力和当前负载。"
        "执行 AI 只能从执行池候选中选择；人工建议仅作参考，已在提交时直选的 AI 不会进入分派。"
        "不要执行需求、读写文件、修改内容或调用工具。"
        "reason 用一句简体中文说明理由，不超过 80 字。\n"
        "候选 AI：\n" + "\n".join(lines) +
        f"\n执行 AI 默认配置：{execute_key}（{get(execute_key).NAME}）"
    )
    data = {"需求": job.get("request", ""),
            "补充": job.get("feedback", []),
            "项目资料": context,
            "附件": [f'{a.get("name", "")}（{a.get("type", "")}）' for a in attachments] or "无",
            "人工建议": get(hint).NAME if hint else "未指定"}
    with tempfile.TemporaryDirectory(prefix="devops-dispatch-") as tmp:
        root = Path(tmp).resolve()
        p.git(root, "init", "-q", "-b", "main")
        answer = p.ask(root, data, read_only=True, output=output, instructions=prompt,
                       provider=key, model=dispatch_model, timeout=timeout, stop=stop, files=())
    chosen = answer["provider"]
    if chosen not in ids:
        raise p.Invalid("调度 AI 返回了不可用的执行 AI")
    reason = p.clean(answer.get("reason", "").strip())[:160]
    return dict(provider=chosen, reason=reason, by=key, byModel=dispatch_model)
