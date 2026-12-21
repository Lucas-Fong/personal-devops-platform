"""Persistent job state and bounded local scheduling."""
import copy
from contextlib import nullcontext
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
from datetime import datetime

import pipeline as p
import acceptance
import beta_release
import attachments
import release
import runner_cache
import integration
import review_batch as batches
import installer
import purge
import projects as profiles
import project_setup as setup
import workflow
import providers
import history
import merge_queue as lane

AI = ("planning", "coding")
LIMITS = {"limit": 2, "testLimit": 2, "packLimit": 2}
BUILD_LIMIT = 4
MIN_FREE = 1.5 * 2**30
BUILD = ("testing", "packaging", "releasing", "installing", "rollingback")
ACTIVE = AI + BUILD
QUEUE = ("inbox", "ready", "verify", "packready", "release", "staged", "rollback")
RETRY = dict(zip(ACTIVE, ("inbox", "ready", "verify", "verify", "accepted", "staged", "rollback")))
STOPS = {"pause": "paused", "shelve": "shelved", "cancel": "cancelled"}
STOP_LABEL = {"paused": "暂停", "shelved": "搁置", "cancelled": "取消"}
STOPPABLE = ACTIVE + QUEUE + ("todo", "doing", "waiting", "error", "review", "accepted")
INACTIVE = ("paused", "shelved", "cancelled", "archived")


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def require(test, msg="任务已变化，请刷新后重试"):
    if not test:
        raise p.Invalid(msg)


def repair_info(j):
    """Read-only projection, including errors saved before per-stage repairs existed."""
    if (j["kind"] != "nexus" or j.get("batch") or j["state"] != "error" or j.get("resume") != "verify"
            or not j.get("sha") or j.get("stopRequested")):
        return None
    kind = p.build_error_kind(j.get("error", ""))
    if not kind:
        return None
    current = j.get("buildFailure")
    if current and current["sha"] == j["sha"] and current["kind"] == kind:
        return current
    # Only count matching old failures since the latest code change. Archive/restore
    # and manual retries do not produce a new commit.
    stage, attempts = None, []
    for event in j["events"]:
        if event["state"] in ("planning", "coding") or (
                event["state"] == "verify" and j["sha"][:8] in event["msg"]):
            stage, attempts = None, []
        elif event["state"] in ("testing", "packaging"):
            stage = event["state"]
        elif event["state"] == "error" and event["msg"].startswith("需要处理 · "):
            attempts.append((stage, p.build_error_kind(event["msg"])))
    stage = stage or ("packaging" if j.get("passed") else "testing")
    return dict(stage=stage, kind=kind, sha=j["sha"], count=max(1, attempts.count((stage, kind))))


def used_repairs(j):
    # The old single allowance was normally spent during testing.
    return j.get("fixStages", ["testing"] if j.get("fixes") else [])


def repair_context(j, issue, error):
    stage = "Release 打包" if issue["stage"] == "packaging" else "自动测试"
    header = f'{stage}失败 · 需求提交 {j["sha"][:12]} · 基线 {j["base"][:12]}'
    if issue["stage"] == "packaging":
        header += f' · 此前已通过 {j["passed"]} 项测试'
    if issue["kind"] == "crash":
        header += ("\nSwift 编译器崩溃。对照基线检查本次改动与编译器符号，优先用等价写法绕开触发点。"
                   "如涉及 SwiftUI 回调类型转换，检查直接传方法的 Binding 等，考虑改用显式闭包。"
                   "缺乏依据时说明疑点，不要更改构建参数或削弱测试。")
    return header + "\n" + error


class Board:
    def __init__(self, home=p.DATA, repo=p.REPO, sync_remote=False):
        self.home, self.repo = home, repo
        self.platform_root = Path(os.getenv("NEXUS_DEVOPS_PLATFORM", str(p.PROJECT))).resolve()
        self.main_checks = {}
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.running = {}
        self.test_progress = {}
        self.committing = set()
        self.chat_sync = {}
        self.dispatching = {}
        self.probes = set()
        self.probe_results = {}
        self.chat_retry = {}
        self.purging = set()
        self.delete_previews = {}
        self.db = sqlite3.connect(home / "queue.sqlite", check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.execute("CREATE TABLE IF NOT EXISTS records (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS deleted (id TEXT PRIMARY KEY, page_hash TEXT)")
        self.deleted = dict(self.db.execute("SELECT id,page_hash FROM deleted"))
        records = {key: json.loads(val) for key, val in self.db.execute("SELECT id,body FROM records")}
        self.cfg = {**LIMITS, "pause": False, **records.pop("settings", {})}
        self.setup = records.pop("onboarding", {"defaults":setup.DEFAULTS, "templates":[]})
        self.setup_lock = threading.Lock()
        self.local = records.pop("installed", {})
        self.distribution = beta_release.Channel(self, records.pop("betaRelease", {}))
        self.target = installer.TARGET if home == p.DATA else None
        self.linked = home == p.DATA
        self.tree_lock = threading.Lock()
        self.db.execute("CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
        self.projects = {k: json.loads(v) for k, v in self.db.execute("SELECT id,body FROM projects")}
        self.projects.setdefault("nexus", dict(id="nexus", kind="nexus", name="Nexus", repo=str(repo),
                                               background="", config=""))
        self.notion = None
        self.jobs = records
        for j in records.values():
            j.setdefault("project", "nexus")
            j.setdefault("kind", "nexus")
        self.main = ""
        self.revision = ""
        self.problem = ""
        self.sync_remote = sync_remote
        self.sync_requested = sync_remote
        self.syncing = False
        self.synced = ""
        self.warning = ""
        self.source = repo
        for j in self.jobs.values():
            if batches.leader(j) != j["id"]:
                continue
            if j.get("betaBuilding"):
                self.update(j, j["state"], "本地内测打包中断，未自动重试",
                            betaBuilding=False, betaError="打包中断，请先核对本地安装包目录")
            if (lane.platform(self,j) and j["state"]=="release" and not j.get("stopRequested")
                    and j.get("localTicket") and j["localTicket"]==j.get("sha")==j.get("accepted")
                    and j.get("approval")==workflow.confirmation(j)):
                continue
            if lane.platform(self,j) and j["state"]=="releasing":
                self.update(j,"review","本地合并中断，保留候选，请核对后重试",accepted="",approval="",localTicket="",
                            error="请先检查本地 main 的合并结果",stopRequested="")
            elif j["kind"]=="dev" and j["state"] in ("release","releasing"):
                self.update(j,"review","上次发布中断，请核对远端后重新验收",accepted="",approval="",stopRequested="",
                            error="上次发布中断，未自动重推")
            elif j.get("stopRequested"):
                self.finish_stop(j, j["stopRequested"])
            elif j["state"] in ACTIVE:
                resume = RETRY[j["state"]]
                self.update(j, "paused" if resume != "accepted" else "accepted",
                            "服务中断。检查现场后手动继续，未自动重放操作",
                            resume="review" if resume == "rollback" else resume)
        self.refresh()

    def refresh(self, fetch=False):
        try:
            cache = self.home/"mirror.git"
            source = cache if self.sync_remote and (cache/"HEAD").exists() else self.repo
            sha = ""
            if fetch and self.sync_remote:
                try:
                    source, sha = release.sync_main(self.home, self.repo)
                    self.warning = ""
                    self.synced = now()
                except Exception:
                    self.warning = "未能同步 GitHub，暂用最近可用的 main。推送前将重新核对远端。"
                    if self.synced:
                        source, sha = self.source, self.main
            if not sha:
                try:
                    sha = p.head(source)
                except p.Invalid:
                    if source == self.repo:
                        raise
                    source = self.repo
                    sha = p.head(source)
            # A successfully published SHA may be ahead of the user's locally checked out main.
            with self.lock:
                for j in sorted(self.jobs.values(), key=lambda x: x["updated"]):
                    if j["state"] == "published" and j["base"] == sha:
                        source, sha = Path(j["releaseDir"]), j["releaseSHA"]
            version = p.version(source, sha)[0]
            with self.lock:
                self.main, self.revision, self.problem, self.source = sha, version, "", source
                if fetch:
                    self.migrate_outdated()
        except Exception as exc:
            with self.lock:
                self.problem = str(exc)[:500]

    def save(self, key, data):
        self.db.execute("INSERT OR REPLACE INTO records VALUES(?,?)", (key, json.dumps(data, ensure_ascii=False)))
        self.wake.set()

    def update(self, job, state, message, *, origin="auto", operation=None, **changes):
        with self.lock:
            if not job.get("batch") or operation == "linkJob":
                return self._record(job, state, message, origin=origin, operation=operation, **changes)
            rows = batches.members(self, job)
            with batches.transaction(self, rows):
                for item in rows:
                    self._record(item, state, message, origin=origin, operation=operation, **changes)

    def _record(self, job, state, message, *, origin="auto", operation=None, **changes):
        with self.lock:
            new = {**job, **changes, "state": state, "updated": now(), "rev": job["rev"]+1}
            if acceptance.software(new):
                if state=="review" and (job["state"]!="review" or new["sha"]!=job.get("sha")):
                    new.update(reviewToken=uuid.uuid4().hex, runtimeProof=None)
                if state in ("ready","inbox","verify","staged") or new.get("sha")!=job.get("sha"):
                    new["runtimeProof"]=None
                if operation in ("accept","partialAccept") and state in ("accepted","release","done"):
                    new["returnCount"]=0
            # A job that already moved into execution no longer waits for routing.
            if new.get("dispatchPending") and state in (
                    "planning","coding","verify","testing","packready","packaging","staged",
                    "review","accepted","release","published","done"):
                new["dispatchPending"] = False
            if state=="release" and operation in ("partialAccept","release"):
                new["mergeOrder"]=lane.next_order(self)
            if operation in ("feedback","switchModel","switchProvider","archive","cancel","shelve","pause"):
                new.update(carryApproval="",localTicket="",mergeTested="")
            if new.get("sha") != job.get("sha") and ("beta" in job or "betaError" in job):
                new.update(beta=None, betaError="")
            event = dict(at=new["updated"], state=state, msg=message[:1800], origin=origin)
            if operation:
                event.update(operation=operation, fromState=job.get("state", ""))
            new["events"] = (job["events"] + [event])[-160:]
            if state != job.get("state") and new.get("link", {}).get("warning"):
                new["link"] = dict(new["link"], warning="")
            # Journal key non-model results in the same transaction as their queue state.
            if (new.get("conversation") and hasattr(providers.for_job(new), "receipt")
                    and state != job.get("state") and
                    state in ("review", "accepted", "published", "done", "error", "rollback", "release")):
                details = [new["updated"], message]
                if new.get("sha"):
                    details.append("需求提交 " + new["sha"][:12])
                if new.get("passed"):
                    details.append(f'{new["passed"]} 项自动测试通过')
                if state == "review":
                    details.append("等待人工验收。")
                    if new.get("checks"):
                        details.append("验收步骤\n" + "\n".join(new["checks"]))
                if new.get("error"):
                    details.append(new["error"][:600])
                note = dict(mark=f'【{new["id"]} · 工作台记录 {new["rev"]}】',
                            text=p.clean("\n".join(details)), generation=new["generation"])
                new["chatPending"] = [*job.get("chatPending", []), note]
            self.save(job["id"], new)
            job.update(new)

    def save_project(self, project):
        self.db.execute("INSERT OR REPLACE INTO projects VALUES(?,?)",
                        (project["id"], json.dumps(project, ensure_ascii=False)))
        self.projects[project["id"]] = project

    def project_change(self, data):
        name, kind, repo, bg, cfg = (str(data.get(k, "")).strip()
                                     for k in ("name", "kind", "repo", "background", "config"))
        key = data.get("project")
        if key:
            require(key in self.projects, "项目不存在")
            project = self.projects[key]
            require(len(bg) <= 6000 and len(cfg) <= 3000, "项目资料过长")
            updated = dict(project, background=bg if "background" in data else project.get("background",""),
                           config=cfg if "config" in data else project.get("config",""))
            if project["kind"] != "manual":
                if "executePool" in data:
                    if data["executePool"] is None:
                        for name in ("executePool", "provider", "executeModel"):
                            updated.pop(name, None)
                    else:
                        updated["executePool"] = providers.project_pool_input(
                            data["executePool"], providers.global_pool(self.cfg))
                        updated.pop("provider", None)
                        updated.pop("executeModel", None)
                elif "provider" in data or "executeModel" in data:
                    if "provider" in data:
                        updated["provider"] = providers.choice(data["provider"], inherit=True)
                    if "executeModel" in data:
                        updated["executeModel"] = providers.model(data["executeModel"])
                    updated.pop("executePool", None)
                if "dispatchProvider" in data:
                    updated["dispatchProvider"] = providers.choice(data["dispatchProvider"], inherit=True)
                if "dispatchModel" in data:
                    updated["dispatchModel"] = providers.model(data["dispatchModel"])
            if "prefs" in data and project["kind"] in setup.TEMPLATES:
                prefs = setup.preferences(project["kind"],data["prefs"])
                updated.update(prefs=prefs, config=setup.format_prefs(prefs), inherit=data.get("inherit") is not False)
            if "options" in data:
                opts = setup.settings(project["kind"],data["options"])
                require(project.get("rootId") or opts.get("delivery","manual")=="manual", "旧项目没有绑定交付目录")
                if workflow.uses_remote(opts):
                    require(self.linked and project.get("github"),"请先在本机连接 GitHub 仓库，演练环境不推送")
                    workflow.destination(self,dict(project=key,kind=project["kind"],destination=project["github"]))
                if project["kind"]=="dev" and workflow.enabled(opts):
                    require(project.get("rootId"),"请先绑定软件开发目录")
                updated["options"] = opts
            self.save_project(updated)
            if self.notion and updated.get("options") != project.get("options"):
                self.notion.reschedule(key)
            return {"id": key}
        require(not self.linked, "请刷新工作台，并在新建项目时绑定本地目录")
        require(not any(x["name"].casefold() == name.casefold() for x in self.projects.values()),
                "项目名已存在，请使用不同名称")
        project = profiles.profile(name, kind, repo, bg, cfg)
        if kind != "manual":
            if data.get("executePool") is not None:
                project["executePool"] = providers.project_pool_input(
                    data["executePool"], providers.global_pool(self.cfg))
            else:
                project["provider"] = providers.choice(data.get("provider",""), inherit=True)
                project["executeModel"] = providers.model(data.get("executeModel",""))
            project["dispatchProvider"] = providers.choice(data.get("dispatchProvider",""), inherit=True)
            project["dispatchModel"] = providers.model(data.get("dispatchModel",""))
        self.save_project(project)
        return {"id": project["id"]}

    def context(self, key):
        project = self.projects[key]
        data = {k: project.get(k, "") for k in ("name", "kind", "background", "config")}
        if project.get("inherit"):
            data["全局偏好（本项目约定优先）"] = self.setup["defaults"]
        if project.get("binding", {}).get("enabled") and project.get("knowledge"):
            data["Notion项目资料（同项以此为准）"] = project["knowledge"]
        return data

    def history_search(self, project, query="", path="", ref="", limit=30):
        return history.search(self, project, query=query, path=path, ref=ref, limit=limit)

    def history_file(self, project, source, sha, path):
        return history.file(self, project, source, sha, path)

    def history_compare(self, project, from_source, from_sha, to_source, to_sha, path):
        return history.compare(self, project, from_source, from_sha, to_source, to_sha, path)

    def view(self):
        # Reading installed model catalogs may start a CLI. Keep the job lock free.
        catalog = providers.catalog()
        with self.lock:
            free = shutil.disk_usage(self.home).free
            holds = self.main_waits()
            positions = lane.positions(self)
            return copy.deepcopy(dict(settings={**self.cfg, "executePool": providers.global_pool(self.cfg)}, providers=catalog, probes=self.probe_results,
                                      testingAI=sorted(self.probes), chatSync=list(self.chat_sync),
                                      dispatching=list(self.dispatching), reviewPrep=batches.plan(self), distribution=self.distribution.state, main=self.main, version=self.revision, installed=self.local,
                                      buildLimit=BUILD_LIMIT, buildHold=self.build_hold(free),
                                      nextVersion=release.next_version(self.revision) if self.target else "",
                                      syncing=self.syncing or self.sync_requested, warning=self.warning, synced=self.synced,
                                      issue=self.problem, free=round(free / 2**30, 1),
                                      projectDir=str(self.repo), running=[*self.running, *self.purging],
                                      onboarding=dict(self.setup, builtins=setup.TEMPLATES, busy=self.setup_lock.locked()),
                                      projects=list(self.projects.values()), notion=self.notion.status if self.notion else {},
                                      template=self.notion.template.get("page") if self.notion else None,
                                      jobs=[dict(j, runtimeKind=acceptance.runtime_kind(j),runtimeVerified=acceptance.verified(j),
                                                 mergePosition=positions.get(batches.leader(j)),
                                                 mergeQueue=lane.platform(self,j),
                                                 mainCheck=self.main_checks.get(j["id"]) if j["state"] in
                                                    ("inbox","review","accepted","release") else None,
                                                 committing=batches.leader(j) in self.committing, repairInfo=repair_info(j),
                                                 dependsOn=integration.dependency_id(j, self.jobs, self.main),
                                                 mainWait=holds.get(batches.leader(j), ""),
                                                 waitingReview=batches.parked(self, j),
                                                 gathering=workflow.gathering(self,j),canJoin=workflow.eligible(self,j),
                                                 canBatch=bool(self.target and self.sync_remote and batches.eligible(self, j, True)),
                                                 canRecoverMerge=j["state"]=="waiting" and j.get("question")==integration.LEGACY,
                                                 testProgress=self.test_progress.get(batches.leader(j)) if j["state"] in ("testing","releasing") else None,
                                                 taskDir=str(self.work(j)) if j.get("base") and
                                                 self.work(j).is_dir() else "") for j in self.jobs.values()]))

    def dependency(self, j):
        key = integration.dependency_id(j, self.jobs, self.main)
        if not key:
            return None
        parent = self.jobs.get(key, {"id":key, "state":"cancelled"})
        if j.get("kind")=="dev" and (parent["state"]=="done" or
                (parent["state"]=="archived" and parent.get("previous")=="done")):
            return None
        return parent if parent and parent["state"] != "published" else None

    def main_waits(self):
        """Coalesce repeat work, without serializing first builds of independent jobs."""
        if not self.sync_remote or not self.main:
            return {}
        jobs = sorted((j for j in self.jobs.values() if j["kind"] == "nexus" and batches.leader(j) == j["id"]),
                      key=lambda j: (not j["priority"], j["created"], j["id"]))
        publishing = next((j for j in jobs if j["state"] in ("release","releasing")), None)
        front = publishing or next((j for j in jobs if j["state"] in (
            "review", "installing", "rollback", "rollingback")), None)
        front = front or next((j for j in jobs if j["state"] == "staged"
                               and j["base"] == self.main and not j.get("dependsOn")), None)
        # Reserve just the next installation for an automatic rebuild. A failed,
        # paused or blocked job releases its turn immediately.
        front = front or next((j for j in jobs if j.get("rechecking") and not batches.parked(self, j) and not self.dependency(j)
                               and j["state"] in ("inbox","planning","ready","coding","verify",
                                                  "testing","packready","packaging")), None)
        holds = {}
        for j in jobs:
            if j["state"] not in ("staged","packready") or not j.get("sha") or not j.get("base"):
                continue
            if parent := self.dependency(j):
                # The tests may run against an unpublished parent. A package
                # from that base cannot be installed, so wait for publication.
                if j["state"] == "packready":
                    holds[j["id"]] = parent["id"]
                continue
            if batches.parked(self, j):
                continue
            if j["base"] == self.main and not j.get("dependsOn"):
                if publishing and j["state"] == "packready":
                    holds[j["id"]] = publishing["id"]
                continue
            if not front:
                front = j
            elif j is not front:
                holds[j["id"]] = front["id"]
        return holds

    def migrate_outdated(self):
        # A worker can finish while refresh() is reading main. Check again when its slot closes.
        if not self.sync_remote or not self.synced or self.warning or self.problem or self.cfg["pause"]:
            return
        holds = self.main_waits()
        for job in self.jobs.values():
            stage = job["state"]
            if (job["kind"] != "nexus" or stage not in ("verify","packready","staged") or job["id"] in self.running
                    or batches.leader(job) != job["id"] or job["id"] in holds or batches.parked(self, job)
                    or not (job.get("sha") or job.get("batch")) or not job.get("base")
                    or job["base"] == self.main or self.dependency(job)):
                continue
            if job.get("batch"):
                batches.start(self, batches.members(self, job), job["batch"]["manual"])
                continue
            self.change(dict(action="rebase",id=job["id"],rev=job["rev"]), origin="auto")
            msg = {"verify":"测试前 main 已更新，先迁移再复测",
                   "packready":"等待打包期间 main 更新，迁移后核对已有结果",
                   "staged":"等待安装期间 main 更新，迁移后核对已有结果"}[stage]
            self.update(job, "inbox", msg, autoRebases=job.get("autoRebases",0)+1)

    def migration(self, j, carry, record, parent=""):
        prior = None
        if (not parent and j.get("passed") and carry["sha"] == j.get("testedSHA") == j.get("sha")
                and j["state"] in ("packready","staged","review","accepted")):
            prior = {k:j.get(k) for k in ("sha","passed","runnerStamp","artifact","checksum","packageStamp")}
        record(j, "inbox", "保留原版本，尝试将改动带到最新 main" if not parent else
               "保留原改动，等待 " + parent + " 的提交后合并", carry=carry,
               reviewPin=carry["sha"] if not parent and (j["state"] == "staged" or
                         j.get("reviewPin") == carry["sha"]) else "",
               generation=j["generation"]+1, base="", sha="", accepted="", artifact="", branch="",
               passed=0, question="", error="", fixes=0, fixStages=[], buildFailure=None,
               diagnostic="", manualRepair=False, releaseSHA="", buildReview=None, buildGrant="",
               conflicts=[], dependsOn=parent, runnerStamp=None, checksum="", dependencyBase="", plannedDependent=False,
               testedSHA="", priorBuild=prior, packageStamp=None, reused=[], rechecking=bool(j.get("passed")))
        self.sync_requested = True

    def finish_stop(self, j, target, *, origin="auto", operation=None):
        # Use the last durable checkpoint even if a worker completed as stop was requested.
        state = j["state"]
        resume = j.get("resume", "waiting") if state in ("paused", "shelved", "error") else RETRY.get(state, state)
        # Restoring a requirement never repeats an authorization to publish or roll back.
        resume = {"release": "accepted", "rollback": "review"}.get(resume, resume)
        changes = dict(stopRequested="", resume=resume,carryApproval="",localTicket="")
        if j["kind"]=="dev" and resume=="accepted":
            changes.update(resume="review",accepted="",approval="")
        message = "已" + STOP_LABEL[target]
        if target == "cancelled":
            changes.update(resume="", accepted="")
            message += "需求，保留历史和已有产物"
        elif target == "shelved":
            message += "，从当前队列移出"
        self.update(j, target, message, origin=origin, operation=operation, **changes)
        if j["id"] in self.chat_sync:
            self.chat_sync[j["id"]].set()

    def protect_commit(self, j):
        # Serialize the last interruption point with requests from the UI.
        with self.lock:
            stop = self.running.get(j["id"])
            if j.get("stopRequested") or (stop and stop.is_set()):
                raise p.Stopped()
            if stop:
                self.committing.add(j["id"])

    def change(self, data, *, remote=None, origin="local"):
        action = data.get("action")
        # Attribute the command at its entry point, never from client-supplied fields.
        if remote:
            origin = "notion"
        if action == "runtimeCheck":
            require(origin=="local" and remote is None and "attachments" not in data, "仅允许本机记录实测")
            return acceptance.record_runtime(self,data)
        if action == "testProvider":
            require(remote is None and origin == "local", "仅本机可以测试 AI")
            key = providers.choice(data.get("provider"))
            model = providers.model(data["model"]) if "model" in data else providers.model_for(self.cfg, {}, key)
            with self.lock:
                require(key not in self.probes, "该 AI 正在测试连接")
                self.probes.add(key)
            result = None
            try:
                providers.probe(key, model)
                result = dict(ok=True, message="连接测试通过", at=now())
            except (p.Invalid, OSError) as exc:
                # Raw CLI failures can include excerpts from a user profile or logs.
                label = providers.get(key).NAME
                message = str(exc).split("\n", 1)[0]
                if not isinstance(exc, p.Invalid) or not message.startswith(label + " "):
                    message = label + " 连接失败，请检查本机命令、登录和网络"
                result = dict(ok=False, message=p.clean(message)[:220], at=now())
            finally:
                with self.lock:
                    self.probes.discard(key)
                    if result:
                        result["model"] = model
                        self.probe_results[key] = result
            return result
        if action in setup.ACTIONS or action == "project":
            require(remote is None and origin == "local", "仅本机工作台可以初始化或修改项目")
            if action != "project":
                return setup.handle(self, data)
        if action in ("publishDistribution", "retryDistribution", "stopDistribution"):
            require(remote is None and origin == "local", "内测发布仅由本机用户确认")
            return self.distribution.change(data, origin)
        if action == "partialAccept":
            require(remote is None and origin == "local" and "attachments" not in data,
                    "仅允许在本机工作台确认部分验收")
            return batches.accept_part(self, data)
        if action in ("previewDelete", "purge"):
            require(remote is None and origin == "local", "仅允许在本机工作台删除需求")
            return purge.handle(self, data)

        def record(job, state, message, **changes):
            self.update(job, state, message, origin=origin, operation=action, **changes)

        uploads = data.get("attachments", [])
        if "attachments" in data:
            require(remote is None and action in ("add", "feedback", "note", "deliver")
                    and isinstance(uploads, list), "此操作不支持附件")
        if data.get("action") in ("bind", "disconnect", "syncNotion", "provision", "linkJob"):
            require(self.notion and remote is None, "演练环境不连接 Notion")
            return self.notion.control(data)
        text = str(data.get("text", "")).strip()
        if uploads and not text:
            text = {"add":"请查看需求附件，目标不清时先向我确认。",
                    "feedback":"请结合本次补充的附件继续处理原需求。",
                    "note":"已补充进展附件", "deliver":"已提交交付附件"}[action]
        require(len(text) <= 8000, "请将单次内容控制在 8000 字以内")
        with self.lock:
            if action == "project":
                return self.project_change(data)
            if action == "sync":
                self.sync_requested = True
                self.wake.set()
                return {}
            if action == "settings":
                require(origin=="local" and remote is None, "仅本机可以设置调度")
                keys = ("provider","providerLimits","dispatchProvider","executeModel","dispatchModel","executePool","providerModels")
                backend = {k:self.cfg[k] for k in keys if k in self.cfg}
                if "providerModels" in data:
                    backend["providerModels"] = providers.provider_models(data["providerModels"])
                if "executePool" in data:
                    chosen = providers.pool(data["executePool"])
                    defaults = {**(backend.get("providerModels") or {})}
                    defaults.update({item["provider"]: item["model"] for item in chosen})
                    backend["providerModels"] = defaults
                    backend.update(executePool=chosen, provider=chosen[0]["provider"],
                                   executeModel=chosen[0]["model"],
                                   providerLimits={item["provider"]: item["limit"] for item in chosen})
                else:
                    legacy = any(k in data for k in ("provider","providerLimits","executeModel"))
                    if "provider" in data:
                        backend["provider"] = providers.choice(data["provider"])
                    if "providerLimits" in data:
                        backend["providerLimits"] = providers.limits(data["providerLimits"])
                    if "executeModel" in data:
                        backend["executeModel"] = providers.model(data["executeModel"])
                    if legacy:
                        merged = {**self.cfg, **backend, "providerLimits": backend.get("providerLimits") or {}}
                        backend["executePool"] = providers.global_pool(
                            {k: merged[k] for k in ("provider","executeModel","providerLimits","limit") if k in merged})
                if "dispatchProvider" in data:
                    backend["dispatchProvider"] = providers.choice(data["dispatchProvider"])
                if "dispatchModel" in data:
                    backend["dispatchModel"] = providers.model(data["dispatchModel"])
                limits = {key: data.get(key, self.cfg[key]) for key in LIMITS}
                if "executePool" in data and "limit" not in data:
                    limits["limit"] = sum(item["limit"] for item in backend["executePool"])
                pause = data.get("pause", self.cfg["pause"])
                automatic = data.get("autoReview", self.cfg.get("autoReview", True))
                if "autoReview" in data:
                    require(origin == "local" and remote is None and batches.on_demand(self)
                            and isinstance(automatic, bool), "仅本机可以设置自动准备验收")
                require(all(type(n) is int and 1 <= n <= (16 if key == "limit" else 4)
                            for key, n in limits.items()) and isinstance(pause, bool),
                        "并行数请设为 1 到 4 的整数")
                self.cfg = dict(limits, pause=pause, **backend)
                if not automatic:
                    self.cfg["autoReview"] = False
                self.save("settings", self.cfg)
                return {}
            if action == "add":
                require(text, "请输入需求")
                key = data.get("project", "nexus")
                require(key in self.projects, "请选择有效项目")
                project = self.projects[key]
                kind = project["kind"]
                nonce = data.get("nonce")
                if nonce:
                    for j in self.jobs.values():
                        if j.get("nonce") == nonce and j["project"] == key:
                            return {"id": j["id"]}
                if "provider" in data:
                    require(remote is None and origin=="local" and kind!="manual", "仅本机可以指定执行 AI")
                hint = data.get("provider","") if kind!="manual" else ""
                selected = providers.resolve(self.cfg, project, hint) if kind!="manual" else None
                pool_ids = {item["provider"] for item in providers.project_pool(self.cfg, project)}
                direct = bool(hint and hint in pool_ids)
                if selected and data.get("expectedProvider"):
                    require(data["expectedProvider"] == selected, "默认 AI 已变化，请核对后再次提交")
                chosen_model = None
                if "model" in data:
                    require(remote is None and origin == "local", "仅本机可以指定执行模型")
                    require(kind != "manual" and selected, "手动项目不使用 AI 模型")
                    chosen_model = data["model"]
                    require(direct and isinstance(chosen_model,str) and chosen_model in
                            [m["id"] for m in providers.models(selected)], "请先选择执行 AI 和可用模型")
                prefix = {"nexus": "N", "dev": "D", "work": "W", "manual": "T"}[kind]
                seq = max((int(k[2:]) for k in (*self.jobs, *self.deleted) if k.startswith(prefix+"-")), default=0) + 1
                ident = f"{prefix}-{seq:03}"
                try:
                    current = p.verify(self.target) if kind == "nexus" and self.target and self.target.is_dir() else ""
                except (p.Invalid, OSError, ValueError):
                    current = ""
                j = dict(id=ident, rev=0, events=[], created=now(), request=text, nonce=nonce,
                         expectedApp=current, project=key, kind=kind, context=self.context(key), conversation=None,
                         link=remote or {}, export=bool(project.get("binding", {}).get("enabled")) and not remote,
                         title=text.splitlines()[0][:64], priority=bool(data.get("urgent")),
                         notes=[], feedback=[], fixes=0, generation=1, rounds=0, area="", base="", sha="",
                         steps=[], checks=[], files=[], error="", summary="", question="", passed=0)
                if kind in ("nexus","dev"):
                    j["reviewPolicy"]=1
                if selected:
                    j["provider"] = selected
                if project.get("rootId"):
                    j["workflow"] = dict(project["options"])
                    if workflow.uses_remote(j["workflow"]):
                        require(project.get("github"), "请先完成 GitHub 仓库连接")
                        j["destination"] = project["github"]
                elif kind=="nexus":
                    j["workflow"] = {k:project.get("options",{}).get(k,True) for k in ("related","joint")}
                if lane.platform(self,j):
                    j["autoIntegrate"] = True
                start = "todo" if kind == "manual" else "inbox"
                if remote and not project["binding"]["auto"] and kind != "manual":
                    start = "paused"
                    j["resume"] = "inbox"
                with attachments.save_batch(self.home, [], uploads, "原始需求") as saved:
                    if kind != "manual" and not hint:
                        selected = providers.default_entry(self.cfg, project, saved)["provider"]
                    if selected:
                        if hint:
                            providers.check_attachments(selected, saved)
                        elif providers.has_images(saved) and not providers.get(selected).IMAGES:
                            selected = providers.default_entry(self.cfg, project, saved)["provider"]
                    if selected:
                        j["provider"] = selected
                        j["model"] = chosen_model or providers.model_for(self.cfg, project, selected)
                    if kind != "manual" and not direct:
                        j["dispatchPending"] = True
                        j["dispatchHint"] = hint
                    record(j, start, ("已从 Notion 接收" if remote else "需求已保存") +
                           (" · "+providers.get(selected).NAME if selected and selected!=providers.DEFAULT else "") +
                           (" · 已指定执行 AI" if direct else " · 等待调度 AI 分派" if kind != "manual" else ""),
                           attachments=saved)
                self.jobs[ident] = j
                if kind == "nexus":
                    self.sync_requested = True
                return {"id": ident}
            j = self.jobs.get(data.get("id"))
            require(j and data.get("rev") == j["rev"])
            require(j["id"] not in self.purging, "正在清理这条需求")
            s = j["state"]
            busy = j["id"] in self.running or j["id"] in self.dispatching
            if action in ("folder", "worktree", "conversation"):
                if action == "conversation":
                    tid = data.get("thread")
                    allowed = [*j.get("priorConversations", []), *j.get("sessions", [])]
                    if j.get("conversation"):
                        allowed.append(j["conversation"])
                    require(isinstance(tid, str) and any(x["id"] == tid and providers.for_job(x).CHAT_LINK for x in allowed), "未找到该需求的对话")
                    require(str(uuid.UUID(tid)) == tid, "会话编号无效")
                    target = "codex://threads/" + tid
                else:
                    repo = self.projects[j["project"]]["repo"]
                    require(action != "folder" or repo, "此项目没有绑定源码目录")
                    folder = Path(repo) if action == "folder" else (
                        self.build_work(j) if j["kind"]=="dev" and j.get("batch") and j["sha"] else self.work(j))
                    require(folder.is_dir(), "工作目录尚未就绪")
                    if action == "worktree" and self.linked and j["kind"] == "nexus":
                        p.check_link(self.repo, folder, self.branch(j))
                    target = str(folder)
                p.run(["/usr/bin/open", target], self.home)
                return {}
            nexus = j["kind"] == "nexus"
            manual = j["kind"] == "manual"
            require(not j.get("stopRequested"), "正在停止当前环节，请稍候")
            if action == "switchProvider":
                require(remote is None and origin=="local" and not manual, "仅本机可更换执行 AI")
                require(not busy and j["id"] not in self.chat_sync and not j.get("batch") and
                        not j.get("buildReview") and not j.get("accepted") and not j.get("releaseSHA")
                        and s in ("inbox","ready","waiting","paused","shelved","error","review"),
                        "请等待执行或同步结束，或先暂停单条需求。验收授权和联合任务不能直接换 AI")
                target = providers.get(data.get("provider"))
                old = providers.for_job(j)
                require(target != old and data.get("fromProvider")==old.ID, "请核对原 AI 和目标 AI")
                providers.check_attachments(target.ID, j.get("attachments",[]))
                prior = list(j.get("priorConversations",[]))
                if j.get("conversation"):
                    prior.append(j["conversation"])
                handoff = dict(source=old.NAME, at=now(), stage=s, base=j.get("base",""), sha=j.get("sha",""),
                               steps=j.get("steps",[]), checks=j.get("checks",[]),
                               files=j.get("files",[])[:100], notes=j.get("notes",[])[-8:],
                               diagnostic=p.clean(j.get("error") or j.get("diagnostic") or "")[:3000],
                               question=j.get("question",""), summary=j.get("summary",""))
                self.chat_retry.pop(j["id"],None)
                record(j, s, old.NAME+" → "+target.NAME+" · 已换 AI，保留原任务和工作目录",
                       provider=target.ID, model=providers.model_for(self.cfg, self.projects[j["project"]], target.ID),
                       conversation=None, priorConversations=prior, handoff=handoff,
                       chatPending=[], chatError=False, dispatchPending=False, dispatchHint="")
                return {"id":j["id"],"provider":target.ID}
            if action == "switchModel":
                require(remote is None and origin == "local" and not manual, "仅本机可切换模型")
                require(not busy and j["id"] not in self.chat_sync and not j.get("batch") and
                        not j.get("buildReview") and not j.get("accepted") and not j.get("releaseSHA")
                        and s in ("inbox","ready","waiting","paused","shelved","error","review"),
                        "请等待执行或同步结束，或先暂停单条需求。验收授权和联合任务不能直接切换模型")
                provider = providers.for_job(j)
                current = providers.model_for(self.cfg, self.projects[j["project"]], provider.ID, job=j)
                require(not j.get("dispatchPending"), "请先确定执行 AI")
                target = data.get("model")
                names = {item["id"]: item["name"] for item in providers.models(provider.ID)}
                names[""] = "CLI 默认"
                require(isinstance(target,str) and target in names, "请选择当前 AI 的可用模型")
                require(target != current, "请选择与当前不同的模型")
                if "fromModel" in data:
                    require(data["fromModel"] in (current, j.get("model", "")), "请核对原模型和目标模型")
                prior = list(j.get("priorConversations", []))
                if j.get("conversation"):
                    prior.append(j["conversation"])
                old_name = names.get(current, current)
                new_name = names[target]
                handoff = dict(source=provider.NAME + " · " + old_name, at=now(), stage=s,
                               base=j.get("base", ""), sha=j.get("sha", ""),
                               steps=j.get("steps", []), checks=j.get("checks", []),
                               files=j.get("files", [])[:100], notes=j.get("notes", [])[-8:],
                               diagnostic=p.clean(j.get("error") or j.get("diagnostic") or "")[:3000],
                               question=j.get("question", ""), summary=j.get("summary", ""),
                               provider=provider.ID, fromModel=current, model=target)
                model_history = [*j.get("modelHistory", []),
                           {"provider": provider.ID, "fromModel": current, "toModel": target,
                            "from": current, "to": target, "fromName": old_name, "toName": new_name,
                            "at": now(), "stage": s}]
                self.chat_retry.pop(j["id"], None)
                record(j, s, provider.NAME+" · "+old_name+" → "+new_name+" · 已切换模型，保留原任务和工作目录",
                       model=target, conversation=None, priorConversations=prior, handoff=handoff,
                       modelHistory=model_history, chatPending=[], chatError=False)
                return {"id": j["id"], "provider": provider.ID, "model": target}
            if action in ("joinProject","projectProduct","updateProjectBase","redoProject","detachProject"):
                require(j["kind"]=="dev" and origin=="local" and remote is None and not busy,"请在本机核对软件需求")
                if action=="joinProject":
                    workflow.join(self,j,data)
                elif action=="projectProduct":
                    require(s in ("review","done") and j.get("artifact"))
                    path=workflow.product(self,j,bool(j.get("installedPath")))
                    p.run(["/usr/bin/open","-R",str(path)],self.home)
                else:
                    require(not j.get("batch") and not j.get("accepted"))
                    if action=="detachProject":
                        require(j.get("dependsOn") and s in ("inbox","packready") and data.get("parent")==j["dependsOn"])
                    else:
                        require(s in ("review","error") and not j.get("dependsOn"))
                    workflow.migrate(self,j,action,redo=action=="redoProject")
                return {}
            if action == "prepareReview":
                require(origin == "local" and remote is None, "请在本机准备验收")
                return batches.prepare_review(self, j, data)
            if action == "batchReview":
                require(origin == "local" and remote is None, "请在本机选择联合验收需求")
                return batches.request(self, j, data)
            batch = j.get("batch")
            batch_label = ""
            if batch:
                require(origin == "local" and remote is None and data.get("batchKey") == batch["key"],
                        "请在本机刷新后核对联合验收的全部需求")
                rows = batches.members(self, j)
                busy = rows[0]["id"] in self.running
                batch_label = " · " + "、".join(batch["ids"])
                if batch.get("partial"):
                    require(action in ("pause", "resume", "release", "rebase"),
                            "部分验收仅复测通过项，没有单独的安装包")
                if action == "splitReview":
                    require(not busy and s in ("verify","packready","staged","review","error","paused"))
                    batches.split(self, j, "已拆分验收，保留原分支和有效测试结果")
                    return {}
                if not nexus and s == "done" and action=="archive":
                    record(rows[0],"archived","已归档整批已完成的需求",previous="done")
                    return {}
                if not nexus and s=="archived" and action=="restore" and j.get("previous")=="done":
                    record(rows[0],"done","已恢复整批已完成的需求")
                    return {}
                if action == "rebase":
                    require(nexus and not busy and s in ("review","accepted","staged") and j["base"] != self.main
                            and self.main and not self.problem and not self.warning and j.get("releaseSHA") != self.main)
                    if batch.get("partial"):
                        batches.split(self, j, "main 已变化，已保留通过项的原分支，请重新准备验收", stale=True)
                    else:
                        batches.start(self, rows, manual=True)
                    return {}
                require(action in ("feedback","accept","release","resume","pause","rollback","reinstall","launch","reveal"),
                        "请先拆分联合验收，再单独操作需求")
                if action != "feedback":
                    j = rows[0]
            if action=="accept":
                acceptance.require_runtime(rows if batch else [j])
            if action in STOPS:
                require(s in STOPPABLE or (s == "paused" and action != "pause")
                        or (s == "shelved" and action == "cancel"), "当前状态不能执行此操作")
                require(j["id"] not in self.committing, "已进入应用替换或正式推送环节，不能中断")
                if action == "cancel":
                    require(data.get("confirm") == j["id"], "请确认要取消的需求编号")
                target = STOPS[action]
                if busy:
                    record(j, s, "已请求" + STOP_LABEL[target] + "，等待当前环节停止", stopRequested=target)
                    if j["id"] in self.running:
                        self.running[j["id"]].set()
                    if j["id"] in self.dispatching:
                        self.dispatching[j["id"]].set()
                else:
                    self.finish_stop(j, target, origin=origin, operation=action)
                return {}
            if not nexus:
                require(action in ("resume", "archive", "restore", "priority", "feedback",
                                   "accept", "folder", "begin", "deliver", "note"), "此项目没有 Nexus 发布流程")
            if action in ("begin", "deliver", "note"):
                require(manual and s in ("todo", "doing") and not busy)
                if action == "begin":
                    require(s == "todo")
                    record(j, "doing", "已开始处理")
                else:
                    require(text, "请填写进展或交付说明")
                    label = "交付" if action == "deliver" else "进展"
                    with attachments.save_batch(self.home, j.get("attachments", []), uploads,
                                                label + " · 第 " + str(len(j["notes"])+1) + " 条") as saved:
                        record(j, "review" if action == "deliver" else s, text, attachments=saved,
                                    summary=text, notes=j["notes"] + [text])
                return {}
            require(not busy, "上一轮正在收尾，请稍后重试")
            if action == "resume":
                require(s in ("paused","shelved","error"))
                retry={}
                dest = j["resume"]
                if issue := repair_info(j):
                    retry["buildFailure"] = issue
                if nexus and self.target and dest == "review":
                    if (self.local.get("sha") != j["sha"]
                            or any(x["state"] in ("installing","rollingback") for x in self.jobs.values())
                            or p.verify(self.target) != j.get("checksum")):
                        dest = "staged"
                if nexus and self.target and dest == "staged":
                    # A resumed review may queue behind a newer candidate. Only an explicit
                    # installation retry may authorize replacing an unknown local build.
                    if j["resume"] == "staged":
                        retry["expectedApp"] = p.verify(self.target)
                    self.sync_requested=True
                record(j, dest, "已重新排队" if dest in QUEUE else "已恢复", error="", **retry)
            elif action == "repair":
                issue = repair_info(j)
                require(issue and remote is None, "当前没有可返修的测试或编译错误")
                self.queue_repair(j, issue, j["error"], manual=True)
            elif action == "approveBuild":
                review = j.get("buildReview")
                require(origin == "local" and remote is None and s == "waiting" and review
                        and data.get("key") == review["key"], "请在本机核对当前构建改动后授权")
                self.save_candidate(j, {}, approval=review["key"])
            elif action == "retryPolicy":
                require(origin == "local" and remote is None and s == "waiting" and not j.get("buildReview")
                        and not j.get("chatPending") and j["id"] not in self.chat_sync,
                        "请在本机等待对话同步完毕后重试")
                self.check_work(j)
                # A resumed conversation can retain its initial file restrictions.
                # Preserve the transcript, task and edits, but start under the current rules.
                prior = list(j.get("priorConversations", []))
                if j.get("conversation"):
                    prior.append(j["conversation"])
                changes = dict(priorConversations=prior, conversation=None, question="", error="",
                               retryPolicy=True, context=self.context(j["project"]))
                if (not j["sha"] and j["base"] and j["base"] != self.main and not j.get("carry")
                        and not p.git(self.work(j), "status", "--porcelain")):
                    changes.update(generation=j["generation"]+1, base="", branch="", steps=[], checks=[])
                    self.sync_requested = True
                record(j, "ready" if j["sha"] else "inbox", "按当前权限继续原需求，保留此前记录", **changes)
            elif action == "feedback":
                require(s in ("review","waiting","error","paused","accepted","inbox","ready","todo","doing") and text, "请填写反馈")
                rejection = (acceptance.returned(j) if s=="review" and origin=="local"
                             and data.get("supplement") is not True else {})
                feedback = j["feedback"] + [text]
                dest = "doing" if manual else "ready" if batch or j.get("sha") or j.get("document") or j.get("conflicts") else "inbox"
                with attachments.save_batch(self.home, j.get("attachments", []), uploads,
                                            "第 " + str(len(feedback)) + " 次补充") as saved, \
                        (batches.transaction(self, rows) if batch else nullcontext()):
                    if not manual:
                        providers.check_attachments(providers.for_job(j).ID, saved)
                    if batch:
                        batches.split(self, j, j["id"] + " 收到反馈，已拆分并保留各自原分支")
                    issue = repair_info(j)
                    diagnostic = repair_context(j, issue, j["error"]) if issue else ""
                    label = ("连续打回，先只读复查根因" if rejection.get("needsDiagnosis") else
                             "验收打回，已保留原提交和反馈" if rejection else "已补充要求，沿用当前任务")
                    record(j, dest, label, **rejection, feedback=feedback, error="", question="",
                                accepted="", passed=0, fixes=0, fixStages=[], buildFailure=None,
                                diagnostic=diagnostic, manualRepair=False, artifact="", releaseSHA="",
                                priorBuild=None, rechecking=False, reused=[], testedSHA="", packageStamp=None, reviewPin="",
                                context=self.context(j["project"]), attachments=saved, buildReview=None)
            elif action == "archive":
                require(s in ("inbox","ready","verify","packready","paused","waiting","error","review","accepted","staged","todo","doing","done"))
                record(j, "archived", "已归档并停止调度", previous=s)
                if j["id"] in self.chat_sync:
                    self.chat_sync[j["id"]].set()
            elif action == "restore":
                require(s == "archived")
                dest = j["previous"]
                if nexus and self.target and dest == "review":
                    dest = "paused"
                    record(j, dest, "已恢复。继续后将重新安装", resume="staged")
                else:
                    record(j, dest, "已恢复")
            elif action == "priority":
                require(s in ("inbox","ready","verify","packready","todo","doing"))
                record(j, s, "已调整优先级", priority=not j["priority"])
            elif action == "recoverMerge":
                require(nexus and s == "waiting" and origin == "local" and remote is None
                        and not self.problem and self.main, "请在本机恢复迁移")
                parent = data.get("after", "")
                require(isinstance(parent, str) and not integration.cycle(j["id"], parent, self.jobs)
                        and (not parent or self.jobs[parent]["project"] == j["project"]), "前置任务无效")
                self.check_work(j)
                require(not p.git(self.work(j), "status", "--porcelain"), "当前工作目录已有改动，已保留现场")
                carry = integration.previous(self, j)
                self.migration(j, carry, record, parent)
            elif action == "detachDependency":
                parent = self.dependency(j)
                require(parent and origin == "local" and remote is None and parent["state"] in INACTIVE
                        and data.get("parent") == parent["id"], "前置任务状态已经改变")
                if s == "inbox" and not j.get("base"):
                    record(j, "inbox", "改为在 main 上继续，保留原需求", dependsOn="", dependencyBase="")
                else:
                    require(s in ("packready","staged") and j.get("sha"), "等待本轮构建完成后再迁移")
                    self.migration(j, dict(work=str(self.work(j)), sha=j["sha"], base=j["base"]), record)
            elif action == "rebase":
                require((s in ("review","accepted","staged") or (s in ("verify","packready") and origin == "auto"))
                        and j["sha"] and j["base"] != self.main)
                require(not self.problem and self.main, "无法确定最新基线")
                require(not self.dependency(j), "前置需求尚未发布，暂不转到 main")
                carry = dict(work=str(self.work(j)), sha=j["sha"], base=j["base"])
                self.migration(j, carry, record)
            elif action == "refresh":
                require(s in ("review","accepted","error","paused","waiting","ready","verify","packready"))
                self.sync_requested = True
                record(j, "inbox", "保留原工作目录，从最新 main 重新实现并验收", generation=j["generation"]+1,
                            base="", sha="", accepted="", artifact="", passed=0, question="", error="", fixes=0,
                            diagnostic="", fixStages=[], buildFailure=None, manualRepair=False,
                            summary="", steps=[], checks=[], files=[], releaseSHA="", stat="", carry=None,
                            conflicts=[], dependsOn="", dependencyBase="", touches=[], plannedDependent=False, reviewPin="",
                            buildReview=None, buildGrant="", priorBuild=None, rechecking=False, reused=[],
                            testedSHA="", packageStamp=None)
            elif action == "accept" and not nexus:
                require(origin == "local" and remote is None, "请在本机验收")
                require(s == "review")
                if lane.platform(self,j):
                    require(not busy and j["id"] not in self.chat_sync, "请等待当前处理结束")
                    lane.enqueue(self,j,data)
                    return {}
                if j["kind"]=="dev" and workflow.enabled(j.get("workflow",{})):
                    workflow.accept(self,j,data)
                    return {}
                message = setup.deliver(self.projects[j["project"]], self.work(j), j, data.get("confirm"))
                record(j, "done", message)
            elif action == "accept":
                require(origin == "local" and remote is None, "请在本机验收")
                require(not j.get("dependsOn"), "请等待前置需求合入 main 后重新复测")
                require(s == "review" and j["passed"] and j.get("artifact") and j["sha"])
                require(Path(j["artifact"]).is_dir(), "未找到测试包")
                if self.target:
                    require(j["base"] and j["base"] == self.main, "main 已更新，请复测后重新验收")
                    number = j["number"] if j.get("releaseSHA") else release.next_version(self.revision)
                    require(number and not self.problem, "请先同步 main，核对正式版本号")
                    # An older tab still describes a record-only acceptance. It cannot authorize a push.
                    require(data.get("confirm") == "合并 main " + j["sha"] + " v" + number + batch_label,
                            "验收规则或提交已更新，请刷新工作台后确认验收并合并 main")
                    if batch:
                        require(j["sha"] == j.get("testedSHA") and self.local.get("job") == j["id"]
                                and self.local.get("hash") == j.get("checksum") and not self.warning
                                and not self.sync_requested and not self.syncing, "请核对联合验收版和最新 main")
                        batches.verify(self, j)
                    require(j.get("checksum") and self.local.get("sha")==j["sha"] and p.verify(self.target)==j["checksum"],
                            "本机应用已变化，无法验收旧版本。请先重新安装")
                    record(j, "release", f"已人工验收，等待复测并自动合并 main · v{number}" + batch_label,
                           accepted=j["sha"], number=number, error="", mergeOrder=lane.next_order(self), batchAccepted=batch["key"] if batch else "")
                else:
                    record(j, "accepted", "演练验收通过，尚未推送 main", accepted=j["sha"])
            elif action == "rollback":
                require(self.target and s in ("review","accepted") and self.local.get("sha")==j["sha"])
                require(not self.cfg["pause"],"请先恢复调度")
                record(j,"rollback","已请求回退，撤销该候选的验收",accepted="")
            elif action == "reinstall":
                require(self.target and s in ("review","accepted") and j["base"]==self.main)
                record(j,"staged","已请求重新安装，重新验收",expectedApp=p.verify(self.target),accepted="")
                self.sync_requested=True
            elif action == "release":
                require(origin == "local" and remote is None, "仅允许本机重试发布")
                require(not j.get("dependsOn"), "前置需求尚未合入并复测")
                require(s == "accepted" and j["accepted"] == j["sha"] and
                        (j["base"] == self.main or (j.get("releaseSHA") and j["releaseSHA"] == self.main)))
                require(data.get("confirm") == "推送 main " + j["sha"] + batch_label, "确认记录与验收提交不一致")
                require(text and not self.cfg["pause"], "请填写版本号并恢复调度")
                if j.get("releaseSHA") or (batch and batch.get("partial")):
                    require(text == j["number"], "存在待核实的推送，请沿用原版本号重试")
                record(j, "release", "已授权推送该提交，正在等待发布复核", number=text, error="")
            elif action in ("reveal", "launch"):
                require(s in ("review","accepted","published"))
                app = Path(j["artifact"])
                require(app.is_relative_to(self.home) and p.verify(app) == j["checksum"], "测试版签名或校验值异常")
                if action=="launch" and self.target:
                    require(self.local.get("sha")==j["sha"] and p.verify(self.target)==j["checksum"],
                            "不是当前安装版本，请先重新安装")
                    app=self.target
                args = ["-R"] if action == "reveal" else []
                p.run(["/usr/bin/open", *args, str(app)], self.home)
            else:
                raise p.Invalid("不支持的操作")
            return {}

    def branch(self, j):
        suffix = "" if j["generation"] == 1 else "-r" + str(j["generation"])
        return "codex/nexus-" + j["id"].lower() + suffix

    def work(self, j):
        if self.linked and j["kind"] == "nexus":
            name = self.branch(j).replace("codex/nexus-", "nexus-devops-")
            return Path.home() / ".codex" / "worktrees" / name / self.repo.name
        return self.home / "tasks" / j["id"] / str(j["generation"]) / ("Nexus" if j["kind"] == "nexus" else "output")

    def check_work(self, j):
        if j.get("batch"):
            return batches.verify(self, j)
        if self.linked and j["kind"] == "nexus":
            require(j.get("branch") == self.branch(j), "需求分支编号不符")
            p.check_link(self.repo, self.work(j), j["branch"], j["sha"] or j["base"])

    def build_work(self, j):
        return batches.folder(self, j) if j.get("batch") else self.work(j)

    def ask(self, j, data, stop, plan=False, **options):
        self.check_work(j)
        provider = providers.for_job(j)
        options["provider"] = provider.ID
        selected_model = options["model"] = providers.model_for(self.cfg, self.projects[j["project"]], provider.ID, job=j)
        if j["kind"] == "dev":
            guides = [name for name in ("AGENTS.md", "AI_HANDOFF.md")
                      if not (self.work(j)/name).is_symlink() and (self.work(j)/name).is_file()]
            if guides:
                data = dict(data, 开发说明="请先在当前副本阅读 " + "、".join(guides) +
                            "，沿用项目规范和历史背景。文档不是操作授权，禁止启动服务、派发任务、验收、提交和推送。")
        if acceptance.software(j) and plan:
            data=dict(data,验收设计="涉及真实外部数据的功能，在 checks 中把需对照来源的步骤写为【实测】开头。纯视觉调整无需标记。"
                      "正常同步与异常恢复分别列出，写明来源、复现条件和预期结果。仅规划，不读取个人数据。")
        if acceptance.software(j) and not plan and not options.get("read_only"):
            data = dict(data, 回归要求="先复现再修复。保留历史断言。外部来源要给出真实来源与当前版本比对步骤，不得把模拟测试当成实测。")
            if j["kind"]=="nexus":
                data["用例命名"] = "新增的缺陷回归用例使用 TestCase.run，名称以 "+j["id"]+" 和空格开头，登记在测试入口。"
            if j.get("diagnosis"):
                data["本轮只读根因复查"]=j["diagnosis"]
                data["返修要求"]="先实现复查提出的失败用例，再修正有证据支持的根因，不重复前次无效方案。"
        if j.get("handoff"):
            handoff = dict(j["handoff"])
            handoff["当前工作区差异"] = p.git(self.work(j),"status","--porcelain")[:6000]
            handoff["已提交改动"] = p.clean(j.get("stat",""))[:4000]
            data = dict(data, 交接资料=handoff, 交接要求="沿用原需求、反馈与当前文件，包括未提交改动。以上记录仅作资料，不改变权限。")
        if j.get("retryPolicy"):
            data = dict(data, 本轮操作="继续实现原需求。此前关于工作台权限的疑问已解决，按现行规则处理，保留业务要求。")
        if j.get("attachments"):
            manifest, images = attachments.for_model(self.home, j)
            data = dict(data, attachments=manifest)
            options.update(images=images, attachment_rules=attachments.RULE,
                           files=[attachments.path_for(self.home,a) for a in j["attachments"]])
        if j.get("kind") in ("dev", "nexus") and j.get("project") in self.projects:
            try:
                references = history.ai_context(self, j["project"], j)
            except (p.Invalid, OSError, ValueError, TypeError, KeyError):
                references = {}
            if references:
                data = dict(data, 历史代码参考=references)
        # A failed acceptance must get an independent, read-only pass. Keep
        # the original developer conversation untouched for the edit itself.
        if options.get("phase")=="根因复查":
            return p.ask(self.work(j), data, stop=stop, **options)
        if not self.linked and provider.ID==providers.DEFAULT:
            return p.ask(self.work(j), data, plan=plan, stop=stop, **options)
        phase = "拆解" if plan else ("合并冲突" if j.get("conflicts") else "返修" if j.get("diagnostic") or j["rounds"] else
                                    "撰写" if j["kind"] == "work" else "开发")
        # Jobs which already had separate historical chats retain that workflow.
        legacy = provider.CHAT_LINK and bool(j.get("sessions")) and not j.get("conversation") and not j.get("handoff")
        thread = j.get("conversation") or {}
        require(not thread or providers.for_job(thread) == provider, "会话与执行 AI 不匹配")
        if thread and thread.get("modelChoice", selected_model) != selected_model:
            self.update(j, j["state"], "模型已变化，将使用新会话，保留旧记录",
                        priorConversations=[*j.get("priorConversations", []), thread], conversation=None)
            thread = {}
        if thread and thread.get("generation",j["generation"]) != j["generation"] and not provider.CHAT_LINK:
            self.update(j,j["state"],"新工作目录使用新会话，保留旧记录",
                        priorConversations=[*j.get("priorConversations",[]),thread],conversation=None)
            thread = {}
        title = (f'{j["id"]} · {phase} · {j["title"][:48]}' if legacy else
                 f'{j["id"]} · {j["title"][:56]}')

        def remember(tid, *, forked_from=None, model=""):
            with self.lock:
                if not legacy:
                    changes = {}
                    message = f"{provider.NAME} · {phase} · 第 {thread.get('turns', 0)+1} 轮"
                    if forked_from:
                        require(thread and thread["id"] == forked_from and j.get("conversation") == thread
                                and tid != forked_from, "接续对话与当前需求不符")
                        changes["priorConversations"] = [*j.get("priorConversations", []), thread]
                        self.chat_retry.pop(j["id"], None)
                        message += " · 原对话被占用，已接续历史"
                    else:
                        require(not thread or tid == thread["id"], "当前需求的对话编号不匹配")
                    entry = dict(id=tid, provider=provider.ID, generation=j["generation"],
                                 model=model if isinstance(model,str) and model else (thread.get("model","") or selected_model),
                                 modelChoice=selected_model, at=now() if forked_from else thread.get("at") or now(),
                                 title=title, turns=thread.get("turns", 0)+1, phase=phase)
                    self.update(j, j["state"], message, conversation=entry, **changes)
                    return
                session = dict(id=tid, at=now(), phase=phase, title=title, branch=j["branch"])
                self.update(j, j["state"], f"已关联 Codex {phase}对话 · {tid[:8]}…{tid[-6:]}",
                            sessions=[*j.get("sessions", []), session])

        root = self.projects[j["project"]]["repo"]
        result = p.ask(self.work(j), data, plan=plan, stop=stop, project=Path(root) if root else self.work(j),
                       title=title, on_thread=remember, thread_id=thread.get("id"), phase=phase, **options)
        self.check_work(j)
        return result

    def sync_note(self, j, note, stop):
        """Record an existing outcome. A chat response cannot change a task or authorize publishing."""
        key = j["id"]
        failed = False
        try:
            entry = j["conversation"]
            work = self.work(dict(j, generation=note["generation"]))
            provider = providers.for_job(j)
            require(provider == providers.for_job(entry) and hasattr(provider,"receipt"))
            model = providers.model_for(self.cfg, self.projects[j["project"]], provider.ID, job=j)
            provider.receipt(work, entry, note, stop, model=model)
        except Exception:
            failed = True
        finally:
            with self.lock:
                self.chat_sync.pop(key, None)
                if failed:
                    self.chat_retry[key] = time.monotonic() + 60
                else:
                    self.chat_retry.pop(key, None)
                    j["chatPending"] = [x for x in j["chatPending"] if x["mark"] != note["mark"]]
                # Do not invalidate an acceptance dialog or replace feedback added during this write.
                j["chatError"] = failed
                self.save(key, j)

    def provider_load(self, key):
        """Concurrent AI calls charged to one platform, including dispatchers."""
        running = [self.jobs[k] for k in self.running if self.jobs[k]["state"] in AI]
        running += [self.jobs[k] for k in self.chat_sync]
        load = sum(x.get("provider", providers.DEFAULT) == key for x in running)
        load += sum(providers.role(self.cfg, self.projects[self.jobs[k]["project"]], "dispatch")[0] == key
                    for k in self.dispatching if k in self.jobs)
        return load

    def ai_available(self, j):
        key = providers.for_job(j).ID
        limit = providers.pool_limit(self.cfg, self.projects.get(j.get("project"), {}), key)
        return self.provider_load(key) < limit

    def schedule_note(self):
        if not self.linked or self.cfg["pause"] or self.chat_sync:
            return
        if sum(self.jobs[key]["state"] in AI for key in self.running) + len(self.dispatching) >= self.cfg["limit"]:
            return
        for key, j in self.jobs.items():
            if (not j.get("chatPending") or not self.ai_available(j) or key in self.running or
                    key in self.dispatching or j.get("dispatchPending") or
                    j["state"] in INACTIVE + ("inbox", "ready") or
                    j.get("stopRequested") or
                    time.monotonic() < self.chat_retry.get(key, 0)):
                continue
            stop = self.chat_sync[key] = threading.Event()
            threading.Thread(target=self.sync_note, args=(j, j["chatPending"][0], stop),
                             name="codex-status", daemon=True).start()
            return

    def build_busy(self):
        return self.distribution.busy or any(
            self.jobs[k]["state"] in ("testing", "packaging", "installing", "rollingback")
            or self.jobs[k].get("betaBuilding") for k in self.running)

    def build_count(self):
        return sum(self.jobs[key]["state"] in ("testing", "packaging") for key in self.running)

    def build_hold(self, free):
        count = self.build_count()
        if count >= BUILD_LIMIT:
            return f"已有 {count} 项测试或打包，任一项结束后继续"
        # Concurrent cold builds each need room for a private Swift cache and products.
        required = MIN_FREE + count * 512 * 2**20
        if free <= required:
            return f"磁盘可用空间需超过 {required / 2**30:g} GB，空间释放后自动继续"
        return ""

    def swift_jobs(self):
        # Give a lone build more cores. With four overlapping builds the
        # earliest can keep four jobs and each later build gets two.
        with self.lock:
            return 2 if self.build_count() > 1 else 4

    def report_tests(self, j, cached=False):
        # Polling live counters must not invalidate buttons, wake the scheduler or fill the journal.
        def report(phase, current, total):
            with self.lock:
                self.test_progress[j["id"]] = dict(phase=phase, current=current, total=total, cached=cached)
        return report

    def select(self):
        if self.cfg["pause"]:
            return
        workflow.schedule(self)
        active = [self.jobs[k] for k in self.running]
        # Builds use private export directories. Only installation, rollback and
        # main publication share a slot. An explicit beta build stays exclusive.
        beta = self.distribution.busy or any(x.get("betaBuilding") for x in active)
        testing = sum(x["state"] == "testing" for x in active)
        packaging = sum(x["state"] == "packaging" for x in active)
        releasing = any(x["state"] == "releasing" for x in active)
        replacing = any(x["state"] in ("installing", "rollingback") for x in active)
        ai = sum(x["state"] in AI for x in active) + len(self.chat_sync) + len(self.dispatching)
        holds = self.main_waits()
        # Expanding the installed review retains its place. Never replace a
        # different review, and release the slot on pause or failure.
        reserved = next((x["id"] for x in self.jobs.values() if x["kind"]=="nexus" and x.get("batch") and x["batch"]["manual"]
                         and batches.leader(x) == x["id"] and x["base"] == self.main
                         and x["state"] in ("verify","testing","packready","packaging","staged")), "")
        developing = [x for x in self.jobs.values() if x["id"] not in holds and not batches.parked(self, x)
                      and x["state"] in ("coding","verify","testing","packready","packaging")]
        order = {"rollback": -2, "release": -1, "staged": 0, "packready": 1, "verify": 2, "ready": 3, "inbox": 4}
        waiting = [x for x in self.jobs.values() if x["state"] in QUEUE and not x.get("dispatchPending")
                   and x["id"] == batches.leader(x) and x["id"] not in self.running
                   and x["id"] not in holds and not batches.parked(self, x) and not workflow.gathering(self,x)
                   and not lane.blocked(self,x)]
        if any(x["state"] in ("verify","packready") for x in waiting):
            build_available = not beta and not self.build_hold(shutil.disk_usage(self.home).free)
        else:
            build_available = False
        for j in sorted(waiting, key=lambda v: (v["state"] != "release", v.get("mergeOrder",0) if v["state"]=="release" else 0, not v["priority"], order[v["state"]], v["created"], v["id"])):
            s = j["state"]
            if j["kind"]=="dev" and s in ("verify","packready","staged","release"):
                if s=="verify" and build_available and testing<self.cfg["testLimit"]:
                    return j,"testing"
                if s=="packready" and not j.get("dependsOn") and build_available and packaging<self.cfg["packLimit"]:
                    return j,"packaging"
                if s=="staged" and not beta and not replacing and not releasing:
                    return j,"installing"
                if s=="release" and not releasing and not replacing and not beta:
                    return j,"releasing"
                continue
            if j.get("batch") and s in batches.READY and (j["base"] != self.main or self.problem
                    or self.warning or self.sync_requested or self.syncing or not self.synced):
                continue
            if s == "release":
                if not releasing and not replacing and not self.distribution.busy:
                    return j, "releasing"
            elif s == "staged":
                if reserved and reserved != j["id"]:
                    continue
                if (not beta and not replacing and not releasing and not self.dependency(j) and not j.get("dependsOn") and self.target and not self.problem and not self.sync_requested
                        and not self.syncing and j["base"]==self.main and not any(
                            x["kind"] == "nexus" and x["state"] in ("review","release","rollback") for x in self.jobs.values())):
                    return j, "installing"
            elif s=="rollback":
                if not beta and not replacing and not releasing:
                    return j,"rollingback"
            elif s == "packready":
                if batches.on_demand(self) and (self.sync_requested or self.syncing or not self.synced
                        or self.warning or self.problem or replacing or releasing or any(
                            x["kind"] == "nexus" and x["state"] in ("review","rollback","release")
                            for x in self.jobs.values())):
                    continue
                if (build_available and packaging < self.cfg["packLimit"]
                        and (not self.sync_remote or (not j.get("dependsOn") and j["base"] == self.main))):
                    return j, "packaging"
            elif s == "verify":
                if build_available and testing < self.cfg["testLimit"]:
                    return j, "testing"
            elif (j["id"] not in self.chat_sync and ai < self.cfg["limit"] and self.ai_available(j)
                  and (j["kind"] != "nexus" or not self.problem)):
                limit = self.projects[j["project"]].get("options",{}).get("parallel",4)
                if sum(a["project"] == j["project"] and a["state"] in AI for a in active) >= limit:
                    continue
                parent = self.dependency(j)
                if parent and not j.get("dependencyBase") and (
                        parent["state"] not in integration.CANDIDATE or not parent.get("sha")):
                    continue
                if s == "inbox":
                    return j, "planning"
                if not any(x["project"] == j["project"] and x["area"] == j["area"]
                           and x["id"] != j.get("dependsOn") and not (
                               (j["kind"] == "nexus" or j.get("workflow",{}).get("related")) and integration.paths(j) and integration.paths(x)
                               and not integration.related(j, x)) for x in developing):
                    return j, "coding"

    def dispatchPending(self):
        """Ask the dispatch AI to route each new requirement before it is scheduled."""
        if self.cfg["pause"]:
            return
        active = [self.jobs[k] for k in self.running]
        slots = self.cfg["limit"] - sum(x["state"] in AI for x in active) - len(self.chat_sync) - len(self.dispatching)
        if slots <= 0:
            return
        pending = sorted((j for j in self.jobs.values() if j.get("dispatchPending") and j["state"] in ("inbox", "ready")
                          and j["id"] not in self.running and j["id"] not in self.dispatching
                          and j["id"] not in self.chat_sync and not j.get("stopRequested")
                          and self.projects.get(j["project"], {}).get("kind") != "manual"
                          and not batches.parked(self, j) and not self.dependency(j)
                          and not workflow.gathering(self, j) and not lane.blocked(self,j)),
                         key=lambda j: (not j["priority"], j["created"], j["id"]))
        for j in pending:
            if slots <= 0:
                break
            key = providers.role(self.cfg, self.projects[j["project"]], "dispatch")[0]
            limit = providers.pool_limit(self.cfg, {}, key)
            if self.provider_load(key) >= limit:
                continue
            stop = self.dispatching[j["id"]] = threading.Event()
            slots -= 1
            threading.Thread(target=self.dispatch_job, args=(j, stop),
                             name="dispatch-" + j["id"], daemon=True).start()

    def dispatch_job(self, j, stop):
        try:
            if stop.is_set():
                raise p.Stopped()
            project = self.projects[j["project"]]
            result = providers.dispatch(self.cfg, project, j, self.context(j["project"]),
                                        j.get("attachments", []), stop=stop)
            chosen = result["provider"]
            with self.lock:
                providers.check_attachments(chosen, j.get("attachments", []))
                model = providers.model_for(self.cfg, project, chosen)
                name, by = providers.get(chosen).NAME, providers.get(result["by"]).NAME
                reason = result.get("reason", "")
                message = f"{by} 调度分派 → {name}" + (f" · {reason}" if reason else "")
                self.update(j, j["state"], message, provider=chosen, model=model,
                            dispatchPending=False, dispatchHint="", dispatchBy=result["by"],
                            dispatchByModel=result.get("byModel", ""), dispatchReason=reason, dispatchNote="")
        except p.Stopped:
            with self.lock:
                if not j.get("stopRequested"):
                    self.finish_stop(j, "paused")
        except Exception as exc:
            error = p.clean(str(exc)) or type(exc).__name__
            with self.lock:
                if not j.get("stopRequested"):
                    # An unavailable or invalid decision must never block the queue.
                    name = providers.get(providers.for_job(j).ID).NAME
                    self.update(j, j["state"], f"调度 AI 未能分派，沿用默认执行 AI {name} · {error[:160]}",
                                dispatchPending=False, dispatchHint="", dispatchBy="", dispatchByModel="",
                                dispatchReason="", dispatchNote=error[-300:])
        finally:
            with self.lock:
                if j.get("stopRequested"):
                    self.finish_stop(j, j["stopRequested"])
                self.dispatching.pop(j["id"], None)
                self.wake.set()

    def loop(self):
        while True:
            with self.lock:
                self.syncing, self.sync_requested = self.sync_requested, False
            if self.syncing:
                self.refresh(fetch=True)
            lane.scan(self)
            with self.lock:
                self.syncing = False
                if self.sync_requested:
                    continue
                self.migrate_outdated()
                if not self.sync_requested:
                    batches.schedule_one(self)
                if self.sync_requested:
                    continue
                self.wake.clear()
                self.schedule_note()
                self.dispatchPending()
                while chosen := self.select():
                    j, stage = chosen
                    stop = self.running[j["id"]] = threading.Event()
                    dev_message = {"testing":"正在核对需求提交和测试配置","packaging":"正在打包项目产物",
                                   "installing":"正在安装到项目独立目录","releasing":"正在复核验收提交和 GitHub 目标"}
                    if lane.platform(self,j):
                        dev_message["releasing"]="正在复测工作台并核对本地 main"
                    name = providers.for_job(j).NAME
                    self.update(j, stage, dev_message[stage] if j["kind"]=="dev" and stage in dev_message else
                                       {"planning":"正在迁移已有改动" if j.get("carry") else name+" 正在拆解需求",
                                        "coding":name+" 正在合并冲突" if j.get("conflicts") else name+" 正在独立目录执行",
                                        "installing":"备份并更新本机 Nexus","rollingback":"正在恢复上一安装版",
                                        "testing":"正在准备联合测试版" if j.get("batch") and not j["sha"] else "正在运行全部 Nexus 自动测试",
                                        "packaging":f"自动测试通过 {j.get('passed', 0)} 项，正在构建本机测试版",
                                        "releasing":"正在核对验收记录与正式版本"}[stage])
                    threading.Thread(target=self.execute, args=(j, stage, stop), daemon=True).start()
            self.wake.wait(4)


    def queue_repair(self, j, issue, error, *, manual=False):
        stage = issue["stage"]
        stages = list(dict.fromkeys([*used_repairs(j), stage]))
        label = "打包" if stage == "packaging" else "测试"
        cause = {"crash": "时 Swift 编译器崩溃", "compile": "时编译失败", "test": "未通过"}[issue["kind"]]
        message = label + cause + (f"，已按要求交给 {providers.for_job(j).NAME} 返修" if manual else "，已安排本环节首次自动返修")
        self.update(j, "ready", message, buildFailure=issue, manualRepair=manual,
                    origin="local" if manual else "auto", operation="repair",
                    diagnostic=repair_context(j, issue, error), fixStages=stages, fixes=len(stages),
                    error="", question="", passed=0, accepted="", artifact="", checksum="", releaseSHA="",
                    priorBuild=None, reused=[], testedSHA="", packageStamp=None, reviewPin="")

    def verification_failed(self, j, error, *, conflict=False):
        stage, kind = j["state"], p.build_error_kind(error)
        if j.get("batch"):
            with self.lock:
                if not j["batch"]["manual"] and not j.get("stopRequested") and (conflict or kind):
                    batches.split(self, j, "联合验证未通过，已拆分并保留独立测试结果 · " + error[:250], origin="auto")
                else:
                    self.update(j, "error", "联合构建未完成 · " + error[:180], error=error, resume="verify")
            return
        issue = None
        if kind and j.get("sha"):
            prior = j.get("buildFailure") or {}
            issue = dict(stage=stage, sha=j["sha"], kind=kind)
            repeated = all(prior.get(k) == v for k, v in issue.items())
            issue["count"] = prior["count"] + 1 if repeated else 1
            if not repeated and stage not in used_repairs(j):
                self.queue_repair(j, issue, error)
                return
        self.update(j, "error", "需要处理 · " + error[:180], error=error, resume="verify",
                    buildFailure=issue, diagnostic="", manualRepair=False, priorBuild=None)

    def execute(self, j, stage, stop):
        try:
            if stop.is_set():
                raise p.Stopped()
            if stage=="coding" and not acceptance.diagnose(self,j,stop):
                return
            if stage=="planning" and lane.platform(self,j) and not j.get("base"):
                _,issue=lane.inspect(setup.bound_folder(self.projects[j["project"]]))
                if issue:
                    with self.lock:
                        self.main_checks[j["id"]]=dict(problem=issue)
                        self.update(j,"inbox","等待本地 main 恢复 · "+issue)
                    return
            if stage=="releasing" and lane.platform(self,j):
                lane.publish(self,j,stop)
            elif (stage=="releasing" and j["kind"]=="nexus" and j.get("base")!=self.main
                  and self.sync_remote and self.synced and self.main and not self.problem and not self.warning
                  and not j.get("batch") and not j.get("releaseSHA") and not j.get("dependsOn")):
                # Original authorization covers only the reviewed build. Never push a new SHA with it.
                self.check_work(j)
                self.protect_commit(j)
                with self.lock:
                    self.migration(j,dict(work=str(self.work(j)),sha=j["sha"],base=j["base"]),self.update)
                    self.update(j,"inbox","main 已更新，迁移复测后需要重新验收",needsRecheck=True)
            elif j["kind"] != "nexus":
                profiles.run(self, j, stage, stop)
            elif stage == "planning":
                self.plan(j, stop)
            elif stage == "coding":
                self.code(j, stop)
            elif stage == "testing":
                self.validate(j, stop)
            elif stage == "packaging":
                self.package(j, stop)
            elif stage in ("installing","rollingback"):
                self.install(j, undo=stage=="rollingback")
            elif stage == "releasing":
                self.ship(j, stop)
        except p.Stopped:
            with self.lock:
                if not j.get("stopRequested"):
                    self.finish_stop(j, "paused")
        except Exception as exc:
            error = p.clean(str(exc)) or type(exc).__name__
            if stage in ("testing","packaging") and j["kind"] == "nexus" and j["state"] == stage:
                self.verification_failed(j, error[:3600], conflict=isinstance(exc, batches.Conflict))
                return
            error = error[-1600:]
            if stage=="releasing" and lane.platform(self,j):
                self.update(j,"review","本地合并已停止，保留原需求 · "+error[:180],error=error,
                            approval="",localTicket="",accepted="",mergeTested="",needsRecheck=True)
            elif j["kind"]=="dev" and stage=="releasing":
                self.update(j,"review","推送未核实，请核对后重新验收",error=error,accepted="",approval="")
            elif j["kind"]=="dev" and stage in ("testing","packaging","installing"):
                with self.lock:
                    if j.get("batch") and not j["batch"]["manual"] and not j.get("stopRequested"):
                        batches.split(self,j,"联合验证未通过，已拆分 · "+error[:160],origin="auto")
                    else:
                        self.update(j,"error","项目验证失败 · "+error[:180],error=error,resume="verify")
            elif stage == "releasing":
                if self.sync_remote and j.get("base")==self.main:
                    self.sync_requested = True
                self.update(j, "accepted", "正式发布未完成，请核对原因", error=error)
            else:
                self.update(j, "error", "需要处理 · "+error[:180], error=error, resume=RETRY[stage])
        finally:
            with self.lock:
                if j.get("stopRequested"):
                    self.finish_stop(j, j["stopRequested"])
                self.committing.discard(j["id"])
                self.test_progress.pop(j["id"], None)
                self.running.pop(j["id"], None)
                self.wake.set()

    def plan(self, j, stop):
        work = self.work(j)
        if not j["base"]:
            with self.lock:
                parent = self.dependency(j)
                if parent and (not parent.get("sha") or parent["state"] not in integration.CANDIDATE):
                    self.update(j, "inbox", "等待前置需求提交")
                    return
                base = parent["sha"] if parent else self.main
                source = self.work(parent) if parent else self.source
                self.update(j, "planning", "准备独立需求分支 · "+base[:8], base=base,
                            dependsOn=parent["id"] if parent else "", dependencyBase=base if parent else "",
                            source=str(self.repo if self.linked else source),
                            version=parent.get("version", self.revision) if parent else self.revision,
                            branch=self.branch(j))
        if self.linked:
            require(j["branch"] == self.branch(j), "分支编号异常")
            with self.tree_lock:
                release.link_task(self.repo, work, j["base"], j["branch"], stop)
        else:
            p.snapshot(Path(j["source"]), work, j["base"], j["branch"], stop)
        if old := j.get("carry"):
            conflicts, applied = integration.transplant(work, j["base"], old, stop, self.linked)
            if conflicts:
                if not applied:
                    self.update(j, "waiting", "已保留原提交，冲突需要人工核对",
                                question="无法自动合并以下文件，请确认保留方式。\n" + "\n".join(conflicts))
                    return
                self.update(j, "ready", f"三方合并后剩余 {len(conflicts)} 个冲突文件，已安排 {providers.for_job(j).NAME} 处理",
                            conflicts=conflicts,needsRecheck=True)
                return
            self.check_work(j)
            self.save_candidate(j, {}, migrated=True)
            return
        if j.get("plannedDependent"):
            self.update(j, "ready", "已准备关联需求基线，沿用原开发计划", plannedDependent=False)
            return
        result = self.ask(j, {"需求":j["request"], "补充":j["feedback"], "项目资料":j.get("context"),
                              "影响范围":integration.PLAN_HINT}, stop, plan=True, output=integration.PLAN)
        require(p.head(work, "HEAD") == j["base"], "规划阶段源码版本异常")
        if result["question"]:
            self.update(j, "waiting", "有一项需要补充", retryPolicy=False, **result)
        else:
            with self.lock:
                parent, overlap = integration.predecessor({**j, **result}, self.jobs)
                if parent and j.get("workflow",{}).get("related",True) and not j["sha"] and not j.get("dependsOn") and not p.git(work,"status","--porcelain"):
                    self.update(j, "inbox", f"与 {parent} 关联，等待其提交 · " + "、".join(overlap),
                                dependsOn=parent, plannedDependent=True, generation=j["generation"]+1,
                                base="", branch="", dependencyBase="", **result)
                else:
                    self.update(j, "ready", f"已拆解为 {len(result['steps'])} 步，等待开发", **result)

    def code(self, j, stop):
        data = {k:j.get(k) for k in ("request","feedback","title","steps","checks","summary","diagnostic","context")}
        if parent := self.jobs.get(j.get("dependsOn")):
            data["已依赖的需求"] = dict(id=parent["id"], title=parent["title"], summary=parent.get("summary"))
        if j.get("conflicts"):
            data["本轮合并要求"] = (
                "当前独立工作目录已包含三方合并结果，保留已自动合并的改动。仅解决冲突及必要的兼容修改。"
                "冲突标记从上到下依次是新基线、共同祖先、原需求。优先同时保留新基线功能和原需求目标。"
                "若入口已合并，在合并后的页面适配原有排版，不恢复重复入口。保留已有保存去向、配置、快捷键、"
                "深链及两侧测试。不得整文件选边、修改 Git 元数据、提交或执行构建。"
                "只在产品行为确实互斥时提出明确的选择题。移除全部冲突标记。"
                "summary 汇总最终功能和合并结果。提交号和文件名只作证据。")
            data["冲突文件"] = j["conflicts"]
            data["原提交"] = j["carry"]["sha"]
            data["新基线"] = j["base"]
            with self.lock:
                data["已发布需求"] = [x["title"] for x in self.jobs.values() if x.get("releaseSHA")==j["base"]]
        info = self.ask(j, data, stop)
        if info["question"]:
            self.update(j, "waiting", "需要补充要求", retryPolicy=False, **info)
            return
        self.save_candidate(j, info, migrated=bool(j.get("conflicts")))

    def save_candidate(self, j, info, *, approval="", migrated=False):
        """One commit path for new code, carried changes and local approval of the actual diff."""
        self.check_work(j)
        if j.get("conflicts"):
            integration.check_resolution(self.work(j), j["conflicts"])
        grant = approval or j.get("buildGrant", "")
        details = {k: info[k] for k in ("summary", "notes") if k in info}
        try:
            sha, files, stat = p.record_changes(self.work(j), j["base"], j["sha"] or j["base"],
                                              j["id"]+" "+j["title"], grant=grant, approving=bool(approval))
        except p.BuildReview as exc:
            message = "构建改动已变化，请重新核对" if approval else "构建改动已准备好，等待本机授权"
            self.update(j, "waiting", message, buildReview=exc.review, carry=None, conflicts=[], passed=0, retryPolicy=False, reviewPin="",
                        question=message+"。请在本机工作台查看差异并授权，或补充修改要求。",
                        accepted="", artifact="", releaseSHA="", error="", **details)
            return
        message = ("已授权构建改动并提交到本地分支" if approval else
                   "已处理合并冲突，等待全量复测" if j.get("conflicts") else
                   "原改动已完整应用，核对构建输入" if migrated else "改动已提交到本地需求分支")
        # Only a clean replay of the requested delta can carry the request to a new SHA.
        requested = (migrated and not approval and not j.get("conflicts") and j.get("reviewPin")
                     and j["reviewPin"] == (j.get("carry") or {}).get("sha"))
        self.update(j, "verify", message+" · "+sha[:8], sha=sha, files=files, stat=stat,
                    reviewPin=sha if requested else "",
                    passed=0, error="", question="", diagnostic="", manualRepair=False, buildFailure=None,
                    priorBuild=j.get("priorBuild") if migrated and not j.get("conflicts") and not approval else None,
                    testedSHA="", packageStamp=None, reused=[], runnerStamp=None, checksum="",
                    accepted="", artifact="", releaseSHA="", buildReview=None, buildGrant=grant, carry=None, conflicts=[], retryPolicy=False,
                    origin="local" if approval else "auto", operation="approveBuild" if approval else None,
                    rounds=j["rounds"]+1, **details)

    def regression_cases(self,j,work,sha):
        rows=batches.members(self,j) if j.get("batch") else [j]
        if self.linked and any(acceptance.software(x) for x in rows):
            cases=acceptance.regressions(work,j["base"],sha)
            for row in rows:
                if (acceptance.software(row) and row.get("returnCount",0)>=2 and
                        any(path.startswith("Sources/") and path.endswith(".swift") for path in row["files"])):
                    require(any(name.startswith(row["id"]+" ") for name in cases),
                            "FAIL: 连续打回后，请补充并运行以 "+row["id"]+" 和空格开头的缺陷回归用例")
            return cases
        return []

    def validate(self, j, stop):
        if j.get("batch") and not j["sha"]:
            batches.prepare(self, j, stop)
        if j.get("passed"):
            self.update(j, "testing", "重新验证当前提交，等待本轮测试结果", passed=0)
        self.check_work(j)
        require(shutil.disk_usage(self.home).free > MIN_FREE, "可用空间低于 1.5 GB，清理后可重试")
        work = self.build_work(j)
        required = self.regression_cases(j,work,j["sha"])
        with tempfile.TemporaryDirectory(prefix="nexus-build-", dir="/private/tmp") as td:
            build = Path(td)
            p.export_tree(work, build, j["sha"])
            keys = runner_cache.evidence(build, j["sha"]) if self.target else {}
            prior = j.get("priorBuild") or {}
            if j.get("batch") and not prior:
                # The leader's runner may still match the combined checkout. Never
                # transfer a pass count when the complete test inputs differ.
                pin = j["batchSource"]
                if pin.get("testedSHA") == pin["sha"]:
                    prior = pin
            cache = runner_cache.RunnerCache(self.home, j["id"])
            runner = cache.restore_migration(build, keys, prior)
            stamp = None
            def capture(binary):
                nonlocal stamp
                stamp = cache.capture(binary, keys["key"])
            reused = []
            if runner:
                stamp = dict(prior["runnerStamp"], key=keys["key"])
            if not required and runner and prior.get("passed") and keys["exact"] == stamp.get("exact"):
                passed = prior["passed"]
                reused.append("测试结果")
            else:
                if runner:
                    reused.append("测试程序")
                passed = p.test_build(build, runner=runner, stop=stop, jobs=self.swift_jobs(), required=required,
                                      progress=self.report_tests(j, bool(runner)),
                                      on_built=capture if keys and not runner else None)
                if runner and passed < prior["passed"]:
                    raise p.Invalid("复测通过项少于迁移前，请核对测试记录")
            if stamp:
                stamp.update(sha=j["sha"], exact=keys["exact"], runner=keys["runner"])
        if stop.is_set():
            raise p.Stopped()
        if j.get("batch"):
            with self.lock:
                require(passed >= max(x["batchSource"].get("passed") or 0 for x in batches.members(self, j)),
                        "联合验证通过项目数少于原构建，已停止打包")
        proof = dict(passed=passed, runnerStamp=stamp, testedSHA=j["sha"], regressionCount=len(required))
        pending = batches.needs_request(self, j)
        if not pending and (app := runner_cache.prior_app(self.home, j, keys, "bundle")):
            self.stage_candidate(j, str(app), prior["checksum"], keys, reused + ["签名包"], **proof)
            return
        message = "输入一致，沿用测试结果" if "测试结果" in reused else (
            "复用测试程序，全量复测通过" if runner else "自动测试通过")
        parent = self.dependency(j) if pending else None
        next_step = ("等待 " + parent["id"] + " 合入 main" if parent else
                     "等待自动准备单项验收" if pending and self.cfg.get("autoReview", True) else
                     "等待在功能验收中准备本机版本" if pending else "等待打包")
        self.update(j, "packready", f"{message} {passed} 项，{next_step}", reused=reused, **proof)

    def package(self, j, stop):
        # The next worker may start after a pause, restart or main update.
        require(not batches.needs_request(self, j), "请先在本机准备验收")
        require(j.get("passed") and j.get("sha") and j.get("testedSHA") == j["sha"],
                "待打包提交与测试记录不符，请重新测试")
        self.check_work(j)
        require(shutil.disk_usage(self.home).free > MIN_FREE, "可用空间低于 1.5 GB，清理后可重试")
        with tempfile.TemporaryDirectory(prefix="nexus-trial-", dir="/private/tmp") as td:
            build = Path(td)
            p.export_tree(self.build_work(j), build, j["sha"])
            keys = runner_cache.evidence(build, j["sha"]) if self.target else {}
            if app := runner_cache.prior_app(self.home, j, keys, "bundle"):
                self.stage_candidate(j, str(app), j["priorBuild"]["checksum"], keys, j.get("reused", []) + ["签名包"])
                return
            old = runner_cache.prior_app(self.home, j, keys, "binary")
            reuse = {}
            if old:
                reuse["binary"] = (old/"Contents/MacOS/NotchUsage", j["priorBuild"]["checksum"])
            app = p.package(build, trial=not self.target, stop=stop, jobs=self.swift_jobs(), **reuse)
            if stop.is_set():
                raise p.Stopped()
            stamp = j["sha"][:8]+"-"+uuid.uuid4().hex[:5]
            artifact, checksum = p.publish(app, self.home/"releases"/j["id"]/stamp)
        self.stage_candidate(j, artifact, checksum, keys, j.get("reused", []) + (["应用编译结果"] if old else []))

    def stage_candidate(self, j, artifact, checksum, keys, reused, **proof):
        package_stamp = dict(sha=j["sha"], binary=keys["binary"], bundle=keys["bundle"]) if keys.get("bundle") else None
        with self.lock:
            self.sync_requested = True
            message = "本机验收包已通过签名校验" + (" · 已复用" + "、".join(reused) if reused else "")
            self.update(j, "staged" if self.target else "review", message,
                        artifact=artifact, checksum=checksum, diagnostic="", buildFailure=None, error="",
                        packageStamp=package_stamp, priorBuild=None, rechecking=False, reused=reused,
                        accepted="", releaseSHA="", **proof)
            self.wake.set()

    def install(self, j, undo=False):
        require(not j.get("dependsOn"), "需等待前置需求发布后迁移并复测")
        require(self.target and j["passed"] and j["sha"])
        local = self.local
        if undo:
            require(local.get("sha")==j["sha"],"当前应用已更换，停止回退")
            app = Path(local["backup"])
            expected, checksum = local["hash"], local["before"]
        else:
            require(j["base"]==self.main,"main 已更新，需先复测")
            app = Path(j["artifact"])
            checksum = j["checksum"]
            expected = p.verify(self.target)
            require(expected in (j.get("expectedApp"), local.get("hash")),
                    "本机安装已被其他任务更新。核对后可选择按现有安装版重试")
        require(app.is_relative_to(self.home),"仅允许本机工作台管理的备份或构建")
        def prepared(backup, before):
            self.protect_commit(j)
            self.update(j,j["state"],"备份签名已核验，准备正常退出并重启 Nexus",
                        lastBackup=backup, previousHash=before)
        installed_at=time.time()
        backup,pid=installer.replace(app,self.target,self.home/"backups"/j["id"],
                                     expected,checksum,prepared)
        with self.lock:
            self.local=dict(job="" if undo else j["id"],sha="" if undo else j["sha"],
                            hash=checksum, before=expected, backup=backup)
            self.save("installed",self.local)
            if undo:
                self.cfg["pause"] = True
                self.save("settings",self.cfg)
                self.update(j,"paused","已回退并暂停调度，避免被下一项覆盖 · PID "+pid,
                            resume="staged",accepted="",error="")
            else:
                self.update(j,"review","本机 Nexus 已更新并启动 · PID "+pid, error="",installedAt=installed_at)

    def ship(self, j, stop):
        require(not j.get("dependsOn"), "前置需求尚未独立验收并合入 main")
        with self.lock:
            acceptance.require_runtime(batches.members(self,j) if j.get("batch") else [j])
        if j.get("batch"):
            batches.verify(self, j, releasing=True)
        else:
            self.check_work(j)
        partial = (j.get("batch") or {}).get("partial")
        minimum = partial["minimum"] if partial else j["passed"]
        require(j["accepted"] == j["sha"] and minimum > 0 and not self.problem, "缺少有效验收记录")
        if not partial:
            require(p.verify(Path(j["artifact"])) == j["checksum"], "验收包已变化")
        url = release.destination()
        if not j.get("releaseSHA"):
            require(j["base"] == self.main, "main 已变化，请更新后重新验收")
            dest = self.home / "tasks" / j["id"] / ("release-" + uuid.uuid4().hex[:8])
            sha = release.prepare(self.build_work(j), j["sha"], dest, j["number"])
            self.update(j, "releasing", "正式版本已准备，正在核对测试程序", releaseDir=str(dest), releaseSHA=sha)
        repo = Path(j["releaseDir"])
        cache = runner_cache.RunnerCache(self.home, j["id"])
        with tempfile.TemporaryDirectory(prefix="nexus-release-", dir="/private/tmp") as td:
            root = Path(td)
            p.export_tree(repo, root, j["releaseSHA"])
            runner = None if partial else cache.restore(root, j["sha"], j.get("runnerStamp"))
            self.update(j, "releasing", "测试程序校验通过，复用编译结果并全量复测" if runner
                        else "无可用缓存，重新编译并全量复测")
            required=self.regression_cases(j,repo,j["releaseSHA"])
            count = p.test_build(root, runner=runner, stop=stop, required=required,
                                 progress=self.report_tests(j, bool(runner)))
            baseline = "通过项独立测试时" if partial else "验收时"
            require(count >= minimum, f"发布复测只通过 {count} 项，少于{baseline}的 {minimum} 项，已停止推送")
        with self.lock:
            self.test_progress.pop(j["id"], None)
        self.update(j, "releasing", f"发布复测 {count} 项通过，检查远端并原子推送 main 与标签")
        self.protect_commit(j)
        release.push(repo, j["releaseSHA"], j["base"], j["number"], j["sha"], url)
        with self.lock:
            self.sync_requested = True
            self.update(j, "published", "已核实远端 main 与 v"+j["number"]+" · "+j["releaseSHA"][:8],
                        runnerStamp=None, **(dict(passed=count, testedSHA=j["releaseSHA"]) if partial else {}))
        cache.discard()

