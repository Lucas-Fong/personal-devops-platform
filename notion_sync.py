"""Per-project Notion pages. Only a locally bound data source can dispatch work."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import threading
import time
from urllib.parse import urlsplit
import uuid

from board import now, require, STOP_LABEL
import pipeline as p

VERSION = "2025-09-03"
INTERVAL = 60
PHASES = dict(inbox="待拆解", planning="拆解中", ready="排队中", coding="执行中", verify="等待测试",
              testing="测试中", packready="等待打包", packaging="打包中", staged="待安装", installing="安装中", waiting="等你补充",
              error="执行受阻", paused="已暂停", review="待验收", accepted="待推送", release="等待推送",
              releasing="发布复核中", published="已推送", archived="已归档", rollback="等待回退",
              rollingback="回退中", todo="待处理", doing="跟进中", done="已完成",
              shelved="已搁置", cancelled="已取消")
GROUPS = {"待处理": ("inbox", "ready", "todo"), "进行中": ("planning", "coding", "verify", "testing",
          "packready", "packaging", "staged", "installing", "release", "releasing", "rollback", "rollingback", "doing"),
          "等你补充": ("waiting",), "已暂停": ("paused", "shelved"), "执行受阻": ("error",), "待验收": ("review",),
          "待推送": ("accepted",), "已完成": ("published", "done"), "已归档": ("archived", "cancelled")}
STATES = {step: status for status, steps in GROUPS.items() for step in steps}
COMMANDS = ["草稿", "派发", "暂停", "继续", "补充并继续", "开始跟进", "记录进展", "提交验收", "已接收"]
FIELDS = {"需求": "title", "操作": "select", "执行状态": "select", "需求说明": "rich_text",
          "优先": "checkbox", "补充": "rich_text", "最新进展": "rich_text", "工作台编号": "rich_text"}
GUIDE = ("填写「需求」和「需求说明」，把「操作」选为「派发」。留空或草稿不会入队。"
         "操作变成「已接收」后查看「执行状态」和「最新进展」。后续反馈写入「补充」，再选「补充并继续」。"
         "请在本机工作台验收。Nexus 验收通过后自动复测并合并 main。")


def ident(value):
    value = str(value).strip()
    if "://" in value:
        parts = urlsplit(value)
        require(parts.scheme == "https" and parts.hostname in ("notion.so", "www.notion.so", "app.notion.com"),
                "请粘贴 Notion 项目页链接")
        value = parts.path.rstrip("/").split("/")[-1]
    hit = re.search(r"([0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})$", value)
    require(hit, "Notion 页面 ID 无效")
    return str(uuid.UUID(hit[1]))


def rich(value):
    return [{"type": "text", "text": {"content": value[i:i+1800]}} for i in range(0, len(value), 1800)]


def plain(parts):
    return "".join(x.get("plain_text", x.get("text", {}).get("content", "")) for x in parts)


def field(row, key):
    prop = row["properties"][key]
    typ = FIELDS[key]
    if typ == "select":
        return (prop[typ] or {}).get("name", "")
    return prop[typ] if typ == "checkbox" else plain(prop[typ])


def properties(values):
    result = {}
    for name, value in values.items():
        kind = FIELDS[name]
        if kind == "select":
            value = {"name": value}
        elif kind in ("title", "rich_text"):
            value = rich(value)
        result[name] = {kind: value}
    return result


def schema():
    props = {name: {typ: {}} for name, typ in FIELDS.items()}
    for key, choices in (("操作", COMMANDS), ("执行状态", GROUPS)):
        props[key]["select"]["options"] = [
            {"name": name, "color": ("green" if name in ("已完成", "已推送", "待验收") else
                                     "orange" if name in ("暂停", "已暂停", "等你补充") else
                                     "red" if name == "执行受阻" else "blue" if name in ("派发", "进行中") else "default")}
            for name in choices]
    return props


def api(path, method="GET", data=None):
    # ntn manages its own login. Do not read tokens, pass them to jobs or log request bodies.
    exe = Path.home()/".local/bin/ntn"
    if not exe.is_file():
        exe = Path("/opt/homebrew/bin/ntn")
    require(exe.is_file(), "找不到 Notion CLI，请先安装并登录 ntn")
    path, _, cursor = path.partition("?start_cursor=")
    args = [str(exe), "api", "/v1/" + path, "-X", method, "--notion-version", VERSION]
    if cursor:
        args.append("start_cursor==" + ident(cursor))
    if data is not None:
        args.extend(["-d", "@-"])
    try:
        result = subprocess.run(args, cwd=Path.home(), env=p.ENV, text=True, capture_output=True,
                                input=json.dumps(data, ensure_ascii=False) if data is not None else "",
                                timeout=35)
        if result.returncode:
            msg = result.stderr.lower()
            if "401" in msg or "unauthorized" in msg or "login" in msg:
                raise p.Invalid("请先在本机登录 Notion CLI（ntn login）")
            if "404" in msg or "403" in msg or "not_found" in msg:
                raise p.Invalid("Notion 未找到页面或没有访问权限，请核对链接和登录账号")
            raise p.Invalid("Notion 请求失败，请核对网络、页面权限和字段设置")
        return json.loads(result.stdout)
    except (ValueError, OSError, subprocess.TimeoutExpired) as e:
        raise p.Invalid("Notion 未返回有效响应，请稍后同步核对") from e


class Notion:
    def __init__(self, board, call=api):
        self.board, self.call = board, call
        self.status = {}
        self.guard = threading.Lock()
        self.wake = threading.Event()
        self.due = {}
        self.forced = set()
        self.template = {}
        saved = board.home / "notion-template.json"
        if saved.is_file():
            try:
                saved_ids = json.loads(saved.read_text())
                self.template = {k: ident(saved_ids[k]) for k in ("page", "source")}
            except (p.Invalid, OSError, ValueError, KeyError, TypeError):
                pass

    def pages(self, path, body=None):
        cursor = None
        while True:
            if body is None:
                response = self.call(path + ("?start_cursor="+ident(cursor) if cursor else ""))
            else:
                response = self.call(path, "POST", {**body, **({"start_cursor": cursor} if cursor else {})})
            yield from response["results"]
            if not response.get("has_more"):
                break
            cursor = response["next_cursor"]
            require(cursor, "Notion 分页响应不完整")

    def read_page(self, page):
        blocks = list(self.pages(f"blocks/{page}/children"))
        dbs, context, section = [], [], False
        for block in blocks:
            typ = block["type"]
            if typ == "child_database":
                dbs.append(ident(block["id"]))
            value = plain(block[typ].get("rich_text", [])).strip()
            if typ in ("heading_1", "heading_2", "heading_3"):
                section = value in ("项目背景", "项目配置")
            if section and value:
                context.append(value)
        knowledge = "\n".join(context)
        require(len(knowledge) <= 12000, "Notion 项目背景和配置合计超过 12000 字")
        return blocks, dbs, knowledge

    def bind(self, project, page, auto, create):
        blocks, dbs, knowledge = self.read_page(page)
        if create:
            require(not dbs, "该页面已有数据库，请直接绑定，或另选空白项目页")
            require(not any(b["type"] != "paragraph" or plain(b["paragraph"]["rich_text"]).strip()
                            for b in blocks) or all(h in knowledge.splitlines() for h in ("项目背景", "项目配置")),
                    "请提供独立的空白 Notion 项目页，以免改动其他内容")
            if not knowledge:
                guide = GUIDE if project["kind"]=="nexus" else GUIDE.split("Nexus")[0]
                if project["kind"] == "manual":
                    guide += " 手动跟进可选择「开始跟进」，在「补充」写好说明后选「记录进展」或「提交验收」。"
                lines = [("heading_2", "项目背景"), ("paragraph", project["background"]),
                         ("heading_2", "项目配置"), ("paragraph", project["config"]),
                         ("heading_2", "手机派发"), ("paragraph", guide)]
                if project["kind"] in ("dev","work"):
                    dev = project["kind"]=="dev"
                    lines.extend([("heading_2","验收与交付"), ("paragraph",
                        "按版本记录需求编号、测试结果、截图与验收结论。" if dev else
                        "按周期记录交付稿、引用来源和验收结论。"),
                        ("heading_2","版本与发布" if dev else "资料与口径"),
                        ("paragraph","记录发布版本、对应提交和更新说明。" if dev else "记录资料来源、统计区间和关键口径。"),
                        ("heading_2","项目决策与经验"), ("paragraph","记录日期、背景、决定和后续影响。")])
                children = [{"object": "block", "type": t, t: {"rich_text": rich(v)}} for t, v in lines]
                self.call(f"blocks/{page}/children", "PATCH", {"children": children})
            result = self.call("databases", "POST", {
                "parent": {"type": "page_id", "page_id": page}, "is_inline": True,
                "title": rich(project["name"] + " · 需求清单"), "initial_data_source": {"properties": schema()}})
            dbs = [ident(result["id"])]
            _, actual, knowledge = self.read_page(page)
            require(dbs == actual, "创建后未确认唯一需求清单，请稍后重新绑定原项目页")
        require(len(dbs) == 1, "项目页须直属且仅含一个独立需求库。新页面请选择「初始化并绑定」")
        db = dbs[0]
        meta = self.call("databases/"+db)
        require(ident(meta["parent"].get("page_id", "")) == page and len(meta["data_sources"]) == 1,
                "请使用项目页下的独立数据库，不支持引用视图或多数据源")
        source = ident(meta["data_sources"][0]["id"])
        require(source != self.template.get("source"), "请复制整张模板页，确保项目有独立的需求清单")
        spec = self.call("data_sources/"+source)
        require(not spec.get("in_trash") and ident(spec["parent"]["database_id"]) == db, "数据源已变化")
        for key, kind in FIELDS.items():
            prop = spec["properties"].get(key, {})
            require(prop.get("type") == kind, "缺少所需字段或类型不符 · "+key)
            if kind == "select":
                have = {item["name"] for item in prop[kind]["options"]}
                require(all(x["name"] in have for x in schema()[key][kind]["options"]), "选项不完整 · "+key)
        with self.board.lock:
            other = [x.get("binding", {}) for x in self.board.projects.values() if x["id"] != project["id"]]
            require(not any(x.get("source") == source or x.get("page") == page for x in other),
                    "该库已属于其他项目，不能重复绑定")
            binding = dict(page=page, db=db, source=source, auto=auto, enabled=True)
            prior = project.get("binding")
            require(not prior or prior["source"] == source, "已有历史关联，请建独立项目以保留原库对应关系")
            updated = dict(self.board.projects[project["id"]], binding=binding, knowledge=knowledge)
            updated.pop("setup", None)
            self.board.save_project(updated)
        self.reschedule(project["id"])
        return {"id": project["id"]}

    def control(self, data):
        key, op = data.get("project"), data["action"]
        board = self.board
        with board.lock:
            require(key in board.projects, "请选择项目")
            project = board.projects[key]
            binding = project.get("binding", {})
            if op == "syncNotion":
                require(binding.get("enabled"), "项目未连接")
                self.forced.add(key)
                self.wake.set()
                return {}
            if op == "linkJob":
                j = board.jobs.get(data.get("id"))
                require(binding.get("enabled") and j and j["project"] == key and not j.get("link")
                        and j["id"] not in board.purging
                        and not j.get("export") and j["rev"] == data.get("rev"), "当前任务不可关联")
                board.update(j, j["state"], "已请求同步此需求到本项目 Notion",
                             origin="local", operation="linkJob", export=True)
                self.forced.add(key)
                self.wake.set()
                return {}
        require(self.guard.acquire(blocking=False), "正在同步 Notion，请稍后重试")
        try:
            if op == "disconnect":
                require(binding, "项目未连接")
                with board.lock:
                    board.save_project(dict(board.projects[key], binding=dict(binding, enabled=False)))
                    self.status.pop(key, None)
                return {}
            page = str(data.get("page", "")).strip()
            parent = {"type":"workspace","workspace":True}
            if data.get("parent"):
                require(op=="provision" and not page, "新建知识库和关联已有页面只能选择一种")
                parent = {"type":"page_id","page_id":ident(data["parent"])}
                require(parent["page_id"] != self.template.get("page") and
                        all(p.get("binding",{}).get("page") != parent["page_id"] for p in board.projects.values()),
                        "请选择独立的上级页面，不要使用项目页或母版")
            if not page and op == "provision":
                require(not binding, "已有绑定，请直接连接原页面")
                page = project.get("setup")
                if not page:
                    # A timed-out create may have reached Notion. Do not repeat it automatically.
                    require("setup" not in project, "请在 Notion 核对上次新建结果，粘贴独立项目页链接后继续")
                    with board.lock:
                        board.save_project(dict(board.projects[key], setup=""))
                    created = self.call("pages", "POST", {"parent": parent,
                                        "properties": {"title":{"title":rich(project["name"]+" · 项目知识库")}}})
                    page = ident(created["id"])
                    with board.lock:
                        board.save_project(dict(board.projects[key], setup=page))
            page = ident(page)
            require(page != self.template.get("page"), "这是空白母版，请复制整页后绑定副本")
            require(not binding or binding["page"] == page, "此项目已经关联其他页面")
            require(not binding or op != "provision", "请勿重复初始化")
            require(not any(x.get("binding", {}).get("page") == page and x["id"] != key
                            for x in list(board.projects.values())), "页面已绑定其他项目")
            # A database create can succeed before its response reaches the client.
            # On a known setup page, verify and reuse that database instead of creating a second one.
            create = op == "provision"
            if create and project.get("setup")==page:
                _, dbs, _ = self.read_page(page)
                create = not dbs
            return self.bind(project, page, data.get("auto") is True, create)
        finally:
            self.guard.release()

    @staticmethod
    def progress(j, warning=""):
        detail = j.get("question") or j.get("summary") or j["events"][-1]["msg"]
        if j["state"] in ("review", "accepted"):
            if j.get("betaBuilding"):
                detail = "正在本地打包内测 DMG"
            elif j.get("betaError"):
                detail = "内测打包未完成，请在本机查看原因"
            elif j.get("beta") and j["beta"]["sha"] == j["sha"]:
                detail = "已生成本地内测包 " + j["beta"]["name"] + "，未上传"
        if j["state"] in ("release", "releasing", "published"):
            detail = j["events"][-1]["msg"]
        if j.get("error"):
            detail = "合并未完成，请在本机核对" if j["state"] == "accepted" else "请在本机查看错误详情"
        if j.get("stopRequested"):
            detail = "正在" + STOP_LABEL[j["stopRequested"]] + "，等待当前环节停止"
        elif j["state"] == "shelved":
            detail = "已搁置 · 可在工作台「已搁置」中恢复"
        elif j["state"] == "cancelled":
            detail = "已取消 · 保留已有记录，不再执行"
        elif PHASES[j["state"]] != STATES[j["state"]]:
            detail = PHASES[j["state"]] + " · " + detail
        status = "执行受阻" if j["state"] == "accepted" and j.get("error") else STATES[j["state"]]
        return {"工作台编号": j["id"], "执行状态": status,
                "最新进展": p.clean((warning + "\n" if warning else "") + detail)[:1600]}

    @staticmethod
    def command(row):
        operation = field(row, "操作")
        value = field(row, "补充").strip() if operation in ("补充并继续", "记录进展", "提交验收") else ""
        return operation, value, hashlib.sha256((operation+"\n"+value).encode()).hexdigest()

    def requirement_in_trash(self, job, row=None):
        link = job["link"]
        binding = self.board.projects[job["project"]].get("binding", {})
        require(binding.get("enabled") and binding["source"] == link["source"], "请核对原项目的 Notion 连接")
        page = ident(link["page"])
        if row is None:
            row = self.call("pages/" + page)
        require(ident(row["id"]) == page and ident(row["parent"].get("data_source_id")) == link["source"]
                and field(row, "工作台编号") == job["id"], "Notion 记录已移动或编号有变化，已停止删除")
        return bool(row.get("in_trash") or row.get("archived"))

    def trash_requirement(self, job):
        if not self.requirement_in_trash(job):
            path = "pages/" + ident(job["link"]["page"])
            try:
                result = self.call(path, "PATCH", {"in_trash": True})
            except p.Invalid:
                # The write may have completed despite a timeout. Never replay blindly.
                result = self.call(path)
            require(self.requirement_in_trash(job, result), "未确认 Notion 需求已移到回收站，请核对后重试")

    def receive(self, project, row):
        board = self.board
        source = project["binding"]["source"]
        page = ident(row["id"])
        code = field(row, "工作台编号")
        command, feedback, digest = self.command(row)
        # An editor can move, cancel or rewrite a request while a paged query is in flight.
        # Verify the live page before committing a new command to the scheduler.
        fresh = None
        if command in COMMANDS and command not in ("已接收", "草稿"):
            fresh = self.call("pages/"+page)
            require(not fresh.get("archived") and not fresh.get("in_trash")
                    and ident(fresh["parent"].get("data_source_id")) == source, "需求已移出此库")
            if any(field(row, key) != field(fresh, key) for key in FIELDS):
                return
        warning = ""
        with board.lock:
            j = next((v for v in board.jobs.values() if v.get("link", {}).get("page") == page), None)
            if j is None:
                # A copied or moved row with an old ID must never claim an unrelated local job.
                if code or command != "派发" or hashlib.sha256(page.encode()).hexdigest() in board.deleted.values():
                    return
                request = "\n".join(filter(None, [field(row, "需求").strip(), field(row, "需求说明").strip()]))
                if not field(row, "需求").strip() or len(request) > 8000:
                    warning = "请填写需求标题，标题和说明合计最多 8000 字"
                    values = {"执行状态": "等你补充", "最新进展": warning}
                else:
                    link = dict(source=source, page=page, command=digest)
                    created = board.change(dict(action="add", project=project["id"], text=request,
                                                urgent=field(row, "优先")), remote=link)
                    j = board.jobs[created["id"]]
            if j:
                require(j["project"] == project["id"] and j["link"]["source"] == source
                        and (not code or code == j["id"]), "页面或编号已被改动，停止回写该记录")
                if command == "已接收" and digest != j["link"]["command"]:
                    j["link"]["command"] = digest
                    board.save(j["id"], j)
                elif digest != j["link"]["command"]:
                    action = {"暂停":"pause", "继续":"resume", "补充并继续":"feedback",
                              "开始跟进":"begin", "记录进展":"note", "提交验收":"deliver"}.get(command)
                    auto = project["binding"]["auto"]
                    if action and j["state"] in ("shelved", "cancelled"):
                        warning = "该需求已取消，无法继续" if j["state"] == "cancelled" else "请先在工作台恢复此需求"
                    elif action in ("begin", "note", "deliver") and j["kind"] != "manual":
                        warning = "该操作仅适用于手动跟进项目"
                    elif action and not auto and action != "pause" and j["kind"] != "manual":
                        warning = "项目仅接收，请在本机执行"
                    elif action in ("feedback", "note", "deliver") and not feedback:
                        warning = "请填写「补充」后再继续"
                    elif action == "resume" and j["state"] != "paused":
                        warning = "只能继续已暂停的任务"
                    elif action == "feedback" and j["state"] not in ("waiting", "review", "paused", "error", "doing", "todo"):
                        warning = "请先暂停，或在等你补充、待验收时反馈"
                    elif action and j["state"] in ("rollback", "rollingback", "installing", "release", "releasing"):
                        warning = "本机操作期间不接收远程指令"
                    elif action:
                        try:
                            # Store the consumed operation with the transition in the same SQLite record.
                            previous = j["link"]
                            j["link"] = dict(previous, command=digest, warning="")
                            board.change(dict(action=action, id=j["id"], rev=j["rev"], text=feedback),
                                         origin="notion")
                        except p.Invalid as e:
                            j["link"] = previous
                            warning = str(e)
                    # Never queue an invalid command to be executed later without the user's knowledge.
                    j["link"].update(command=digest, warning=warning)
                    board.save(j["id"], j)
                values = self.progress(j, j["link"].get("warning", ""))
        changed = {name: v for name, v in values.items() if field(row, name) != v}
        acknowledge = j and command in COMMANDS and command not in ("草稿", "已接收")
        if changed or acknowledge:
            latest = fresh or self.call("pages/"+page)
            require(not latest.get("archived") and not latest.get("in_trash")
                    and ident(latest["parent"].get("data_source_id")) == source
                    and field(latest,"工作台编号") == code, "远端记录已移动或编号变更")
            if self.command(latest)[2] != digest:
                return
            if acknowledge:
                changed["操作"] = "已接收"
            self.call("pages/"+page, "PATCH", {"properties": properties(changed)})

    def outgoing(self, project, rows):
        board = self.board
        source = project["binding"]["source"]
        with board.lock:
            local = [j for j in board.jobs.values() if j["project"] == project["id"] and j.get("export")]
        for j in local:
            matches = [row for row in rows if field(row, "工作台编号") == j["id"]]
            if matches:
                require(len(matches) == 1 and j.get("sendingTo") == source, "编号重复，未自动认领 Notion 记录")
                row = matches[0]
                require(field(row, "需求说明") == j["request"], "待核实记录的内容已变化")
            else:
                with board.lock:
                    require(not j.get("sendingTo"), "上次创建尚未确认，请检查项目库，已阻止重复创建")
                    j["sendingTo"] = source
                    board.save(j["id"], j)
                    values = {"需求": j["title"], "需求说明": j["request"], "优先": j["priority"],
                              **self.progress(j)}
                row = self.call("pages", "POST", {"parent": {"type":"data_source_id", "data_source_id":source},
                                                  "properties": properties(values)})
            require(ident(row["parent"].get("data_source_id")) == source, "新页面不在指定需求库")
            with board.lock:
                j.update(link=dict(source=source, page=ident(row["id"]), command=self.command(row)[2]),
                         export=False)
                board.save(j["id"], j)

    def sync(self, key):
        board = self.board
        with board.lock:
            project = board.projects[key]
            binding = project["binding"]
            if not binding["enabled"]:
                return
            self.status[key] = dict(self.status.get(key, {}), busy=True)
        try:
            _, dbs, knowledge = self.read_page(binding["page"])
            require(dbs == [binding["db"]], "项目页下的需求库已变化，停止同步")
            source = binding["source"]
            rows = list(self.pages(f"data_sources/{source}/query", {"page_size": 100}))
            require(all(ident(r["parent"].get("data_source_id")) == source and
                        not r.get("in_trash") and not r.get("archived") for r in rows), "记录来源异常，停止同步")
            with board.lock:
                if knowledge != board.projects[key].get("knowledge"):
                    board.save_project(dict(board.projects[key], knowledge=knowledge))
            errors = []
            for row in rows:
                try:
                    self.receive(project, row)
                except p.Invalid as e:
                    errors.append(str(e))
            self.outgoing(project, rows)
            with board.lock:
                self.status[key] = {"time": now(), "error": " · ".join(errors[:3])}
        except Exception as e:
            with board.lock:
                self.status[key] = {"error": str(e) if isinstance(e, p.Invalid) else "同步失败，请检查独立项目页和需求库字段"}

    def reschedule(self, key):
        with self.board.lock:
            self.due.pop(key, None)
            self.wake.set()

    def ready(self, instant):
        # A manual refresh of one library must never wake every other library.
        return [key for key, pr in self.board.projects.items() if pr.get("binding",{}).get("enabled")
                and (key in self.forced or (pr.get("options",{}).get("interval",INTERVAL)
                                           and self.due.get(key,0) <= instant))]

    def loop(self):
        while True:
            self.wake.clear()
            with self.board.lock:
                keys = self.ready(time.time())
            for key in keys:
                with self.guard:
                    with self.board.lock:
                        if key not in self.ready(time.time()):
                            continue
                        self.forced.discard(key)
                        interval = self.board.projects[key].get("options",{}).get("interval",INTERVAL)
                        if interval:
                            self.due[key] = time.time()+interval
                    self.sync(key)
            # Wake regularly after a Mac sleep, even for long per-project intervals.
            with self.board.lock:
                pending = [due for k,due in self.due.items()
                           if self.board.projects[k].get("binding",{}).get("enabled")]
            delay = max(.5, min(10, min(pending)-time.time())) if pending else 10
            self.wake.wait(delay)
