"""No real AI requests, GitHub remotes, user data, or production queues."""
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import uuid

from board import Board
import codex_chat
import pipeline as p
import project_setup
import projects
import providers
from providers import common
import purge


class Providers(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root/"repo"
        self.repo.mkdir()
        p.git(self.repo,"init","-q","-b","main")
        (self.repo/"example.txt").write_text("old")
        p.git(self.repo,"add",".")
        p.commit(self.repo,"baseline")
        self.reopen()
        self.key = self.b.change(dict(action="project",name="工作台",kind="dev",repo=str(self.repo)))["id"]

    def reopen(self):
        self.b = Board(self.root/"data",self.root/"unavailable")
        self.addCleanup(self.b.db.close)

    def add(self, **kw):
        key=self.b.change({"action":"add","text":"修改例子","project":self.key,**kw})["id"]
        j=self.b.jobs[key]
        j["dispatchPending"]=False
        self.b.save(key,j)
        return j

    def act(self,j,action,**params):
        return self.b.change(dict(action=action,id=j["id"],rev=j["rev"],**params))

    def switch(self,j,target):
        return self.act(j,"switchProvider",fromProvider=j.get("provider","codex"),provider=target)

    def test_defaults_per_project_per_job_persist_and_pause_preserves_limits(self):
        b=self.b
        legacy=self.add()
        legacy.pop("provider")
        b.save(legacy["id"],legacy)
        b.change(dict(action="settings",provider="codebuddy",providerLimits={"codebuddy":1}))
        automatic=self.add()
        b.change(dict(action="project",project=self.key,provider="dsh"))
        project=self.add()
        explicit=self.add(provider="codex")
        nexus=self.add(project="nexus")
        b.change(dict(action="settings",pause=True))
        self.reopen()
        self.assertEqual([providers.for_job(self.b.jobs[j["id"]]).ID for j in (legacy,automatic,project,explicit,nexus)],
                         ["codex","codebuddy","dsh","codex","codebuddy"])
        self.assertEqual(self.b.cfg["providerLimits"],{"codebuddy":1})
        self.assertEqual(self.b.cfg["provider"],"codebuddy")
        self.assertTrue(self.b.cfg["pause"])
        project_view = next(x for x in self.b.view()["projects"] if x["id"] == self.key)
        self.assertEqual(project_view["provider"],"dsh")
        self.assertEqual({x["id"] for x in self.b.view()["providers"]},set(providers.REGISTRY))

    def test_only_local_registered_choices_and_safe_limits(self):
        for provider in ["malicious; sleep 2","unknown",[],None]:
            with self.assertRaises(p.Invalid):
                self.add(provider=provider)
        for limits in ({"codebuddy":True},{"dsh":5},{"dsh":-1},{"test":1},[]):
            with self.assertRaises(p.Invalid):
                self.b.change(dict(action="settings",providerLimits=limits))
        for data in [dict(action="add",text="a",provider="dsh"),dict(action="testProvider",provider="dsh"),
                     dict(action="settings",provider="dsh"),dict(action="project",project=self.key,provider="dsh")]:
            with self.assertRaises(p.Invalid):
                self.b.change(data,remote={"page":"demo"})
        with self.assertRaises(p.Invalid):
            self.add(expectedProvider="codebuddy")
        self.assertEqual(self.b.jobs,{})

    def test_provider_slots_do_not_block_other_platforms_or_exceed_total(self):
        self.b.change(dict(action="settings",limit=2,providerLimits={"codebuddy":1}))
        first=self.add(provider="codebuddy")
        self.b.update(first,"planning","执行")
        self.b.running[first["id"]]=threading.Event()
        second=self.add(provider="codebuddy")
        other=self.add(provider="dsh")
        self.assertEqual(self.b.select(),(other,"planning"))
        self.b.update(other,"planning","执行")
        self.b.running[other["id"]]=threading.Event()
        self.assertIsNone(self.b.select())
        self.b.running.pop(first["id"])
        self.assertEqual(self.b.select(),(second,"planning"))

    def test_cross_provider_handoff_keeps_work_feedback_and_history(self):
        j=self.add()
        path=self.b.work(j)
        base=projects.prepare(self.b.projects[self.key],path,j,None)
        (path/"started.txt").write_text("preserve")
        sid=str(uuid.uuid4())
        self.b.update(j,"error","失败",base=base,error="余额不足",feedback=["保留已做部分"],
                      conversation={"id":sid,"title":"原对话"},steps=["步骤"],resume="ready")
        self.assertTrue(j["chatPending"])
        self.switch(j,"codebuddy")
        self.assertEqual(j["state"],"error")
        self.assertFalse(j["chatPending"])
        self.assertEqual(j["priorConversations"][0]["id"],sid)
        self.reopen()
        j=self.b.jobs[j["id"]]
        self.act(j,"resume")
        self.assertEqual(j["state"],"ready")
        new=str(uuid.uuid4())
        def call(**kwargs):
            self.assertIsNone(kwargs["thread_id"])
            self.assertIn("started.txt",kwargs["text"])
            self.assertIn("余额不足",kwargs["text"])
            self.assertIn("保留已做部分",kwargs["text"])
            self.assertIn("步骤",kwargs["text"])
            self.assertFalse(kwargs["readonly"])
            kwargs["on_thread"](new,model="demo")
            return dict(question="",notes=[],summary="ok")
        with patch.object(providers.codebuddy,"run",side_effect=call):
            self.b.ask(j,{"feedback":j["feedback"]},None)
        self.b.update(j,"review","已交付")
        self.assertFalse(j.get("chatPending"))
        self.assertEqual((path/"started.txt").read_text(),"preserve")
        self.assertEqual(self.b.work(j),path)
        self.assertEqual(purge.thread_ids(j),[sid])
        with patch.object(p,"run") as run,self.assertRaises(p.Invalid):
            self.act(j,"conversation",thread=new)
        run.assert_not_called()
        self.switch(j,"codex")
        self.assertEqual(j["state"],"review")
        self.assertIsNone(j["conversation"])
        self.assertEqual(len(j["priorConversations"]),2)

    def test_self_development_uses_checked_out_guides_for_every_adapter(self):
        for name in ("AGENTS.md", "AI_HANDOFF.md"):
            (self.repo/name).write_text("只读核对开发规范")
        p.git(self.repo,"add",".")
        p.commit(self.repo,"guides")
        for key in providers.REGISTRY:
            job=self.add(provider=key)
            work=self.b.work(job)
            projects.prepare(self.b.projects[self.key],work,job,None)
            with patch.object(providers.get(key),"run",return_value=dict(summary="ok",notes=[],question="")) as run:
                self.b.ask(job,{"request":"示例"},None)
            self.assertIn("AGENTS.md、AI_HANDOFF.md",run.call_args.kwargs["text"])
            self.assertIn("禁止启动服务",run.call_args.kwargs["text"])
            self.assertEqual(run.call_args.kwargs["work"],work)

    def test_no_handoff_while_busy_remote_stale_or_authorized(self):
        j=self.add()
        req=dict(action="switchProvider",provider="codebuddy",fromProvider="codex",id=j["id"],rev=j["rev"])
        for bag in (self.b.running,self.b.chat_sync):
            bag[j["id"]]=threading.Event()
            with self.assertRaises(p.Invalid):
                self.b.change(req)
            bag.clear()
        with self.assertRaises(p.Invalid):
            self.b.change(req,remote={"page":"remote"})
        for updates in (dict(batch={"key":"a"}), dict(state="published"),dict(accepted="a"),
                        dict(buildReview={"key":"a"}),dict(stopRequested="paused"),
                        dict(attachments=[dict(type="image/png")])):
            with patch.dict(j,updates),self.assertRaises(p.Invalid):
                self.b.change(req)
        self.b.update(j,"paused","changed")
        with self.assertRaises(p.Invalid):
            self.b.change(req)
        self.assertEqual(j["provider"],"codex")

    def test_probe_does_not_touch_projects_or_create_jobs(self):
        with patch("providers.probe",side_effect=p.Invalid("连接失败")):
            result=self.b.change(dict(action="testProvider",provider="dsh"))
            self.assertFalse(result["ok"])
        with patch.object(p,"ask",return_value={"text":"OK"}) as run:
            result=self.b.change(dict(action="testProvider",provider="codebuddy"))
            self.assertTrue(result["ok"])
            self.assertTrue(run.call_args.kwargs["read_only"])
            self.assertNotIn("工作台",str(run.call_args.args[1]))
        self.assertEqual(self.b.jobs,{})
        self.assertFalse(self.b.probes)

    def test_codebuddy_json_only_terminal_result_and_resume(self):
        j=self.add(provider="codebuddy")
        work=self.b.work(j)
        work.mkdir(parents=True)
        session=None
        def invoke(args,*a,event,readonly,**kw):
            nonlocal session
            self.assertNotIn("测试原文",args)
            self.assertIn("测试原文",kw["text"])
            if readonly:
                session=args[args.index("--session-id")+1]
                self.assertNotIn("Edit",args[args.index("--tools")+1])
                value=dict(title="ok",area="其他",steps=["步骤"],checks=["核对"],question="")
            else:
                self.assertEqual(args[args.index("--resume")+1],session)
                self.assertIn("Edit",args[args.index("--tools")+1])
                value=dict(summary="ok",notes=[],question="")
            event(dict(type="system",subtype="init",session_id=session,model="example"))
            event(dict(type="assistant",content="bad"))
            event(dict(type="result",subtype="success",session_id=session,result=json.dumps(value)))
        with patch.object(common,"invoke",side_effect=invoke):
            self.b.ask(j,{"request":"测试原文"},None,plan=True)
            self.b.ask(j,{"request":"测试原文"},None)
        self.assertEqual(j["conversation"]["turns"],2)
        self.assertEqual(j["conversation"]["model"],"example")

    def test_dsh_requires_matching_completed_final(self):
        events=[]
        def invoke(args,work,*a,event,**kw):
            self.assertIn("--session-id",args)
            self.assertEqual(args[args.index("--permission-mode")+1],"read-only")
            event(dict(type="session",sessionId="session-123",cwd=str(work)))
            for row in events:
                event(row)
        def ask():
            return p.ask(self.root,{},provider="dsh",thread_id="session-123",output=p.schema(text=p.TEXT),read_only=True)
        with patch.object(common,"invoke",side_effect=invoke):
            with self.assertRaises(p.Invalid):
                ask()
            events.append(dict(type="final",sessionId="session-123",reason={"kind":"error","code":"MISSING_CREDENTIAL"},text="{}"))
            with self.assertRaisesRegex(p.Invalid,"凭证"):
                ask()
            events[0].update(reason={"kind":"completed"},text='{"text":"ok"}')
            self.assertEqual(ask(),{"text":"ok"})
            events[0].update(sessionId="session-other")
            with self.assertRaises(p.Invalid):
                ask()

    def test_bad_schema_and_images_do_not_fall_back(self):
        with patch.object(providers.codex,"run") as fallback,patch.object(providers.codebuddy,"run",return_value={"summary":"bad"}) as run:
            with self.assertRaises(p.Invalid):
                p.ask(self.root,{},provider="codebuddy",images=["test.png"])
            run.assert_not_called()
            with self.assertRaises(p.Invalid):
                p.ask(self.root,{},provider="codebuddy")
            fallback.assert_not_called()

    def test_image_rejected_before_saving_or_resuming_job(self):
        images = [{"name":"demo.png", "data":"iVBORw0KGgo="}]
        with self.assertRaisesRegex(p.Invalid,"图片"):
            self.add(provider="codebuddy",attachments=images)
        self.assertFalse(self.b.jobs)
        job = self.add(provider="dsh")
        self.b.update(job,"paused","暂停")
        with self.assertRaisesRegex(p.Invalid,"图片"):
            self.act(job,"feedback",text="再改一次",attachments=images)
        self.assertEqual(job["state"],"paused")
        self.assertFalse(job["feedback"])
        self.assertFalse(list((self.root/"data/attachments").iterdir()))

    def wait_dispatch(self, key, timeout=3):
        until = time.monotonic() + timeout
        while key in self.b.dispatching and time.monotonic() < until:
            time.sleep(.01)
        self.assertNotIn(key, self.b.dispatching)

    def test_dispatch_and_execute_roles_models_persist_per_project(self):
        b = self.b
        b.change(dict(action="settings", provider="codebuddy", executeModel=" exec-1 ",
                      dispatchProvider="dsh", dispatchModel="route-1"))
        self.assertEqual((b.cfg["provider"], b.cfg["executeModel"], b.cfg["dispatchProvider"], b.cfg["dispatchModel"]),
                         ("codebuddy", "exec-1", "dsh", "route-1"))
        self.assertEqual(providers.role(b.cfg, {}, "execute"), ("codebuddy", "exec-1"))
        self.assertEqual(providers.role(b.cfg, {}, "dispatch"), ("dsh", "route-1"))
        first = self.add()
        self.assertEqual((first["provider"], first["model"]), ("codebuddy", "exec-1"))
        b.change(dict(action="project", project=self.key, provider="codex", executeModel="proj-exec",
                      dispatchProvider="codebuddy", dispatchModel="proj-route"))
        project = b.projects[self.key]
        self.assertEqual(providers.role(b.cfg, project, "execute"), ("codex", "proj-exec"))
        self.assertEqual(providers.role(b.cfg, project, "dispatch"), ("codebuddy", "proj-route"))
        second = self.add()
        self.assertEqual((second["provider"], second["model"]), ("codex", "proj-exec"))
        self.assertEqual(providers.model_for(b.cfg, project, "codebuddy"), "proj-route")
        self.assertEqual(providers.model_for(b.cfg, project, "dsh"), "route-1")
        # A model-only project override keeps the global AI for that role.
        b.change(dict(action="project", project=self.key, provider="", dispatchProvider="", dispatchModel="only-route"))
        project = b.projects[self.key]
        self.assertEqual(providers.role(b.cfg, project, "execute"), ("codebuddy", "proj-exec"))
        self.assertEqual(providers.role(b.cfg, project, "dispatch"), ("dsh", "only-route"))
        b.change(dict(action="project", project=self.key, executeModel=""))
        self.assertEqual(providers.role(b.cfg, b.projects[self.key], "execute"), ("codebuddy", "exec-1"))
        b.change(dict(action="settings", pause=True))
        self.reopen()
        self.assertEqual((self.b.cfg["dispatchProvider"], self.b.cfg["dispatchModel"]), ("dsh", "route-1"))
        saved = self.b.projects[self.key]
        self.assertEqual((saved["executeModel"], saved["dispatchModel"]), ("", "only-route"))
        for bad in ("x"*101, "bad\nmodel", 5, []):
            with self.assertRaises(p.Invalid):
                self.b.change(dict(action="settings", dispatchModel=bad))
            with self.assertRaises(p.Invalid):
                self.b.change(dict(action="project", project=self.key, executeModel=bad))
        for data in (dict(action="settings", dispatchProvider="unknown"),
                     dict(action="project", project=self.key, dispatchProvider="unknown")):
            with self.assertRaises(p.Invalid):
                self.b.change(data)
        with self.assertRaises(p.Invalid):
            self.b.change(dict(action="settings", dispatchProvider="dsh"), remote={"page":"x"})
        with self.assertRaises(p.Invalid):
            self.b.change(dict(action="project", project=self.key, dispatchProvider="dsh"), remote={"page":"x"})

    def test_dispatch_ai_routes_new_requirement_and_freezes_model(self):
        b = self.b
        b.change(dict(action="settings", provider="codex", executeModel="exec-model",
                      dispatchProvider="codebuddy", dispatchModel="route-model"))
        key = b.change(dict(action="add", text="做一件事", project=self.key, provider="dsh"))["id"]
        j = b.jobs[key]
        self.assertTrue(j["dispatchPending"])
        self.assertEqual(j["dispatchHint"], "dsh")
        self.assertEqual(j["provider"], "dsh")
        self.assertIsNone(b.select())
        seen = {}
        def route(settings, project, job, context, attachments=(), stop=None, timeout=75):
            seen.update(settings=settings, project=project, job=job, context=context, attachments=attachments)
            return dict(provider="codex", reason="适合代码修改", by="codebuddy", byModel="route-model")
        with patch.object(providers, "dispatch", side_effect=route):
            b.dispatchPending()
            self.wait_dispatch(key)
        self.assertFalse(j["dispatchPending"])
        self.assertEqual((j["provider"], j["model"]), ("codex", "exec-model"))
        self.assertEqual((j["dispatchBy"], j["dispatchByModel"], j["dispatchReason"]),
                         ("codebuddy", "route-model", "适合代码修改"))
        self.assertEqual(j["dispatchHint"], "")
        self.assertEqual(seen["job"]["id"], key)
        self.assertEqual(seen["settings"]["dispatchProvider"], "codebuddy")
        self.assertEqual(seen["project"]["id"], self.key)
        self.assertEqual(seen["context"]["name"], "工作台")
        self.assertEqual(seen["attachments"], [])
        self.assertEqual(b.select(), (j, "planning"))
        with patch.object(providers.codex, "run", return_value=dict(summary="ok", notes=[], question="")) as run:
            b.ask(j, {"request":"x"}, None)
        self.assertEqual(run.call_args.kwargs["model"], "exec-model")

    def test_dispatch_failure_or_invalid_choice_falls_back_without_blocking(self):
        b = self.b
        b.change(dict(action="settings", provider="codex", executeModel="exec-model", dispatchProvider="codebuddy"))
        key = b.change(dict(action="add", text="失败分派", project=self.key, provider="dsh"))["id"]
        j = b.jobs[key]
        with patch.object(providers, "dispatch", side_effect=p.Invalid("调度超时")):
            b.dispatchPending()
            self.wait_dispatch(key)
        self.assertFalse(j["dispatchPending"])
        self.assertEqual((j["provider"], j["model"]), ("dsh", ""))
        self.assertEqual(j["dispatchBy"], "")
        self.assertIn("调度超时", j["dispatchNote"])
        self.assertEqual(b.select(), (j, "planning"))

    def test_dispatch_can_be_cancelled_and_paused_jobs_keep_pending(self):
        b = self.b
        key = b.change(dict(action="add", text="取消分派", project=self.key))["id"]
        j = b.jobs[key]
        started = threading.Event()
        def slow(settings, project, job, context, attachments=(), stop=None, timeout=75):
            started.set()
            while not stop.is_set():
                time.sleep(.01)
            raise p.Stopped()
        with patch.object(providers, "dispatch", side_effect=slow):
            b.dispatchPending()
            self.assertTrue(started.wait(2))
            b.change(dict(action="cancel", id=key, rev=j["rev"], confirm=key))
            self.wait_dispatch(key)
        self.assertEqual(j["state"], "cancelled")
        self.assertFalse(j["stopRequested"])
        b.change(dict(action="settings", pause=True))
        key2 = b.change(dict(action="add", text="暂停分派", project=self.key))["id"]
        j2 = b.jobs[key2]
        with patch.object(providers, "dispatch") as route:
            b.dispatchPending()
            route.assert_not_called()
        self.assertTrue(j2["dispatchPending"])
        b.change(dict(action="settings", pause=False))
        with patch.object(providers, "dispatch",
                          return_value=dict(provider="codex", reason="", by="codex", byModel="")):
            b.dispatchPending()
            self.wait_dispatch(key2)
        self.assertFalse(j2["dispatchPending"])
        self.assertEqual(j2["provider"], "codex")

    def test_switch_provider_updates_model_and_clears_pending_dispatch(self):
        b = self.b
        b.change(dict(action="settings", provider="codex", executeModel="exec-m",
                      dispatchProvider="codebuddy", dispatchModel="route-m"))
        key = b.change(dict(action="add", text="换 AI", project=self.key))["id"]
        j = b.jobs[key]
        self.assertTrue(j["dispatchPending"])
        self.switch(j, "codebuddy")
        self.assertFalse(j["dispatchPending"])
        self.assertEqual(j["dispatchHint"], "")
        self.assertEqual((j["provider"], j["model"]), ("codebuddy", "route-m"))

    def test_dispatch_prompt_limits_candidates_and_uses_dispatch_role_model(self):
        settings = dict(executePool=[dict(provider="codex", model="exec-m", limit=2),
                                     dict(provider="dsh", model="", limit=1)],
                        dispatchProvider="codebuddy", dispatchModel="route-m")
        project = dict(kind="dev", provider="codex", executeModel="proj-m")
        job = dict(id="N-001", request="加按钮", feedback=["用蓝色"], dispatchHint="dsh")
        captured = {}
        def ask(work, data, **kw):
            captured.update(data=data, **kw)
            return dict(provider="codex", reason=" 合适 ")
        with patch.object(p, "ask", side_effect=ask):
            result = providers.dispatch(settings, project, job, {"name":"项目"},
                                        attachments=[dict(name="图.png", type="image/png")])
        self.assertEqual(result, dict(provider="codex", reason="合适", by="codebuddy", byModel="route-m"))
        self.assertEqual((captured["provider"], captured["model"]), ("codebuddy", "route-m"))
        self.assertTrue(captured["read_only"])
        self.assertEqual(captured["output"]["properties"]["provider"]["enum"], ["codex"])
        self.assertIn("人工建议", captured["data"])
        self.assertEqual(captured["data"]["人工建议"], "DeepSeek Harness")
        self.assertIn("加按钮", captured["data"]["需求"])
        with patch.object(p, "ask", side_effect=ask):
            providers.dispatch(settings, project, job, {})
        self.assertEqual(captured["output"]["properties"]["provider"]["enum"], ["codex"])
        self.assertEqual(providers.model_for(settings, project, "codex"), "proj-m")
        self.assertEqual(providers.model_for(settings, {}, "codex"), "exec-m")
        self.assertEqual(providers.model_for(settings, {}, "dsh"), "")
        with patch.object(p, "ask", return_value=dict(provider="unknown", reason="x")):
            with self.assertRaises(p.Invalid):
                providers.dispatch(settings, project, job, {})

    def test_execution_pool_saves_limits_models_and_project_subset(self):
        b = self.b
        b.change(dict(action="settings", dispatchProvider="codebuddy", dispatchModel="route-m",
                      executePool=[dict(provider="codex", model=" codex-m ", limit=2),
                                   dict(provider="codebuddy", model="", limit=1)]))
        self.assertEqual(b.cfg["executePool"], [dict(provider="codex", model="codex-m", limit=2),
                                                dict(provider="codebuddy", model="", limit=1)])
        self.assertEqual((b.cfg["provider"], b.cfg["executeModel"], b.cfg["providerLimits"], b.cfg["limit"]),
                         ("codex", "codex-m", {"codex": 2, "codebuddy": 1}, 3))
        self.assertEqual(providers.role(b.cfg, {}, "execute"), ("codex", "codex-m"))
        self.assertEqual(providers.model_for(b.cfg, {}, "codex"), "codex-m")
        self.assertEqual(providers.model_for(b.cfg, {}, "codebuddy"), "")
        self.assertEqual(providers.pool_limit(b.cfg, {}, "codebuddy"), 1)
        view = next(x for x in b.view()["settings"]["executePool"] if x["provider"] == "codebuddy")
        self.assertEqual(view, dict(provider="codebuddy", model="", limit=1))
        b.change(dict(action="project", project=self.key, executePool=[
            dict(provider="codebuddy", model=" buddy-m ", limit=3)]))
        project = b.projects[self.key]
        self.assertEqual(project["executePool"], [dict(provider="codebuddy", model="buddy-m", limit=3)])
        self.assertNotIn("provider", project)
        self.assertEqual(providers.role(b.cfg, project, "execute"), ("codebuddy", "buddy-m"))
        self.assertEqual(providers.model_for(b.cfg, project, "codebuddy"), "buddy-m")
        self.assertEqual(providers.pool_limit(b.cfg, project, "codebuddy"), 3)
        b.change(dict(action="project", project=self.key, executePool=[
            dict(provider="codebuddy", model="", limit=0)]))
        # Empty model/limit inherit the global pool entry; limit 0 is valid, limit 5 is not.
        self.assertEqual(providers.pool_limit(b.cfg, b.projects[self.key], "codebuddy"), 1)
        for bad in ([dict(provider="dsh", limit=1)], [], [dict(provider="codebuddy", limit=5)],
                    [dict(provider="codebuddy", model="x"*101, limit=1)]):
            with self.assertRaises(p.Invalid):
                b.change(dict(action="project", project=self.key, executePool=bad))
        # Unchecking all project AIs follows the global pool again.
        b.change(dict(action="project", project=self.key, executePool=None))
        self.assertEqual(providers.role(b.cfg, b.projects[self.key], "execute"), ("codex", "codex-m"))
        for bad in ([], [dict(provider="codex", limit=1), dict(provider="codex", limit=2)],
                    [dict(provider="dsh", limit=0)], [dict(provider="codex", limit=5)],
                    [dict(provider="codex", model="ba\nd", limit=1)], "codex"):
            with self.assertRaises(p.Invalid):
                b.change(dict(action="settings", executePool=bad))
        saved = dict(b.cfg)
        self.reopen()
        self.assertEqual(self.b.cfg["executePool"], saved["executePool"])

    def test_pool_direct_hint_skips_dispatch_and_restricts_candidates(self):
        b = self.b
        b.change(dict(action="settings", dispatchProvider="codebuddy", dispatchModel="route-m",
                      executePool=[dict(provider="codex", model="codex-m", limit=1),
                                   dict(provider="codebuddy", model="buddy-m", limit=1)]))
        direct = b.change(dict(action="add", text="指定执行", project=self.key, provider="codebuddy"))["id"]
        job = b.jobs[direct]
        self.assertFalse(job.get("dispatchPending"))
        self.assertEqual((job["provider"], job["model"]), ("codebuddy", "buddy-m"))
        self.assertEqual(b.select(), (job, "planning"))
        b.update(job, "paused", "暂停")
        pending_id = b.change(dict(action="add", text="等待分派", project=self.key))["id"]
        pending = b.jobs[pending_id]
        self.assertTrue(pending["dispatchPending"])
        self.assertEqual((pending["provider"], pending["model"]), ("codex", "codex-m"))
        seen = {}
        def route(settings, project, job, context, attachments=(), stop=None, timeout=75):
            seen["ids"] = [m.ID for m in providers.dispatch_candidates(settings, project, attachments)]
            return dict(provider="codebuddy", reason="适合", by="codebuddy", byModel="route-m")
        with patch.object(providers, "dispatch", side_effect=route):
            b.dispatchPending()
            self.wait_dispatch(pending_id)
        self.assertEqual(seen["ids"], ["codex", "codebuddy"])
        self.assertEqual((pending["provider"], pending["model"]), ("codebuddy", "buddy-m"))
        # Image attachments may only go to AIs in the pool that support images (currently Codex).
        png = [dict(name="图.png", type="image/png")]
        self.assertEqual([m.ID for m in providers.dispatch_candidates(b.cfg, {}, png)], ["codex"])
        b.change(dict(action="project", project=self.key, executePool=[dict(provider="codebuddy", limit=1)]))
        self.assertEqual(providers.dispatch_candidates(b.cfg, b.projects[self.key], png), [])
        with patch.object(p, "ask") as ask:
            with self.assertRaisesRegex(p.Invalid, "执行池中没有可处理该附件"):
                providers.dispatch(b.cfg, b.projects[self.key], dict(request="看图"), {}, png)
            ask.assert_not_called()
        with self.assertRaisesRegex(p.Invalid, "执行池中没有支持图片"):
            providers.default_entry(b.cfg, b.projects[self.key], png)

    def test_model_is_forwarded_to_each_adapter_only_when_configured(self):
        self.assertEqual(providers.model("  m-1 "), "m-1")
        self.assertEqual(providers.model(""), "")
        for bad in (5, "x"*101, "a\nb", []):
            with self.assertRaises(p.Invalid):
                providers.model(bad)
        seen = {}
        def invoke(args, work, temp, **kw):
            seen["args"] = args
            sid = args[args.index("--session-id")+1]
            kw["event"](dict(type="system", subtype="init", session_id=sid, model="m"))
            kw["event"](dict(type="result", subtype="success", session_id=sid, result='{"text":"ok"}'))
        with patch.object(common, "invoke", side_effect=invoke):
            self.assertEqual(p.ask(self.root, {}, provider="codebuddy", output=p.schema(text=p.TEXT),
                                   read_only=True, model="buddy-m"), {"text":"ok"})
        self.assertEqual(seen["args"][seen["args"].index("--model")+1], "buddy-m")
        with patch.object(common, "invoke", side_effect=invoke):
            p.ask(self.root, {}, provider="codebuddy", output=p.schema(text=p.TEXT), read_only=True)
        self.assertNotIn("--model", seen["args"])
        captured = {}
        def dsh_invoke(args, work, temp, **kw):
            captured["patch"] = Path(args[args.index("--patch")+1]).read_text()
            kw["event"](dict(type="session", sessionId="s-1", cwd=str(work)))
            kw["event"](dict(type="final", sessionId="s-1", reason={"kind":"completed"}, text='{"text":"ok"}'))
        with patch.object(common, "invoke", side_effect=dsh_invoke):
            self.assertEqual(p.ask(self.root, {}, provider="dsh", output=p.schema(text=p.TEXT),
                                   read_only=True, model="deep-m", thread_id="s-1"), {"text":"ok"})
        self.assertIn("agent-default-model", captured["patch"])
        self.assertIn("- id: credentials\n  disabled: false", captured["patch"])
        self.assertIn('model: "deep-m"', captured["patch"])
        def codex_run(args, cwd, **kw):
            captured["codex"] = args
            Path(args[args.index("-o")+1]).write_text('{"text":"ok"}')
        with patch.object(p, "run", side_effect=codex_run):
            self.assertEqual(p.ask(self.root, {}, provider="codex", output=p.schema(text=p.TEXT),
                                   read_only=True, model="gpt-m"), {"text":"ok"})
        args = captured["codex"]
        self.assertEqual(args[args.index("--model")+1], "gpt-m")
        self.assertLess(args.index("--model"), args.index("-"))
        with patch.object(codex_chat, "converse", return_value={"text":"ok"}) as converse:
            self.assertEqual(p.ask(self.root, {}, provider="codex", output=p.schema(text=p.TEXT),
                                   read_only=True, model="gpt-m", on_thread=lambda *a, **k: None,
                                   title="t", project=self.root), {"text":"ok"})
        self.assertEqual(converse.call_args.kwargs["model"], "gpt-m")

    def test_project_brief_uses_execute_role_model(self):
        b = self.b
        b.change(dict(action="settings", provider="codebuddy", executeModel="exec-m"))
        fresh = self.root/"fresh"
        fresh.mkdir()
        data = dict(kind="dev", name="示例", background="", prefs={"text":"偏好"}, directory=str(fresh))
        captured = {}
        def ask(work, data, **kw):
            captured.update(kw)
            return dict(text="新的偏好")
        with patch.object(p, "ask", side_effect=ask):
            result = project_setup.suggest(b, data)
        self.assertEqual(result["prefs"]["text"], "新的偏好")
        self.assertEqual((captured["provider"], captured["model"]), ("codebuddy", "exec-m"))

    def test_model_choices_list_each_ai_and_cache_catalog(self):
        providers._model_cache.clear()
        self.addCleanup(providers._model_cache.clear)
        with patch.object(providers.codex, "models",
                          return_value=[("gpt-6.3-astra", "GPT-6.3-Astra"), ("gpt-6.2-sol", ""),
                                        ("bad\nslug", "x"), ("gpt-6.3-astra", "dup")]) as codex_models, \
             patch.object(providers.codebuddy, "models", return_value=[("hy4std", "hy4std")]), \
             patch.object(providers.dsh, "models", side_effect=OSError("missing")) as dsh_models:
            expected = [dict(id="gpt-6.3-astra", name="GPT-6.3-Astra"),
                        dict(id="gpt-6.2-sol", name="gpt-6.2-sol")]
            self.assertEqual(providers.models("codex"), expected)
            self.assertEqual(providers.models("codex"), expected)
            self.assertEqual(codex_models.call_count, 1)
            self.assertEqual(providers.models("dsh"), [])
            self.assertEqual(providers.models("dsh"), [])
            self.assertEqual(dsh_models.call_count, 1)
            catalog = {item["id"]: item for item in providers.catalog()}
            self.assertEqual(catalog["codebuddy"]["models"], [dict(id="hy4std", name="hy4std")])
            self.assertEqual(codex_models.call_count, 1)

    def test_installed_provider_model_readers(self):
        schema = {"x-cordis":{"entries":[{"id":"llm-deepseek","configRef":"#/$defs/config123"}]},
                  "$defs":{"config123":{"anyOf":[{"properties":{"models":{"default":[
                      {"id":"deepseek-flash","name":"Flash"},{"id":"another-model"}]}}}]}}}
        done = subprocess.CompletedProcess([], 1, stdout=json.dumps(schema), stderr="schema projection warning")
        with patch.object(providers.dsh.subprocess, "run", return_value=done) as run:
            self.assertEqual(providers.dsh.models(),
                             [("deepseek-flash","Flash"), ("another-model","another-model")])
            self.assertEqual(run.call_args.args[0], ["dsh", "headless", "--dump-config-schema"])
            self.assertNotEqual(Path(run.call_args.kwargs["env"]["DSH_HOME"]), Path.home()/".dsh")
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home/".codex").mkdir()
            (home/".codex"/"models_cache.json").write_text(json.dumps({"models": [
                {"slug": "hidden", "display_name": "Hidden", "visibility": "hide", "priority": 1},
                {"slug": "slow", "display_name": "Slow", "visibility": "list", "priority": 9},
                {"slug": "first", "display_name": "First", "priority": 2}]}))
            with patch.object(Path, "home", return_value=home):
                self.assertEqual(providers.codex.models(), [("first", "First"), ("slow", "Slow")])
        done = subprocess.CompletedProcess([], 0, stderr="",
            stdout="--model <model> Currently supported: (hy4std, custom-local:deepseek-v4-pro)\n")
        with patch.object(providers.codebuddy.shutil, "which", return_value="/opt/homebrew/bin/codebuddy"), \
             patch.object(providers.codebuddy.subprocess, "run", return_value=done):
            self.assertEqual(providers.codebuddy.models(),
                             [("hy4std", "hy4std"), ("custom-local:deepseek-v4-pro", "custom-local:deepseek-v4-pro")])
        with patch.object(providers.codebuddy.shutil, "which", return_value=None):
            self.assertEqual(providers.codebuddy.models(), [])

    def test_disabled_ai_keeps_model_without_receiving_tasks_and_probe_is_model_specific(self):
        b = self.b
        with self.assertRaises(p.Invalid):
            b.change(dict(action="settings", providerModels={"unknown":"model"}))
        b.change(dict(action="settings", executePool=[dict(provider="codebuddy", model="a", limit=1)],
                      providerModels={"codebuddy":"a","dsh":"deepseek-flash"}))
        self.reopen()
        self.assertEqual(providers.model_for(self.b.cfg, {}, "dsh"), "deepseek-flash")
        self.assertEqual([e["provider"] for e in providers.global_pool(self.b.cfg)], ["codebuddy"])
        job = self.add(provider="codebuddy")
        self.b.change(dict(action="settings", executePool=[dict(provider="codebuddy", model="b", limit=1)]))
        self.assertEqual(providers.model_for(self.b.cfg, {}, "codebuddy", job), "a")
        self.assertEqual(self.add(provider="codebuddy")["model"], "b")
        with patch.object(providers,"probe") as probe:
            self.b.change(dict(action="testProvider",provider="dsh",model="deepseek-v4-pro"))
            probe.assert_called_once_with("dsh", "deepseek-v4-pro")
        self.assertEqual(self.b.probe_results["dsh"]["model"], "deepseek-v4-pro")
        self.assertEqual(providers.model_for(self.b.cfg, {}, "dsh"), "deepseek-flash")

    def test_deepseek_account_and_api_errors_are_distinct_and_sanitized(self):
        for code,txt in [("MISSING_CREDENTIAL","API 凭证"),("ACCOUNT_SIGN_IN_REQUIRED","账号")]:
            message=str(providers.dsh.failure({"code":code,"message":"do-not-expose"}))
            self.assertIn(txt,message)
            self.assertNotIn("do-not-expose",message)

    def first_model(self,key):
        models=patch.object(providers,"models",return_value=[dict(id="example",name="Example")])
        models.start()
        self.addCleanup(models.stop)
        return "example"

    def test_model_choices_are_validated_on_add_and_switch(self):
        for value in ("", "  ", "bad; rm -rf /", "unknown", [], None, {"id":"x"}):
            with self.assertRaises(p.Invalid):
                self.add(model=value)
        self.assertEqual(self.b.jobs, {})
        j=self.add(provider="codebuddy")
        target=self.first_model("codebuddy")
        def request(model, **kw):
            return dict(action="switchModel", id=j["id"], rev=j["rev"], model=model, **kw)
        for value in ("", "   ", "not-a-model", None, ["x"]):
            with self.assertRaises(p.Invalid):
                self.b.change(request(value))
        with self.assertRaises(p.Invalid):
            self.b.change(request(""))
        with self.assertRaises(p.Invalid):
            self.b.change(request(target, fromModel="other"))
        self.assertEqual(j["model"], "")
        self.b.update(j, "paused", "暂停")
        result=self.b.change(request(target, fromModel=""))
        self.assertEqual(result, {"id": j["id"], "provider": "codebuddy", "model": target})
        self.assertEqual(j["model"], target)

    def test_model_switch_keeps_work_feedback_plan_and_starts_new_session(self):
        j=self.add(provider="codebuddy")
        path=self.b.work(j)
        base=projects.prepare(self.b.projects[self.key],path,j,None)
        (path/"started.txt").write_text("preserve")
        sid=str(uuid.uuid4())
        self.b.update(j,"error","失败",base=base,error="额度不足",feedback=["保留已做部分"],
                      conversation={"id":sid,"title":"原对话"},steps=["步骤"],checks=["验收"],resume="ready")
        target=self.first_model("codebuddy")
        result=self.act(j,"switchModel",fromModel="",model=target)
        self.assertEqual(result, {"id": j["id"], "provider": "codebuddy", "model": target})
        self.assertEqual(j["state"], "error")
        self.assertFalse(j["chatPending"])
        self.assertIsNone(j["conversation"])
        self.assertEqual(j["priorConversations"][0]["id"], sid)
        self.assertEqual(j["modelHistory"][-1]["fromModel"], "")
        self.assertEqual(j["modelHistory"][-1]["toModel"], target)
        self.assertEqual(j["handoff"]["model"], target)
        self.reopen()
        j=self.b.jobs[j["id"]]
        self.act(j,"resume")
        self.assertEqual(j["state"], "ready")
        new=str(uuid.uuid4())
        def call(**kwargs):
            self.assertEqual(kwargs["model"], target)
            self.assertIsNone(kwargs["thread_id"])
            self.assertIn("started.txt", kwargs["text"])
            self.assertIn("额度不足", kwargs["text"])
            self.assertIn("保留已做部分", kwargs["text"])
            self.assertIn("步骤", kwargs["text"])
            self.assertIn("验收", kwargs["text"])
            kwargs["on_thread"](new, model=target)
            return dict(question="", notes=[], summary="ok")
        with patch.object(providers.codebuddy,"run",side_effect=call):
            self.b.ask(j,{"feedback":j["feedback"]},None)
        self.assertEqual(j["conversation"]["id"], new)
        self.assertEqual(j["conversation"]["modelChoice"], target)
        self.assertEqual(j["conversation"]["model"], target)
        self.assertEqual((path/"started.txt").read_text(), "preserve")

    def test_model_switch_rejected_while_busy_remote_or_restricted(self):
        j=self.add(provider="codebuddy")
        target=self.first_model("codebuddy")
        req=dict(action="switchModel", model=target, fromModel="",
                 id=j["id"], rev=j["rev"])
        for bag in (self.b.running, self.b.chat_sync):
            bag[j["id"]]=threading.Event()
            with self.assertRaises(p.Invalid):
                self.b.change(req)
            bag.clear()
        with self.assertRaises(p.Invalid):
            self.b.change(req, remote={"page":"remote"})
        with self.assertRaises(p.Invalid):
            self.b.change(req, origin="notion")
        for updates in (dict(batch={"key":"a"}), dict(state="published"), dict(accepted="a"),
                        dict(buildReview={"key":"a"}), dict(stopRequested="paused"),
                        dict(releaseSHA="a")):
            with patch.dict(j,updates), self.assertRaises(p.Invalid):
                self.b.change(req)
        self.b.update(j,"paused","changed")
        with self.assertRaises(p.Invalid):
            self.b.change(req)
        self.assertEqual(j["model"], "")

    def test_provider_switch_resets_job_model(self):
        self.b.change(dict(action="settings",provider="codebuddy"))
        j=self.add(provider="codebuddy", model=self.first_model("codebuddy"))
        self.switch(j,"codex")
        self.assertEqual(j["model"], "")
        self.assertEqual(j["model"], "")

    @unittest.skipUnless(Path("/usr/bin/sandbox-exec").exists(),"macOS")
    def test_native_adapters_workspace_and_cancel(self):
        private=self.root/"private"
        private.write_text("test")
        stage=self.root/"stage"
        stage.mkdir()
        for readonly in [True,False]:
            for path,allowed in [(private,False),(self.repo/".git/config",False),(self.repo/"example.txt",not readonly)]:
                cmd=common.command(["/usr/bin/touch",str(path)],self.repo,stage,readonly,".codebuddy",[])
                self.assertEqual(subprocess.run(cmd,capture_output=True).returncode==0,allowed,path)
        cmd=common.command(["/bin/cat",str(private)],self.repo,stage,False,".dsh",[])
        self.assertNotEqual(subprocess.run(cmd,capture_output=True).returncode,0)
        stop=threading.Event()
        timer=threading.Timer(.2,stop.set)
        timer.start()
        with self.assertRaises(p.Stopped):
            common.invoke(["/bin/sleep","5"],self.repo,stage,name="demo",profile=".dsh",text="",
                          readonly=True,files=[],timeout=3,stop=stop,event=lambda _:None)
