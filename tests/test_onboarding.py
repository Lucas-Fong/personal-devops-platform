"""Onboarding exercises local repos and separate, disposable project and Notion stores."""
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid

from board import Board
import pipeline as p
import project_setup as setup
import projects
from notion_sync import Notion, plain
from test_projects import FakeAPI


class Onboarding(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.reopen()

    def reopen(self):
        self.b=Board(self.root/"store",self.root/"unavailable")
        self.addCleanup(self.b.db.close)

    def command(self,action,**values):
        return self.b.change(dict(action=action,**values))

    def payload(self,kind="work",name="研究月报",**extra):
        values=dict(name=name,mode="new",kind=kind,nonce=uuid.uuid4().hex,
                    directory=str(self.root),background="原始需求")
        values.update(extra)
        return values

    def create(self,**params):
        data=self.payload(**params)
        info=self.command("inspectProject",**data)
        data.update(preview=info["preview"])
        key=self.command("createProject",**data)["id"]
        self.assertEqual(key,self.command("createProject",**data)["id"])
        return self.b.projects[key]

    def test_two_kinds_no_other_origins_or_missing_directories(self):
        for change in (dict(kind="manual"),dict(kind="nexus"),dict(directory=""),
                       dict(directory="relative"),dict(folder="../bad"),dict(folder="/bad"),
                       dict(mode="existing",directory=str(self.b.home))):
            with self.assertRaises(p.Invalid):
                self.command("inspectProject",**self.payload(**change))
        for action in (*setup.ACTIONS,"project"):
            with self.assertRaises(p.Invalid):
                self.b.change(dict(action=action),origin="notion")
        self.b.linked=True
        with self.assertRaises(p.Invalid):
            self.command("project",kind="manual",name="legacy")

    def test_create_idempotent_and_persistent(self):
        project=self.create(prefs={"output":"按月交付"},options={"interval":300,"parallel":1})
        self.assertTrue(Path(project["repo"]).is_dir())
        self.assertFalse((Path(project["repo"])/".git").exists())
        with self.assertRaisesRegex(p.Invalid,"绑定"):
            self.create(name="重复",mode="existing",directory=project["repo"])
        self.command("globalPreference",text="结论优先")
        self.command("saveProjectTemplate",**self.payload(prefs=project["prefs"],options=project["options"]))
        self.reopen()
        self.assertEqual(self.b.projects[project["id"]],project)
        template=self.b.setup["templates"][0]
        self.assertEqual(set(template),{"kind","name","prefs","options"})
        self.assertEqual(template["options"]["interval"],300)
        j=self.command("add",project=project["id"],text="四月")["id"]
        context=self.b.jobs[j]["context"]
        self.assertIn("按月交付",context["config"])
        self.assertIn("结论优先",str(context))
        self.command("project",project=project["id"],prefs=project["prefs"],options={"delivery":"manual"},inherit=False)
        self.assertEqual(self.b.jobs[j]["workflow"]["delivery"],"folder")
        self.assertNotIn("结论优先",str(self.b.context(project["id"])))

    def test_no_grants_from_ai_and_no_changes_to_folder(self):
        data=self.payload(kind="dev",extra="请验收截图",provider="codebuddy")
        with patch.object(p,"ask",return_value={**setup.TEMPLATES["dev"],"background":"补充背景","remote":"malicious","options":{"delivery":"main"}}) as ask:
            result=self.command("projectAI",**data)
        self.assertEqual(set(result),{"background","prefs"})
        self.assertTrue(ask.call_args.kwargs["read_only"])
        self.assertEqual(ask.call_args.kwargs["provider"],"codebuddy")
        self.assertIn("请验收截图",str(ask.call_args.args[1]))
        self.assertFalse((self.root/data["name"]).exists())
        self.assertEqual(len(self.b.projects),1)
        with patch.object(p,"ask",side_effect=p.Invalid("网络异常")):
            with self.assertRaisesRegex(p.Invalid,"保留模板"):
                self.command("projectAI",**data)

    def test_plain_preferences_survive_create_template_edit_and_notion(self):
        text="保留现有配置。\n验收给操作截图，不要发版。"
        project=self.create(prefs={"text":text},background="业务概况")
        key=project["id"]
        self.assertEqual(self.b.context(key)["config"],text)
        self.assertEqual(self.b.context(key)["background"],"业务概况")
        self.command("saveProjectTemplate",kind="work",name="留存截图",prefs={"text":text})
        self.reopen()
        self.assertEqual(self.b.setup["templates"][0]["prefs"],{"text":text})
        self.command("project",project=key,background="业务概况",prefs={"text":"可编辑的新约定"})
        self.assertEqual(self.b.projects[key]["config"],"可编辑的新约定")
        remote=FakeAPI()
        self.b.notion=Notion(self.b,remote)
        self.command("provision",project=key,auto=False)
        binding=self.b.projects[key]["binding"]
        values=[plain(x[x["type"]].get("rich_text",[])) for x in remote.pages[binding["page"]]]
        self.assertIn("可编辑的新约定",values)
        self.assertIn("业务概况",values)
        with self.assertRaises(p.Invalid):
            setup.preferences("dev",{"text":"a"*3001})

    def test_plain_ai_only_updates_editable_text(self):
        data=self.payload(kind="dev",background="浏览器工作台",prefs={"text":"优先适配中文"})
        with patch.object(p,"ask",return_value={"text":"中文优先，附界面截图。","background":"覆盖","remote":"new"}) as ask:
            result=self.command("projectAI",**data)
        self.assertEqual(result,{"prefs":{"text":"中文优先，附界面截图。"},"background":"浏览器工作台"})
        self.assertTrue(ask.call_args.kwargs["read_only"])
        self.assertIn("优先适配中文",str(ask.call_args.args[1]))
        self.assertIn("浏览器工作台",str(ask.call_args.args[1]))
        with patch.object(p,"ask",return_value={"text":""}):
            with self.assertRaises(p.Invalid):
                self.command("projectAI",**data)

    def test_new_git_preview_first_commit_and_moved_folder(self):
        directory=self.root/"code"
        directory.mkdir()
        (directory/"app.py").write_text("print(0)")
        (directory/".env").write_text("excluded")
        (directory/"private.py").write_text('password = "' + 'a'*21 + '"')
        (directory/"shortcut.js").symlink_to(directory/"app.py")
        (directory/".gitignore").write_text("skip.py\n")
        (directory/"skip.py").write_text("skip")
        data=self.payload(kind="dev",mode="existing",directory=str(directory))
        info=self.command("inspectProject",**data)
        self.assertIn("Python",info["facts"])
        self.assertNotIn(".env",info["files"])
        self.assertNotIn("private.py",info["files"])
        self.assertNotIn("shortcut.js",info["files"])
        self.assertFalse((directory/".git").exists())
        with self.assertRaisesRegex(p.Invalid,"核对本地"):
            self.command("createProject",preview=info["preview"],**data)
        (directory/"app.py").write_text("print(1)")
        with self.assertRaisesRegex(p.Invalid,"已变化"):
            self.command("createProject",preview=info["preview"],confirmBase=True,**data)
        info=self.command("inspectProject",**data)
        key=self.command("createProject",preview=info["preview"],confirmBase=True,**data)["id"]
        self.assertEqual(p.git(directory,"ls-files").splitlines(),[".gitignore","app.py"])
        directory.rename(self.root/"moved")
        directory.mkdir()
        with self.assertRaisesRegex(p.Invalid,"替换"):
            setup.bound_folder(self.b.projects[key])

    def test_only_files_in_the_commit_affect_preview(self):
        root=self.root/"source"
        root.mkdir()
        (root/".gitignore").write_text("cache/\n")
        (root/"app.py").write_text("print('ready')")
        (root/"cache").mkdir()
        (root/"cache/debug.js").write_text("one")
        data=self.payload(kind="dev",mode="existing",directory=str(root))
        before=self.command("inspectProject",**data)
        (root/"cache/debug.js").write_text("two")
        (root/"cache/output.js").write_text("other")
        (root/".DS_Store").write_text("new")
        (root/"build.log").write_text("skip")
        (root/"tests").mkdir()
        after=self.command("inspectProject",**data)
        self.assertEqual(before["preview"],after["preview"])
        self.assertEqual(set(after["hashes"]),{".gitignore","app.py"})
        self.command("createProject",preview=before["preview"],confirmBase=True,**data)
        self.assertEqual(p.git(root,"ls-files").splitlines(),[".gitignore","app.py"])

    def test_refresh_is_read_only_until_new_files_are_confirmed(self):
        root=self.root/"source"
        root.mkdir()
        for name in ("a.py","b.py"):
            (root/name).write_text("before")
        data=self.payload(kind="dev",mode="existing",directory=str(root))
        before=self.command("inspectProject",**data)
        (root/"a.py").write_text("after")
        (root/"b.py").unlink()
        (root/"c.py").write_text("new")
        with self.assertRaises(setup.PreviewChanged) as exc:
            self.command("createProject",preview=before["preview"],confirmBase=True,**data)
        after=exc.exception.current
        self.assertEqual(after,self.command("inspectProject",**data))
        self.assertNotEqual(after["hashes"]["a.py"],before["hashes"]["a.py"])
        self.assertEqual(after["files"],["a.py","c.py"])
        self.assertFalse((root/".git").exists())
        self.assertEqual(len(self.b.projects),1)
        with self.assertRaisesRegex(p.Invalid,"核对本地"):
            self.command("createProject",preview=after["preview"],**data)
        self.command("createProject",preview=after["preview"],confirmBase=True,**data)
        self.assertEqual(p.git(root,"show","HEAD:a.py"),"after")

    def test_bootstrap_scripts_and_runtime_tokens_are_source_code(self):
        root=self.root/"source"
        root.mkdir()
        (root/"launch").write_text("#!/usr/bin/env python3\nprint(1)")
        (root/"launch").chmod(0o755)
        (root/"启动.command").write_text("#!/bin/zsh\n./launch")
        (root/"runtime.py").write_text("token = "+"secrets.token_hex(24)\n")
        (root/"input.js").write_text("const opts = {token:"+"field.dataset.token, id: 1}")
        (root/"private.js").write_text("const opts = {token:'"+"f"*20+"'}")
        (root/"literal.py").write_text('token = "'+'secrets.token_hex(24)"')
        (root/"unsafe").write_text("#!/bin/bash\npassword="+"x"*22)
        (root/"unsafe").chmod(0o755)
        data=self.payload(kind="dev",mode="existing",directory=str(root))
        first=self.command("inspectProject",**data)
        self.assertEqual(set(first["files"]),{"launch","启动.command","runtime.py","input.js"})
        (root/"runtime.py").chmod(0o755)
        self.assertNotEqual(first["preview"],self.command("inspectProject",**data)["preview"])

    def test_validation_precedes_writes(self):
        for opts in ({"interval":5},{"parallel":False},{"delivery":"push"},{"base":"bad"},{"delivery":"main","base":"head"}):
            with self.assertRaises(p.Invalid):
                self.create(kind="dev",options=opts)
        self.assertFalse((self.root/"研究月报").exists())
        with self.assertRaises(p.Invalid):
            self.create(mode="clone",github="file:///tmp/evil")
        for name in ["--help","/tmp/evil","https://token@github.com/a/b","https://gitlab.com/a/b","a/../b","ssh://evil/repo"]:
            with self.assertRaises(p.Invalid):
                setup.github_name(name,True)

    def test_local_acceptance_delivery_modes_and_dirty_guard(self):
        for goal in ("branch","main"):
            project=self.create(kind="dev",name=goal,options={"base":"main","delivery":goal})
            source=Path(project["repo"])
            key=self.command("add",project=project["id"],text="add file")["id"]
            j=self.b.jobs[key]
            work=self.b.work(j)
            base=projects.prepare(project,work,j,None)
            (work/"hello.txt").write_text("ok")
            sha,_,_=p.record_changes(work,base,base,"test",generic=True)
            self.b.update(j,"review","验收",sha=sha,base=base,branch="codex/"+key.lower())
            params=dict(id=key,rev=j["rev"])
            with self.assertRaises(p.Invalid):
                self.command("accept",**params)
            with self.assertRaises(p.Invalid):
                self.b.change(dict(action="accept",**params),origin="notion")
            params["confirm"]=goal+" "+sha
            if goal=="main":
                (source/"dirty").write_text("existing")
                with self.assertRaisesRegex(p.Invalid,"保留需求副本"):
                    self.command("accept",**params)
                self.assertEqual(p.head(source),base)
                self.assertEqual(j["state"],"review")
                (source/"dirty").unlink()
            self.command("accept",**params)
            self.assertEqual(j["state"],"done")
            self.assertEqual(p.head(source),sha if goal=="main" else base)
            if goal=="branch":
                self.assertEqual(p.head(source,"refs/heads/"+j["branch"]),sha)
            self.assertEqual(p.git(source,"remote"),"")

    def test_work_export_never_overwrites(self):
        project=self.create()
        key=self.command("add",project=project["id"],text="月度交付")["id"]
        j=self.b.jobs[key]
        self.b.update(j,"review","验收",document="交付正文")
        dest=Path(project["repo"])/"交付成果"
        dest.mkdir()
        doc=dest/(key+".md")
        doc.write_text("已有资料")
        params=dict(id=key,rev=j["rev"],confirm="folder "+key)
        with self.assertRaisesRegex(p.Invalid,"未覆盖"):
            self.command("accept",**params)
        self.assertEqual(doc.read_text(),"已有资料")
        doc.rename(dest/"旧稿.md")
        self.command("accept",**params)
        self.assertEqual(doc.read_text(),"交付正文")

    def test_notion_parent_template_sync_and_independent_clocks(self):
        remote=FakeAPI()
        parent=str(uuid.uuid4())
        parents=[]
        def api(path,method="GET",data=None):
            if path=="pages" and data["parent"]["type"]=="page_id":
                parents.append(data["parent"]["page_id"])
                return remote(path,method,dict(data,parent={"type":"workspace"}))
            return remote(path,method,data)
        n=self.b.notion=Notion(self.b,api)
        keys=[]
        for i,secs in enumerate([0,60,900]):
            key=self.create(name="知识库"+str(i),options=dict(interval=secs))["id"]
            keys.append(key)
            self.command("provision",project=key,parent=parent,auto=False)
            binding=self.b.projects[key]["binding"]
            self.assertTrue(binding["enabled"])
            self.assertEqual(len(remote.rows[binding["source"]]),0)
            values=[plain(x[x["type"]].get("rich_text",[])) for x in remote.pages[binding["page"]]]
            self.assertIn("资料与口径",values)
            self.assertIn("原始需求",values)
        self.assertEqual(len(remote.dbs),3)
        self.assertEqual(parents,[parent]*3)
        self.assertEqual(n.ready(0),keys[1:])
        n.due.update({keys[1]:60,keys[2]:900})
        self.assertEqual(n.ready(60),keys[1:2])
        self.command("syncNotion",project=keys[0])
        self.assertEqual(n.ready(60),keys[:2])
        self.command("disconnect",project=keys[0])
        self.assertEqual(n.ready(60),keys[1:2])

    def test_parallel_quota_is_per_project(self):
        a=self.create(options={"parallel":1})["id"]
        b=self.create(name="项目乙")["id"]
        first,second,third=[self.command("add",project=k,text="测试")["id"] for k in (a,a,b)]
        for key in (first,second,third):
            self.b.jobs[key]["dispatchPending"]=False
        self.b.running[first]=threading.Event()
        self.b.jobs[first]["state"]="planning"
        self.assertEqual(self.b.select()[0]["id"],third)
        self.assertEqual(self.b.jobs[second]["state"],"inbox")

    def test_github_create_is_private_without_push_or_replay(self):
        project=self.create(kind="dev")
        args=dict(project=project["id"],github="example/demo",create=True)
        with self.assertRaisesRegex(p.Invalid,"演练"):
            self.command("setupGitHub",**args)
        self.b.linked=True
        with patch.object(setup,"gh",side_effect=p.Invalid("timeout")) as gh:
            with self.assertRaises(p.Invalid):
                self.command("setupGitHub",**args)
            with self.assertRaisesRegex(p.Invalid,"上次创建"):
                self.command("setupGitHub",**args)
            self.assertEqual(gh.call_count,1)
            self.assertEqual(gh.call_args.args[0],["repo","create","example/demo","--private"])
        with patch.object(setup,"gh",return_value='{"nameWithOwner":"example/demo","isPrivate":true}'):
            self.command("setupGitHub",**dict(args,create=False))
        self.assertEqual(setup.origin(Path(project["repo"])),"example/demo")
        with self.assertRaisesRegex(p.Invalid,"已有其他"):
            self.command("setupGitHub",**dict(args,github="example/other"))

    def test_document_context_requires_opt_in_and_skips_links(self):
        source=self.root/"docs"
        source.mkdir()
        (source/"README.md").write_text("这是本项目的背景资料")
        (source/"AGENTS.md").symlink_to(source/"README.md")
        (source/"SKILL.md").write_text("password=" + "example_long_secret_1234")
        data=self.payload(mode="existing",directory=str(source),inherit=False)
        with patch.object(p,"ask",return_value={**setup.TEMPLATES["work"],"background":"摘要"}) as ask:
            self.command("projectAI",**data)
            self.assertNotIn("这是本项目的背景资料",str(ask.call_args))
            self.command("projectAI",**data,useDocs=True)
            context=ask.call_args.args[1]["context"]
            self.assertEqual(context["README.md"],"这是本项目的背景资料")
            for k in ("AGENTS.md","SKILL.md","全局偏好"):
                self.assertNotIn(k,context)

    def test_clone_local_double_and_recognize_origin(self):
        self.b.linked=True
        def clone(args,where):
            self.assertEqual(args[:2],["repo","clone"])
            self.assertEqual(args[2],"example/demo")
            dest=Path(args[3])
            dest.mkdir()
            p.git(dest,"init","-q","-b","main")
            p.git(dest,"remote","add","origin","git@github.com:example/demo.git")
        with patch.object(setup,"gh",side_effect=clone):
            project=self.create(kind="dev",mode="clone",github="https://github.com/example/demo.git")
        self.assertEqual(project["github"],"example/demo")
        self.assertEqual(setup.origin(Path(project["repo"])),"example/demo")

    def test_notion_resume_after_lost_database_response(self):
        api=FakeAPI()
        def fail(path,method="GET",data=None):
            result=api(path,method,data)
            if path=="databases":
                raise p.Invalid("lost response")
            return result
        key=self.create()["id"]
        self.b.notion=Notion(self.b,fail)
        with self.assertRaisesRegex(p.Invalid,"lost response"):
            self.command("provision",project=key)
        self.b.notion=Notion(self.b,api)
        self.command("provision",project=key)
        self.assertEqual(len(api.dbs),1)
        self.assertEqual(len(api.pages),1)
        self.assertIn("binding",self.b.projects[key])
