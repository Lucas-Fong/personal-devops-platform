"""Project-local review batches. A batch gets one build and one pinned release.
Each independent checkout remains intact for feedback, split and recovery.
"""
from contextlib import contextmanager
from pathlib import Path
import re
import tempfile
import uuid

import acceptance
import integration
import release
import pipeline as p

READY = ("verify", "packready", "staged")


class Conflict(p.Invalid):
    """A Git conflict in an automatic group can safely be retried separately."""


def require(ok, message="联合验收记录已变化，请刷新工作台"):
    if not ok:
        raise p.Invalid(message)


def leader(j):
    return j["batch"]["ids"][0] if j.get("batch") else j["id"]


def members(b, j):
    batch = j["batch"]
    ids = batch["ids"]
    minimum = 1 if j["kind"] == "nexus" and (batch.get("partial") or batch.get("recheck")) else 2
    require(len(set(ids)) == len(ids) >= minimum and j["id"] in ids)
    rows = [b.jobs.get(key) for key in ids]
    generic = j["kind"] == "dev" and j.get("workflow",{}).get("joint")
    require(generic or (j["kind"] == "nexus" and j["project"] == "nexus"))
    require(all(x and x.get("batch") == batch and x.get("kind") == j["kind"] and x.get("project") == j["project"]
                and (not generic or (x.get("workflow")==j["workflow"] and x.get("destination")==j.get("destination")))
                and all(x.get(k) == j.get(k) for k in ("state", "base", "sha", "accepted", "batchAccepted", "testedSHA",
                                                        "artifact", "checksum", "passed", "releaseSHA", "number"))
                for x in rows))
    return rows


@contextmanager
def transaction(b, rows):
    """No partial batch on process exit or a failed second write. Board lock is held."""
    prior = [dict(x) for x in rows]
    b.db.execute("SAVEPOINT batch_write")
    try:
        yield
        b.db.execute("RELEASE batch_write")
    except BaseException:
        b.db.execute("ROLLBACK TO batch_write")
        b.db.execute("RELEASE batch_write")
        for x, saved in zip(rows, prior):
            x.clear()
            x.update(saved)
        raise


def eligible(b, j, manual=False):
    if (j.get("kind") != "nexus" or j.get("project") != "nexus" or j.get("batch")
            or not j.get("workflow",{}).get("joint",True)
            or (j["state"] not in READY and not (manual and j["state"] == "review"))
            or j["id"] in b.running or j["id"] in b.purging or j.get("stopRequested")
            or integration.dependency_id(j, b.jobs, b.main) or j.get("buildGrant") or j.get("buildReview")
            or j.get("accepted") or j.get("releaseSHA") or j.get("betaBuilding")
            or (j.get("separateReview") and not manual) or not j.get("files")
            or not j.get("sha") or not j.get("base") or not j.get("branch")
            or any(integration.dependency_id(x, b.jobs, b.main) == j["id"] and x["state"] not in ("published","cancelled","archived")
                   for x in b.jobs.values())):
        return False
    try:
        return not any(p.needs_review(name) for name in j["files"])
    except p.Invalid:
        return False


def on_demand(b):
    return bool(b.sync_remote and b.target)


def needs_request(b, j):
    return (on_demand(b) and j.get("kind") == "nexus" and not j.get("batch")
            and not (j.get("sha") and j.get("reviewPin") == j["sha"]))


def parked(b, j):
    """The scheduler or a local selection must first reserve this exact commit."""
    return j["state"] == "packready" and needs_request(b, j)


def plan(b):
    """Build a read-only offer. Recompute it under the same lock on click."""
    if not on_demand(b):
        return None
    hold = ""
    if b.cfg["pause"]:
        hold = "调度已暂停"
    elif b.sync_requested or b.syncing:
        hold = "正在核对 main"
    elif not b.main or not b.synced or b.warning or b.problem:
        hold = "请先同步 main"
    elif b.distribution.busy:
        hold = "等待内测发布完成"
    together, singles = [], []
    for j in sorted(b.jobs.values(), key=lambda x: (not x["priority"], x["created"], x["id"])):
        if j["kind"] != "nexus" or j.get("project") != "nexus" or j["id"] != leader(j):
            continue
        s = j["state"]
        if not parked(b, j):
            if (s in ("review","packaging","staged","installing","rollback","rollingback","release","releasing")
                    or (s in ("inbox","planning","ready","coding","verify","testing","packready")
                        and (j.get("batch") or j.get("reviewPin")))):
                hold = hold or "等待 " + j["id"] + " 本轮验收或发布结束"
            continue
        if (j["id"] in b.running or j["id"] in b.purging or j.get("stopRequested") or b.dependency(j)
                or j.get("buildReview") or j.get("accepted") or j.get("releaseSHA")
                or not j.get("base") or not j.get("passed") or not j.get("sha")
                or j.get("testedSHA") != j["sha"]):
            continue
        pin = {k:j[k] for k in ("id","rev","sha")}
        if eligible(b, j):
            together.append(pin)
        else:
            singles.append([pin])
    return dict(groups=([together] if together else []) + singles, hold=hold,
                automatic=b.cfg.get("autoReview", True))


def reserve_one(b, j, *, automatic):
    b.update(j, "packready", ("自动准备单项验收" if automatic else "已请求本机验收") +
             "，核对最新 main 后按需构建", origin="auto" if automatic else "local",
             operation="autoReview" if automatic else "prepareReview", reviewPin=j["sha"])
    b.sync_requested = True


def schedule_one(b):
    """Reserve just the first ready app. Never approve a release or replace an open review."""
    if not on_demand(b) or not b.cfg.get("autoReview", True):
        return
    offer = plan(b)
    if offer["hold"] or not offer["groups"]:
        return
    ready = (b.jobs[pin["id"]] for group in offer["groups"] for pin in group)
    j = min(ready, key=lambda x: (not x["priority"], x["updated"], x["id"]))
    reserve_one(b, j, automatic=True)


def prepare_review(b, j, data):
    offer = plan(b)
    require(offer and not offer["hold"], (offer or {}).get("hold") or "仅本机 Nexus 支持按需验收")
    pins = data.get("members")
    # A single request never grows into a joint build if more tests finish.
    if data.get("single") is True:
        valid = isinstance(pins, list) and len(pins) == 1 and any(pins[0] in group for group in offer["groups"])
    else:
        valid = pins in offer["groups"]
    require(data.get("main") == b.main and valid and j["id"] == pins[0]["id"],
            "待验收的需求或 main 已变化，请刷新后核对")
    rows = [b.jobs[pin["id"]] for pin in pins]
    if len(rows) == 1:
        reserve_one(b, j, automatic=False)
    else:
        start(b, rows, requested=True)
        b.sync_requested = True
    b.wake.set()
    return {"members":[x["id"] for x in rows]}


def request(b, j, data):
    require(b.target and b.sync_remote and b.synced and not b.warning and not b.problem
            and b.main and data.get("main") == b.main and not b.sync_requested and not b.syncing,
            "请先核对最新 main")
    pins = data.get("members")
    require(isinstance(pins, list) and 2 <= len(pins) <= len(b.jobs))
    rows = []
    for pin in pins:
        require(isinstance(pin, dict) and isinstance(pin.get("id"), str))
        item = b.jobs.get(pin["id"])
        require(item and item["rev"] == pin.get("rev") and eligible(b, item, True),
                "仅可合并已提交、无前置依赖且未验收的独立需求")
        if item["state"] == "review":
            require(item is j and item["sha"] == b.local.get("sha") and item.get("checksum")
                    and item["checksum"] == b.local.get("hash"))
        rows.append(item)
    require(rows[0] is j and len(set(x["id"] for x in rows)) == len(rows))
    require(j["state"] == "review" and all(x["state"] == "staged" for x in rows[1:]),
            "新需求请先完成独立测试，再从功能验收准备本机版本")
    start(b, rows, manual=True)
    b.sync_requested = True
    return {"batch": j["batch"]["ids"]}


def cleared():
    return dict(reviewPin="", accepted="", batchAccepted="", passed=0, artifact="", checksum="", testedSHA="", runnerStamp=None,
                packageStamp=None, priorBuild=None, reused=[], buildFailure=None, error="", diagnostic="",
                releaseSHA="", releaseDir="", number="", rechecking=False, resume="", stopRequested="")


def start(b, rows, manual=False, requested=False):
    ids = [x["id"] for x in rows]
    batch = dict(key=uuid.uuid4().hex, ids=ids, manual=manual)
    # A retained subset may have just one member. Keep the subset on a main update.
    old = rows[0].get("batch") or {}
    if old.get("recheck") and old["ids"] == ids:
        batch["recheck"] = old["recheck"]
    generic = rows[0]["kind"] == "dev"
    with transaction(b, rows):
        for x in rows:
            pin = x.get("batchSource") or {k:x.get(k) for k in ("sha","base","generation","version","branch","passed","testedSHA","runnerStamp","regressionCount")}
            b._record(x, "verify", "联合验收 · " + "、".join(ids) + " · 等待合并到本地测试版",
                      origin="local" if manual or requested else "auto", operation="prepareReview" if requested else "batchReview",
                      batch=batch, batchSource=pin, base=x["base"] if generic else b.main,
                      version="" if generic else b.revision, sha="",
                      separateReview=False, **cleared())


def split(b, j, message, origin="local", *, stale=False):
    rows = members(b, j)
    if stale:
        require(j["batch"].get("partial") and j["state"] == "accepted" and b.main
                and b.main not in (j["base"], j.get("releaseSHA")) and b.synced
                and not b.sync_requested and not b.syncing, "请先同步 main，核对本批次的发布状态")
    else:
        require(not j.get("releaseSHA") and not j.get("accepted"), "已确认的批次需先核对发布状态")
    with transaction(b, rows):
        for x in rows:
            pin = x["batchSource"]
            fields = cleared()
            tested = x["kind"]=="nexus" and pin.get("passed") and pin.get("testedSHA") == pin["sha"]
            if tested:
                fields.update(passed=pin["passed"], testedSHA=pin["sha"], runnerStamp=pin.get("runnerStamp"),
                              regressionCount=pin.get("regressionCount",0))
            b._record(x, "packready" if tested else "verify", message, origin=origin, operation="splitReview",
                      batch=None, batchSource=None, separateReview=not stale,
                      sha=pin["sha"], base=pin["base"], version=pin["version"], **fields)
    if j["kind"] == "nexus":
        b.sync_requested = True


def folder(b, j):
    key = j["batch"]["key"]
    require(re.fullmatch(r"[a-f0-9]{32}", key))
    path = b.home/"tasks"/leader(j)/"batches"/key/("Nexus" if j["kind"]=="nexus" else "output")
    require(path.resolve() == path.absolute(), "联合构建目录异常")
    return path


def prepare(b, j, stop):
    """Replay only the recorded deltas. No changes to main, source refs or other checkouts."""
    with b.lock:
        rows = members(b, j)
        base = j["base"]
        generic = j["kind"] == "dev"
        require(generic or base == b.main, "main 已更新，请重新准备联合验收")
        source = b.work(j) if generic else b.source
    dest = folder(b, j)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        work = Path(tmp)/"Nexus"
        p.snapshot(source, work, base, "codex/review-" + j["batch"]["key"], stop)
        head = base
        for item in rows:
            pin = item["batchSource"]
            original = dict(item, **pin, batch=None)
            src = b.work(original)
            b.check_work(original)
            require(p.head(src, "HEAD") == pin["sha"] and not p.git(src, "status", "--porcelain"),
                    item["id"] + " 的原分支有新改动，请单独核对")
            p.git(src, "merge-base", "--is-ancestor", pin["base"], pin["sha"])
            conflicts, applied = integration.transplant(work, head, dict(pin, work=str(src)), stop, False)
            if conflicts or not applied:
                raise Conflict("联合验收有冲突 · " + "、".join(conflicts)[:500])
            head, _, _ = p.record_changes(work, base, head, item["id"] + " " + item["title"],generic=generic)
        with b.lock:
            if stop.is_set():
                raise p.Stopped()
            members(b, j)
            require(generic or b.main == base, "main 已更新，请重新准备联合验收")
            # Publish the path and commit together. A leftover directory from a crash
            # must never be taken as a verified result.
            if dest.exists():
                dest.rename(dest.with_name("interrupted-" + uuid.uuid4().hex))
            work.rename(dest)
            b.update(j, "testing", ("已合并到联合验收副本 · " if generic else "已合并到联合测试版，正在全量测试 · ") + head[:8], sha=head)


def verify(b, j, releasing=False):
    with b.lock:
        rows = members(b, j)
        require(j is rows[0] and all(x["generation"] == x["batchSource"]["generation"] for x in rows))
        if releasing:
            require(j.get("batchAccepted") == j["batch"]["key"], "请先验收本次联合测试版")
            receipt = j["batch"].get("partial")
            if receipt:
                require(j["kind"] == "nexus" and receipt["candidate"] == j["sha"] == j["accepted"]
                        and receipt["base"] == j["base"] and receipt["number"] == j["number"]
                        and receipt["selected"] == [[x["id"], x["batchSource"]["sha"]] for x in rows]
                        and all(not b.dependency(x) for x in rows), "部分验收的范围、依赖或版本已变化")
            else:
                require(j.get("testedSHA") == j["sha"], "请先验收本次联合测试版")
    dest = folder(b, j)
    require(j["sha"] and p.head(dest, "HEAD") == j["sha"] and not p.git(dest, "status", "--porcelain"),
            "联合测试版提交已变化，请拆分后重新验证")


def _selection(b, data, *, committing=False):
    """Validate the exact on-screen decision. Caller holds the board lock."""
    job = b.jobs.get(data.get("id"))
    require(on_demand(b) and job and job["kind"] == "nexus" and job["state"] == "review"
            and job.get("batch") and job["batch"]["key"] == data.get("batchKey")
            and job["rev"] == data.get("rev") and not job["batch"].get("partial"))
    rows = members(b, job)
    lead = rows[0]
    require(not b.problem and b.synced and not b.warning and not b.syncing and not b.sync_requested
            and b.main and b.main == data.get("main") == job["base"], "main 已变化或正在同步，请刷新后核对")
    require(all(not (x.get("stopRequested") or x.get("accepted") or x.get("releaseSHA")
                        or x["id"] in b.running or x["id"] in b.purging or x["id"] in b.committing)
                and x.get("batchSource", {}).get("sha") and x["generation"] == x["batchSource"]["generation"]
                for x in rows), "本批次正在处理或原提交已变更")
    require(data.get("members") == [[x["id"],x["rev"],x["batchSource"]["sha"]] for x in rows],
            "需求或验收提交已变化，请重新核对所选项")
    feedback = data.get("returns")
    require(isinstance(feedback, dict) and 0 < len(feedback) < len(rows)
            and set(feedback) <= set(job["batch"]["ids"])
            and all(isinstance(text,str) and 0 < len(text.strip()) <= 8000 for text in feedback.values()),
            "请保留至少一个通过项，并逐项填写打回原因")
    keep = [x for x in rows if x["id"] not in feedback]
    recheck = any(acceptance.runtime_kind(x) for x in keep)
    rejected = [x["id"] for x in rows if x["id"] in feedback]
    for x in keep:
        parent = b.dependency(x)
        if parent:
            raise p.Invalid(x["id"] + " 依赖 " + parent["id"] + "，请先处理前置需求，未提交本次验收")
    number = release.next_version(b.revision)
    confirm = ("重新实测 " + job["sha"] + " · 保留 " if recheck else
               "合并 main " + job["sha"] + " v" + number + " · 通过 ")
    confirm += "、".join(x["id"] for x in keep)
    require(number and data.get("confirm") == confirm + " · 打回 " + "、".join(rejected),
            "保留项需要重新实测，请刷新后确认重新安装" if recheck else "请在本机确认通过项、打回项和版本号")
    require(lead["passed"] and lead["sha"] == lead.get("testedSHA") == b.local.get("sha")
            and b.local.get("job") == lead["id"] and lead.get("checksum") == b.local.get("hash")
            and lead.get("artifact") and Path(lead["artifact"]).is_dir() and lead.get("checksum")
            and (not committing or p.verify(b.target) == lead["checksum"]), "本机安装版或验收记录已变化，请重新核对")
    if committing:
        verify(b, lead)
    return rows, keep, rejected, number, recheck


def _selected_tree(src, dest, base, reviewed, ids, approved, key):
    # Every normal Nexus review batch records one ordered commit per member.
    # Replay differences from the signed-off batch, never mutable developer branches.
    history = p.git(src, "rev-list", "--reverse", "--parents", base + ".." + reviewed).splitlines()
    require(len(history) == len(ids), "无法核对联合验收的提交顺序")
    p.snapshot(src, dest, base, "codex/partial-" + key)
    previous = head = base
    for ident, line in zip(ids, history):
        commit, *parents = line.split()
        title = p.git(src, "show", "-s", "--format=%s", commit)
        require(parents == [previous] and (title == ident or title.startswith(ident + " ")),
                "联合提交与需求编号不符，未发布")
        if ident in approved:
            delta = dict(work=str(src), base=previous, sha=commit)
            conflicts, applied = integration.transplant(dest, head, delta, None, False)
            require(applied and not conflicts, ident + " 与打回项存在冲突，未提交验收 · " + "、".join(conflicts)[:400])
            head, _, _ = p.record_changes(dest, base, head, title)
        previous = commit
    require(previous == reviewed and head != base and head != reviewed, "未能独立提取所选需求")
    return head


def accept_part(b, data):
    """Prepare an isolated subset without holding the scheduler lock, then commit both decisions together."""
    with b.lock:
        rows, keep, rejected, number, recheck = _selection(b, data)
        lead = rows[0]
        base, reviewed = lead["base"], lead["sha"]
        src = folder(b, lead)
        ids = [x["id"] for x in rows]
        approved = [x["id"] for x in keep]
        key = uuid.uuid4().hex
        batch = dict(key=key, ids=approved, manual=True)
        dest = folder(b, dict(keep[0], batch=batch))
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as td:
        work = Path(td)/"Nexus"
        head = _selected_tree(src, work, base, reviewed, ids, approved, key)
        with b.lock:
            rows, keep, rejected, number, recheck = _selection(b, data, committing=True)
            # Dropped requirements can contain tests of their own. Compare against
            # the independently tested survivors, not the former mixed bundle.
            floor = max((x["batchSource"].get("passed") or 0 for x in keep), default=0) or rows[0]["passed"]
            if recheck:
                # A new tree needs its own installation, evidence and local consent.
                # Use the regular review path, never the pre-approved release path.
                batch["recheck"] = dict(reviewed=reviewed, rejected=rejected)
            else:
                batch["partial"] = dict(reviewed=reviewed, originalKey=data["batchKey"], rejected=rejected,
                                        selected=[[x["id"],x["batchSource"]["sha"]] for x in keep],
                                        base=base, candidate=head, number=number, minimum=floor)
            work.rename(dest)
            try:
                with transaction(b, rows):
                    for x in rows:
                        fields = cleared()
                        if x["id"] in rejected:
                            pin = x["batchSource"]
                            reason = data["returns"][x["id"]].strip()
                            fields.update(acceptance.returned(x))
                            fields.update(batch=None, batchSource=None, sha=pin["sha"], base=pin["base"],
                                          version=pin["version"], separateReview=False, question="", fixes=0,
                                          fixStages=[], manualRepair=False, feedback=x["feedback"] + [reason],
                                          context=b.context(x["project"]))
                            b._record(x, "ready", "部分验收 · 已打回修改 · " + reason[:300],
                                      origin="local", operation="partialAccept", **fields)
                        elif recheck:
                            b._record(x, "verify", "已移除 " + "、".join(rejected) + "，重新测试并安装后请实测验收",
                                      origin="local", operation="partialRecheck", batch=batch, sha=head,
                                      installedAt=0, regressionCount=0, reviewToken=None, **fields)
                        else:
                            fields.update(batch=batch, sha=head, accepted=head, number=number, batchAccepted=key)
                            b._record(x, "release", "部分验收 · " + "、".join(approved) + " 复测后合并 main · 打回 " +
                                      "、".join(rejected) + " · v" + number,
                                      origin="local", operation="partialAccept", **fields)
            except BaseException:
                dest.rename(work)
                raise
            if recheck:
                b.sync_requested = True
                b.wake.set()
                return dict(retained=approved, rejected=rejected)
    return dict(approved=approved, rejected=rejected)
