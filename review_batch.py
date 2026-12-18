"""Local Nexus review batches. A batch gets one build and one pinned release.
Each independent checkout remains intact for feedback, split and recovery.
"""
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
import re
import tempfile
import uuid

import integration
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
    require(len(set(ids)) == len(ids) >= 2 and j["id"] in ids)
    rows = [b.jobs.get(key) for key in ids]
    require(all(x and x.get("batch") == batch and x.get("kind") == "nexus" and x.get("project") == "nexus"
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
            or (j["state"] not in READY and not (manual and j["state"] == "review"))
            or j["id"] in b.running or j["id"] in b.purging or j.get("stopRequested")
            or j.get("dependsOn") or j.get("buildGrant") or j.get("buildReview")
            or j.get("accepted") or j.get("releaseSHA") or j.get("betaBuilding")
            or (j.get("separateReview") and not manual) or not j.get("files")
            or not j.get("sha") or not j.get("base") or not j.get("branch")
            or any(x.get("dependsOn") == j["id"] and x["state"] not in ("published","cancelled","archived")
                   for x in b.jobs.values())):
        return False
    try:
        return not any(p.needs_review(name) for name in j["files"])
    except p.Invalid:
        return False


def gather(b, j):
    # A short window when peers are finishing, never a wait for unrelated user input.
    if not (b.sync_remote and b.target and b.synced and not b.warning and not b.problem
            and eligible(b, j) and j["base"] == b.main):
        return False
    # Never hold a second test behind the first, or a second package behind a package.
    peer_stage = {"verify":"coding", "packready":"testing", "staged":"packaging"}[j["state"]]
    if not any(x["kind"] == "nexus" and not x.get("batch") and not x.get("buildGrant")
               and not x.get("dependsOn") and not x.get("separateReview") and not x.get("stopRequested")
               and x["state"] == peer_stage for x in b.jobs.values()):
        return False
    elapsed = (datetime.now().astimezone() - datetime.fromisoformat(j["updated"]).astimezone()).total_seconds()
    return 0 <= elapsed < 20


def auto(b):
    if not b.sync_remote or not b.target or not b.main or b.sync_requested:
        return
    candidates = [j for j in b.jobs.values() if eligible(b, j)]
    if len(candidates) < 2:
        return
    # Leave already-built versions alone while an earlier review is about to advance main.
    if any(j["kind"] == "nexus" and j["state"] in ("review","installing","rollback","rollingback",
                                                   "release","releasing") for j in b.jobs.values()):
        candidates = [j for j in candidates if j["base"] == b.main and j["state"] == "verify"]
    if len(candidates) >= 2:
        start(b, sorted(candidates, key=lambda j: (not j["priority"], j["created"], j["id"])))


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
    start(b, rows, manual=True)
    b.sync_requested = True
    return {"batch": j["batch"]["ids"]}


def cleared():
    return dict(accepted="", batchAccepted="", passed=0, artifact="", checksum="", testedSHA="", runnerStamp=None,
                packageStamp=None, priorBuild=None, reused=[], buildFailure=None, error="", diagnostic="",
                releaseSHA="", releaseDir="", number="", rechecking=False, resume="", stopRequested="")


def start(b, rows, manual=False):
    ids = [x["id"] for x in rows]
    batch = dict(key=uuid.uuid4().hex, ids=ids, manual=manual)
    with transaction(b, rows):
        for x in rows:
            pin = x.get("batchSource") or {k:x.get(k) for k in ("sha","base","generation","version","branch","passed")}
            b._record(x, "verify", "联合验收 · " + "、".join(ids) + " · 等待合并到本地测试版",
                      origin="local" if manual else "auto", operation="batchReview",
                      batch=batch, batchSource=pin, base=b.main, version=b.revision, sha="",
                      separateReview=False, **cleared())


def split(b, j, message, origin="local"):
    rows = members(b, j)
    require(not j.get("releaseSHA") and not j.get("accepted"), "已确认的批次需先核对发布状态")
    with transaction(b, rows):
        for x in rows:
            pin = x["batchSource"]
            b._record(x, "verify", message, origin=origin, operation="splitReview",
                      batch=None, batchSource=None, separateReview=True,
                      sha=pin["sha"], base=pin["base"], version=pin["version"], **cleared())
    b.sync_requested = True


def folder(b, j):
    key = j["batch"]["key"]
    require(re.fullmatch(r"[a-f0-9]{32}", key))
    path = b.home/"tasks"/leader(j)/"batches"/key/"Nexus"
    require(path.resolve() == path.absolute(), "联合构建目录异常")
    return path


def prepare(b, j, stop):
    """Replay only the recorded deltas. No changes to main, source refs or other checkouts."""
    with b.lock:
        rows = members(b, j)
        base = j["base"]
        require(base == b.main, "main 已更新，请重新准备联合验收")
        source = b.source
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
            head, _, _ = p.record_changes(work, base, head, item["id"] + " " + item["title"])
        with b.lock:
            if stop.is_set():
                raise p.Stopped()
            members(b, j)
            require(b.main == base, "main 已更新，请重新准备联合验收")
            # Publish the path and commit together. A leftover directory from a crash
            # must never be taken as a verified result.
            if dest.exists():
                dest.rename(dest.with_name("interrupted-" + uuid.uuid4().hex))
            work.rename(dest)
            b.update(j, "testing", "已合并到联合测试版，正在全量测试 · " + head[:8], sha=head)


def verify(b, j, releasing=False):
    with b.lock:
        rows = members(b, j)
        require(j is rows[0] and all(x["generation"] == x["batchSource"]["generation"] for x in rows))
        if releasing:
            require(j.get("testedSHA") == j["sha"] and j.get("batchAccepted") == j["batch"]["key"],
                    "请先验收本次联合测试版")
    dest = folder(b, j)
    require(j["sha"] and p.head(dest, "HEAD") == j["sha"] and not p.git(dest, "status", "--porcelain"),
            "联合测试版提交已变化，请拆分后重新验证")
