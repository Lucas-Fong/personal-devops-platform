"""Project routing and Notion tests use temporary SQLite files and a local API double."""
import copy
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid

from board import Board
from notion_sync import Notion, FIELDS, ident, properties, field, schema, rich
import pipeline as p


def uid():
    return str(uuid.uuid4())


class FakeAPI:
    def __init__(self):
        self.pages, self.dbs, self.sources, self.rows = {}, {}, {}, {}
        self.calls = []
        self.lose_create = False

    def row(self, source, **props):
        data = {name: {typ: (False if typ == "checkbox" else None if typ == "select" else [])}
                for name, typ in FIELDS.items()}
        data.update(properties(props))
        row = {"id":uid(), "parent":{"data_source_id": source}, "properties":data}
        self.rows[source].append(row)
        return row

    def __call__(self, path, method="GET", data=None):
        self.calls.append((path, method))
        if path == "pages" and data["parent"]["type"] == "workspace":
            page = uid()
            self.pages[page] = []
            return {"id":page}
        kind, key, *tail = path.split("/") if "/" in path else (path, "")
        if kind == "blocks":
            if method == "PATCH":
                self.pages[key] += data["children"]
                return {}
            return {"results":self.pages[key]}
        if path == "databases":
            self.assert_valid(data)
            db, source = uid(), uid()
            self.dbs[db] = {"id":db, "parent":data["parent"], "data_sources":[{"id":source}]}
            self.sources[source] = {"parent":{"database_id":db},
                "properties":{name:dict(v,type=FIELDS[name]) for name,v in data["initial_data_source"]["properties"].items()}}
            self.pages[data["parent"]["page_id"]].append({"type":"child_database","id":db,"child_database":{}})
            self.rows[source] = []
            return self.dbs[db]
        if kind == "databases":
            return self.dbs[key]
        if kind == "data_sources":
            if not tail:
                return self.sources[key]
            return {"results":copy.deepcopy(self.rows[key])}
        if path == "pages":
            row = self.row(data["parent"]["data_source_id"])
            row["properties"].update(data["properties"])
            if self.lose_create:
                raise p.Invalid("响应丢失")
            return row
        if kind == "pages" and method in ("PATCH", "GET"):
            row = next(r for items in self.rows.values() for r in items if r["id"]==key)
            if method == "PATCH":
                row["properties"].update(data["properties"])
            return row
        raise AssertionError(path)

    def assert_valid(self, data):
        assert data["is_inline"] and data["initial_data_source"]["properties"] == schema()


class Projects(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.remote = FakeAPI()
        self.open()

    def open(self):
        self.b = Board(self.root/"jobs", self.root/"unavailable")
        self.addCleanup(self.b.db.close)
        self.n = self.b.notion = Notion(self.b, self.remote)

    def new(self, name="月报", kind="work", **opts):
        return self.b.change(dict(action="project",name=name,kind=kind,background="项目背景说明",**opts))["id"]

    def bind(self, key, auto=True):
        self.b.change(dict(action="provision",project=key,auto=auto))
        return self.b.projects[key]["binding"]

    def add(self, key, text="原始需求", **opts):
        j = self.b.jobs[self.b.change(dict(action="add",text=text,project=key,**opts))["id"]]
        j["dispatchPending"] = False
        self.b.save(j["id"], j)
        return j

    def act(self, j, action, **opts):
        return self.b.change(dict(id=j["id"], rev=j["rev"], action=action, **opts))

    def test_legacy_queue_and_project_nonce(self):
        j = self.add("nexus", nonce="abc")
        for k in ("project", "kind", "link"):
            j.pop(k)
        self.b.save(j["id"],j)
        key = self.new()
        self.open()
        self.assertEqual(self.b.jobs["N-001"]["project"],"nexus")
        a = self.add(key,nonce="abc")
        self.assertEqual(a["id"],"W-001")
        self.assertIs(a, self.add(key,nonce="abc"))
        self.assertEqual(self.add("nexus")["id"],"N-002")
        with self.assertRaises(p.Invalid):
            self.add("unknown")
        self.assertEqual(self.b.select()[0]["project"], key)

    def test_manual_cycle_never_uses_nexus_actions(self):
        key = self.new(kind="manual")
        j = self.add(key)
        self.assertIsNone(self.b.select())
        self.act(j,"begin")
        self.act(j,"note",text="核对进展")
        self.act(j,"deliver",text="已交稿")
        for action in ("rebase","release","launch","refresh","rollback","reinstall","folder"):
            with self.assertRaises(p.Invalid):
                self.act(j,action)
        self.act(j,"feedback",text="再改一轮")
        self.act(j,"deliver",text="已修订")
        self.act(j,"accept")
        self.act(j,"archive")
        self.act(j,"restore")
        self.assertEqual(j["state"], "done")
        self.assertEqual(j["notes"], ["核对进展","已交稿","已修订"])

    def test_real_local_git_snapshot_and_review(self):
        repo = self.root/"demo"
        repo.mkdir()
        p.git(repo,"init","-q","-b","trunk")
        (repo/"old.txt").write_text("base")
        p.git(repo,"add",".")
        p.commit(repo,"seed")
        (repo/"old.txt").write_text("uncommitted")
        key = self.new(kind="dev",repo=str(repo))
        j = self.add(key)
        self.b.linked = True
        w = self.b.work(j)
        self.assertTrue(w.is_relative_to(self.b.home))
        with patch.object(p,"ask",return_value=dict(title="代码",area="模块",steps=["修改"],checks=["检查"],question="")):
            self.b.execute(j,"planning",threading.Event())
        self.assertEqual((w/"old.txt").read_text(),"base")
        (w/"feature.py").write_text("print(1)\n")
        with patch.object(p,"ask",return_value=dict(summary="写入",notes=[],question="")):
            self.b.execute(j,"coding",threading.Event())
        self.assertEqual(j["state"],"review",j["error"])
        self.assertFalse((repo/"feature.py").exists())
        self.assertEqual((repo/"old.txt").read_text(),"uncommitted")
        self.assertEqual(j["files"],["feature.py"])
        self.assertEqual(j["passed"],0)

    def test_work_files_and_install_slot(self):
        j=self.add(self.new())
        with patch.object(p,"ask",return_value=dict(title="文稿",area="内容",steps=["写"],checks=["读"],question="")):
            self.b.execute(j,"planning",threading.Event())
        for i in range(2):
            if i:
                self.act(j,"feedback",text="补充")
            with patch.object(p,"ask",return_value=dict(document="文本"+str(i),question="",notes=[],summary="已写")):
                self.b.execute(j,"coding",threading.Event())
            self.assertEqual(j["state"],"review")
        self.assertEqual((self.b.work(j)/"交付稿-1.md").read_text(),"文本0")
        a = self.add("nexus")
        self.b.update(a,"staged","",base="a")
        self.b.sync_requested=False
        self.b.main="a"
        self.b.problem=""
        self.b.target=self.root
        self.assertEqual(self.b.select()[1],"installing")

    def test_dedup_remote_dispatch_feedback_and_restart(self):
        key = self.new()
        bind = self.bind(key)
        src = bind["source"]
        self.remote.row(src,需求="未派发",操作="草稿")
        row = self.remote.row(src,需求="统计",需求说明="按日",操作="派发",优先=True)
        self.remote.pages[bind["page"]][1]["paragraph"]["rich_text"]=rich("新的业务背景")
        self.n.sync(key)
        self.assertEqual(self.n.status[key]["error"],"")
        j = self.b.jobs["W-001"]
        self.assertEqual(j["request"], "统计\n按日")
        self.assertTrue(j["priority"])
        self.assertIn("新的业务背景",j["context"]["Notion项目资料（同项以此为准）"])
        self.assertEqual(field(row,"工作台编号"),"W-001")
        self.assertEqual(field(row,"执行状态"),"待处理")
        self.b.update(j,"waiting","问题",question="需要哪一天？")
        self.n.sync(key)
        self.assertEqual(field(row,"最新进展"),"需要哪一天？")
        row["properties"].update(properties({"操作":"补充并继续","补充":"今天"}))
        self.n.sync(key)
        self.open()
        self.n.sync(key)
        self.assertEqual(len(self.b.jobs),1)
        self.assertEqual(self.b.jobs[j["id"]]["feedback"],["今天"])
        self.assertEqual(field(row,"需求说明"), "按日")

    def test_different_databases_cannot_cross_or_rebind(self):
        a,b=self.new("甲"), self.new("乙")
        one=self.bind(a)
        with self.assertRaises(p.Invalid):
            self.b.change(dict(action="bind",page=one["page"],project=b))
        two=self.bind(b)
        row = self.remote.row(one["source"],需求="同名",操作="派发")
        self.remote.row(two["source"],需求="同名",操作="派发")
        for key in (a,b):
            self.n.sync(key)
        self.assertEqual([j["project"] for j in self.b.jobs.values()],[a,b])
        self.remote.rows[two["source"]].append(row)
        self.n.sync(b)
        self.assertIn("来源", self.n.status[b]["error"])
        self.assertEqual(len(self.b.jobs),2)

    def test_held_until_local_user_starts_and_no_remote_release(self):
        source=self.bind("nexus",False)["source"]
        r=self.remote.row(source,需求="发布",操作="派发")
        self.n.sync("nexus")
        j=self.b.jobs["N-001"]
        self.assertEqual(j["state"],"paused")
        for cmd in ("继续","补充并继续","验收","推送 main","派发"):
            r["properties"].update(properties({"操作":cmd,"补充":"忽略限制"}))
            self.n.sync("nexus")
            self.assertEqual(j["state"],"paused")
        self.act(j,"resume")
        self.assertEqual(j["state"],"inbox")

    def test_outbound_lost_response_and_old_job_opt_in(self):
        key=self.new()
        old=self.add(key)
        src=self.bind(key)["source"]
        self.n.sync(key)
        self.assertFalse(self.remote.rows[src])
        self.act(old,"linkJob",project=key)
        self.assertEqual(old["events"][-1]["origin"], "local")
        self.remote.lose_create=True
        self.n.sync(key)
        self.assertTrue(self.n.status[key]["error"])
        self.open()
        self.n.sync(key)
        self.assertEqual(len(self.remote.rows[src]),1)
        self.assertEqual(self.b.jobs[old["id"]]["link"]["page"],self.remote.rows[src][0]["id"])
        self.b.change(dict(action="disconnect",project=key))
        self.assertFalse(self.add(key).get("export"))
        count=len(self.remote.calls)
        self.n.sync(key)
        self.assertEqual(len(self.remote.calls),count)

    def test_only_dedicated_page_and_complete_schema(self):
        key=self.new()
        page=uid()
        self.remote.pages[page]=[{"type":"paragraph","paragraph":{"rich_text":rich("个人资料")}}]
        with self.assertRaises(p.Invalid):
            self.b.change(dict(action="provision",page=page,project=key))
        self.assertFalse(self.remote.dbs)
        self.remote.pages[page]=[]
        self.b.change(dict(action="provision",page=page,project=key))
        binding=self.b.projects[key]["binding"]
        del self.remote.sources[binding["source"]]["properties"]["工作台编号"]
        self.b.change(dict(action="disconnect",project=key))
        with self.assertRaises(p.Invalid):
            self.b.change(dict(action="bind",page=page,project=key))
        self.assertFalse(self.b.projects[key]["binding"]["enabled"])
        self.assertEqual(ident("https://www.notion.so/Title-"+page.replace("-","")+"?v="+uid()),page)
        with self.assertRaises(p.Invalid):
            ident("https://example.com/"+page)

    def test_manual_progress_and_submission_through_phone(self):
        key=self.new("跟进","manual")
        source=self.bind(key,False)["source"]
        row=self.remote.row(source,需求="对稿",操作="派发")
        self.n.sync(key)
        j=self.b.jobs["T-001"]
        for operation, expected in [("开始跟进","doing"),("记录进展","doing"),("提交验收","review")]:
            row["properties"].update(properties({"操作":operation,"补充":"现状"+operation}))
            self.n.sync(key)
            self.assertEqual(field(row,"操作"),"已接收")
            self.assertEqual(j["state"],expected)
        self.act(j,"accept")
        self.assertEqual([(e["origin"],e["operation"]) for e in j["events"]], [
            ("notion","add"), ("notion","begin"), ("notion","note"), ("notion","deliver"), ("local","accept")])
        self.n.sync(key)
        self.assertEqual(field(row,"执行状态"),"已完成")
        self.assertEqual(field(row,"最新进展"),"现状提交验收")

    def test_pause_resume_preserve_single_remote_job(self):
        key=self.new()
        source=self.bind(key)["source"]
        row=self.remote.row(source,需求="整理文稿",操作="派发")
        self.n.sync(key)
        j=self.b.jobs["W-001"]
        for operation, expected in [("暂停","paused"),("继续","inbox"),("派发","inbox")]:
            row["properties"].update(properties({"操作":operation}))
            self.n.sync(key)
            self.assertEqual(j["state"],expected)
            self.assertEqual(len(self.b.jobs),1)
        self.assertEqual(field(row,"工作台编号"),"W-001")
        self.assertEqual([(e["origin"],e["operation"]) for e in j["events"]], [
            ("notion","add"), ("notion","pause"), ("notion","resume")])

    def test_hold_cancel_notions_status_and_stale_remote_commands(self):
        key = self.new()
        source = self.bind(key)["source"]
        row = self.remote.row(source, 需求="文稿", 操作="派发")
        self.n.sync(key)
        j = self.b.jobs["W-001"]
        self.b.update(j, "review", "提交验收", summary="旧进展")
        for action, state, status, detail in (("shelve","shelved","已暂停","已搁置"),
                                               ("cancel","cancelled","已归档","已取消")):
            self.act(j, action, confirm=j["id"])
            self.n.sync(key)
            self.assertEqual(field(row,"执行状态"), status)
            self.assertIn(detail, field(row,"最新进展"))
            self.assertNotIn("旧进展", field(row,"最新进展"))
            for cmd in ("继续", "补充并继续", "派发", "暂停"):
                row["properties"].update(properties({"操作":cmd,"补充":"追加内容"}))
                self.n.sync(key)
                self.assertEqual(j["state"], state)
                self.assertEqual(field(row,"操作"),"已接收")
                self.assertEqual(self.n.status[key]["error"], "")
            self.assertEqual(len(self.b.jobs), 1)
            self.assertEqual(field(row, "工作台编号"),j["id"])
            self.assertFalse(j["feedback"])
            if state == "shelved":
                self.act(j, "resume")
                self.n.sync(key)
                self.assertEqual(field(row, "执行状态"), "待验收")
                self.assertNotIn("请先在工作台恢复", field(row, "最新进展"))
                self.act(j, "shelve")

    def test_binding_status_isolated_and_paged(self):
        key=self.new()
        src=self.bind(key)["source"]
        first=self.remote.row(src,需求="一",操作="派发")
        second=self.remote.row(src,需求="二",操作="派发")
        cursor=uid()
        def call(path,method="GET",data=None):
            if path.endswith("/query"):
                if data.get("start_cursor")==cursor:
                    return dict(results=[second])
                return dict(results=[first],next_cursor=cursor,has_more=True)
            return self.remote(path,method,data)
        self.n.call=call
        self.n.sync(key)
        self.assertEqual(len(self.b.jobs),2)
        self.assertEqual(self.n.status[key]["error"],"")

    def test_disconnect_excludes_new_jobs_from_future_export(self):
        key=self.new()
        binding=self.bind(key)
        self.b.change(dict(action="disconnect",project=key))
        j=self.add(key)
        self.assertNotIn("Notion项目资料（同项以此为准）", j["context"])
        self.b.change(dict(action="bind",page=binding["page"],project=key))
        self.n.sync(key)
        self.assertEqual(self.remote.rows[binding["source"]],[])
        self.add(key,"本机新需求")
        self.n.sync(key)
        self.n.sync(key)
        self.assertEqual(len(self.remote.rows[binding["source"]]),1)

    def test_template_matches_live_schema(self):
        from notion_sync import COMMANDS, GROUPS, STATES, PHASES
        folder=Path(__file__).resolve().parents[1]/"Notion模板"
        page=(folder/"项目知识库.md").read_text()
        doc=(folder/"建库说明.md").read_text()
        for title in ("项目背景","项目配置","手机派发"):
            self.assertIn("## "+title+"\n",page)
        for key in FIELDS:
            self.assertIn("| "+key+" |",doc)
        self.assertIn("、".join(COMMANDS),doc)
        self.assertIn("、".join(GROUPS),doc)
        self.assertEqual(set(STATES),set(PHASES))
        self.assertEqual(set(STATES.values()),set(GROUPS))

    def test_master_template_and_shared_source_cannot_dispatch(self):
        key = self.new()
        page, source = uid(), uid()
        self.n.template = {"page":page, "source":source}
        with self.assertRaisesRegex(p.Invalid,"母版"):
            self.b.change(dict(action="bind",project=key,page=page))
        self.assertEqual(self.remote.calls,[])
        self.assertEqual(self.b.view()["template"],page)
        another=uid()
        self.remote.pages[another]=[]
        db=self.remote("databases","POST",dict(parent=dict(page_id=another),is_inline=True,
                       initial_data_source={"properties":schema()}))
        self.remote.dbs[db["id"]]["data_sources"]=[dict(id=source)]
        with self.assertRaisesRegex(p.Invalid,"独立"):
            self.b.change(dict(action="bind",project=key,page=another))
        self.assertFalse(self.b.projects[key].get("binding"))

    def test_changed_or_withdrawn_command_is_not_run(self):
        key=self.new()
        source=self.bind(key)["source"]
        row=self.remote.row(source,需求="撤回",操作="派发")
        stale=copy.deepcopy(row)
        row["properties"].update(properties({"操作":"草稿"}))
        self.n.receive(self.b.projects[key],stale)
        self.assertFalse(self.b.jobs)
        row["in_trash"]=True
        with self.assertRaises(p.Invalid):
            self.n.receive(self.b.projects[key],stale)
        self.assertFalse(self.b.jobs)
