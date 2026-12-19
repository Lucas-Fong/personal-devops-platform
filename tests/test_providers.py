"""No real AI requests, GitHub remotes, user data, or production queues."""
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid

from board import Board
import pipeline as p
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
        return self.b.jobs[key]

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
