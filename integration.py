"""Nexus dependency hints and three-way migration of pinned, independently reviewed changes."""
from pathlib import Path
import re
import tempfile

import pipeline as p

PLAN = p.schema(**p.PLAN["properties"], touches=p.LIST)
PLAN_HINT = ("只读查找本次可能修改的具体源码文件，touches 填写最多 16 个仓库相对路径，"
             "优先填写对应功能的 Swift 文件。不要填目录、通配符、通用文档或没有把握的文件。")
CANDIDATE = {"verify", "testing", "packready", "packaging", "staged", "installing", "review", "accepted", "release", "releasing"}
SUBJECTS = ("速记", "会议纪要", "网页收藏", "粘贴", "抖音", "图床", "日历", "日程", "Obsidian", "Flomo")
LEGACY = "无法直接沿用旧改动。可补充处理要求，或选择基于最新 main 重做。"


def paths(job):
    names = job.get("files") if job.get("sha") else job.get("touches")
    if job.get("kind") == "dev":
        return {s for s in (names or [])[:100] if s and not s.startswith(("/", ".")) and
                not set("*?[]") & set(s) and ".." not in Path(s).parts and s not in ("README.md","AGENTS.md")}
    return {s for s in (names or [])[:100] if s.startswith("Sources/") and s.endswith(".swift")}


def subjects(job):
    text = " ".join([job.get("request", ""), job.get("title", ""), *job.get("steps", [])]).casefold()
    return {s for s in SUBJECTS if s.casefold() in text}


def related(job, other):
    a, b = paths(job), paths(other)
    common = a & b
    if job.get("kind") == "dev":
        return sorted(common)[:4]
    features = subjects(job) & subjects(other)
    # The shared window controller alone is not evidence of a dependency.
    common.discard("Sources/NotchUsage/PopupWorkspaceSettingsWindowController.swift")
    if common:
        return sorted(Path(s).name for s in common)[:4]
    return sorted(features)[:3] if not a or not b else []


def dependency_id(job, jobs, main):
    """An exact unpublished base is a dependency even if an old record lost its link."""
    key = job.get("dependsOn")
    if key or job.get("kind") != "nexus" or job["state"] in ("published", "archived", "cancelled"):
        return key or ""
    base = (job.get("batchSource") or job).get("base")
    if not base or base == main:
        return ""
    for other in jobs.values():
        if (other["id"] != job["id"] and other.get("kind") == "nexus"
                and other["project"] == job["project"] and other["state"] != "published"
                and base in (other.get("sha"), (other.get("batchSource") or {}).get("sha"))):
            return other["id"]
    return ""


def predecessor(job, jobs):
    """Choose a previously planned, overlapping task. Prefer the end of an existing chain."""
    matches = {}
    # A reference alone can be a comparison. Only an explicit prerequisite takes
    # precedence over predicted file overlap.
    named = set()
    if job.get("kind", "nexus") == "nexus":
        named = set(re.findall(r"(?:^|[，。；、\s])(?:依赖|基于|接着|接续)\s*(N-\d+)(?!\d)",
                               job.get("request", "").upper()))
    for other in jobs.values():
        if (other["id"] == job["id"] or other["kind"] != job.get("kind","nexus") or other["project"] != job["project"]
                or (other["kind"] == "dev" and (other.get("workflow") != job.get("workflow")
                    or other.get("destination") != job.get("destination")))
                or other.get("batch")
                or other["state"] not in CANDIDATE | {"ready", "coding"}):
            continue
        overlap = related(job, other)
        if other["id"] in named and not cycle(job["id"], other["id"], jobs):
            matches[other["id"]] = ["需求中指定的前置任务"]
        elif overlap and not cycle(job["id"], other["id"], jobs):
            matches[other["id"]] = overlap
    if not matches:
        return "", []
    if named.intersection(matches):
        matches = {k:v for k,v in matches.items() if k in named}
    parents = {jobs[k].get("dependsOn") for k in matches}
    chosen = max(matches.keys() - parents, key=lambda k: (jobs[k]["created"], k))
    return chosen, matches[chosen]


def cycle(child, parent, jobs):
    visited = {child}
    while parent:
        if parent in visited or parent not in jobs:
            return True
        visited.add(parent)
        parent = jobs[parent].get("dependsOn")
    return False


def previous(board, job):
    """Recover an old dropped carry only from its own verified generation and recorded revisions."""
    if job.get("question") != LEGACY or job["generation"] < 2 or job["sha"]:
        raise p.Invalid("没有可恢复的旧迁移记录")
    prior = dict(job, generation=job["generation"]-1)
    work = board.work(prior)
    events = job["events"]
    idx = max((i for i, e in enumerate(events) if e.get("operation") == "rebase"), default=-1)
    marks = [e["msg"] for e in events[:idx] if e["state"] == "planning" and "准备独立需求分支 · " in e["msg"]]
    pins = [e["msg"] for e in events[:idx] if e["state"] == "verify" and " · " in e["msg"]]
    if idx < 0 or not marks or not pins:
        raise p.Invalid("历史记录不完整，请核对原提交")
    def pin(message):
        value = message.rsplit(" · ", 1)[-1]
        if not re.fullmatch("[a-f0-9]{8}", value):
            raise p.Invalid("历史提交格式异常")
        return p.head(work, value)
    sha, base = pin(pins[-1]), pin(marks[-1])
    if board.linked:
        p.check_link(board.repo, work, board.branch(prior), sha)
    if p.head(work, "HEAD") != sha or p.git(work, "status", "--porcelain"):
        raise p.Invalid("旧分支已变更，保留现场供核对")
    p.git(work, "merge-base", "--is-ancestor", base, sha)
    return dict(work=str(work), sha=sha, base=base)


def transplant(work, base, old, stop, resolve, *, platform=False):
    """Use a synthetic tree, never merge the old branch history or alter the old checkout."""
    if p.head(work, "HEAD") != base or p.git(work, "status", "--porcelain"):
        raise p.Invalid("迁移目录已有改动，已保留现场，未覆盖文件")
    src = Path(old["work"])
    if not all(re.fullmatch("[a-f0-9]{40}", s) for s in (base, old["base"], old["sha"])):
        raise p.Invalid("迁移提交格式异常")
    # Isolated demo snapshots may not share an object store.
    objects = p.git(src, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    env = dict(p.ENV, GIT_ALTERNATE_OBJECT_DIRECTORIES=objects)
    output = p.git(work, "-c", "merge.conflictStyle=diff3", "merge-tree", "--write-tree",
                   "--no-messages", "--name-only", "-z", "--merge-base="+old["base"],
                   base, old["sha"], env=env, stop=stop, ok_codes=(0, 1))
    tree, *conflicts = output.rstrip("\0").split("\0")
    if not re.fullmatch("[a-f0-9]{40}", tree) or "\ufffd" in output or len(output) > 100000:
        raise p.Invalid("未取得完整的三方合并结果")
    if tree == p.git(work, "rev-parse", base + "^{tree}"):
        raise p.Invalid("基线已包含原改动，未创建重复提交，请核对需求")
    if conflicts:
        # Only textual conflicts with all sides visible can enter unattended repair.
        text_types = (".swift", ".md", ".txt", ".strings")
        if platform:
            text_types += (".py", ".js", ".css", ".html", ".json", ".ts")
        for name in conflicts:
            if not resolve or not name.isprintable() or not (name.endswith(text_types) or (platform and name=="devops")):
                return conflicts, False
            entry = p.git(work,"--literal-pathspecs","ls-tree",tree,"--",name,env=env)
            if not entry.startswith(("100644 blob ","100755 blob ")):
                return conflicts, False
            if int(p.git(work,"cat-file","-s",tree+":"+name,env=env))>3_000_000:
                return conflicts, False
            data = p.git(work, "show", tree+":"+name, env=env)
            if "\0" in data or "\ufffd" in data:
                return conflicts,False
            if not all(re.search("^"+marker, data, re.M) for marker in ("<<<<<<< ", "=======$", ">>>>>>> ")):
                return conflicts, False
    with tempfile.TemporaryDirectory(dir=work.parent) as td:
        delta = Path(td)/"merge.patch"
        with delta.open("wb") as out:
            p.git(work, "diff", "--no-ext-diff", "--no-textconv", "--binary", "--full-index",
                  base, tree, env=env, dest=out, stop=stop)
        p.git(work, "apply", "--check", "--index", str(delta), stop=stop)
        p.git(work, "apply", "--index", str(delta))
    if p.git(work, "write-tree") != tree:
        raise p.Invalid("工作目录与合并结果不一致，已停止")
    return conflicts, True


def check_resolution(work, conflicts):
    for name in conflicts:
        file = work / name
        if file.is_symlink() or not file.is_file() or file.stat().st_size > 3_000_000:
            raise p.Invalid("合并后的文件缺失或异常 · " + name)
        if re.search(rb"^(?:<{7}|>{7}|\|{7}|={7})(?: |$)", file.read_bytes(), re.M):
            raise p.Invalid("仍有未解决的合并标记 · " + name)
