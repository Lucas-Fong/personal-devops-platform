"""No external Codex calls, desktop actions, or production queue writes."""
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock
import uuid

from board import Board
from codex_chat import Client
import pipeline as p
import release


class ConversationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.repo = self.home/"Nexus-本地工作台"
        self.repo.mkdir()
        self.board = Board(self.home/"queue", self.repo)
        self.addCleanup(self.board.db.close)
        self.board.linked = True
        self.board.change({"action":"add", "text":"测试工作树"})
        self.j = self.board.jobs["N-001"]
        self.j.update(base="a"*40, branch="codex/nexus-n-001", state="planning")

    def test_worktree_per_branch_and_generation(self):
        j, b = self.j, self.board
        tree = b.work(j)
        self.assertEqual(tree, Path.home()/".codex/worktrees/nexus-devops-n-001"/self.repo.name)
        self.assertNotEqual(b.work(dict(j, id="N-002")), tree)
        next_round = dict(j, generation=2)
        self.assertNotEqual(b.work(next_round), tree)
        self.assertEqual(b.branch(next_round), "codex/nexus-n-001-r2")
        # No real worktree or ref is written.
        path = self.home/"fake"/self.repo.name
        with patch.object(p, "git") as git, patch.object(p, "check_link") as check:
            release.link_task(self.repo, path, j["base"], b.branch(j))
            git.assert_called_with(self.repo, "worktree", "add", "--no-track", "-b",
                                   j["branch"], str(path), j["base"], timeout=300, stop=None)
            path.mkdir()
            git.reset_mock()
            release.link_task(self.repo, path, j["base"], b.branch(j))
            git.assert_not_called()
            self.assertEqual(check.call_count, 2)
        with self.assertRaises(p.Invalid):
            release.link_task(self.repo, path, j["base"], "main")
        with self.assertRaises(p.Invalid):
            p.check_link(self.repo, self.repo, j["branch"])

    def test_folder_action_and_links_work_during_development(self):
        j, b = self.j, self.board
        tid = str(uuid.uuid4())
        j["sessions"] = [dict(id=tid)]
        b.running[j["id"]] = threading.Event()
        def action(name, **args):
            b.change(dict(action=name,id=j["id"],rev=j["rev"], **args))
        with patch.object(p,"run") as run:
            action("folder")
            run.assert_called_with(["/usr/bin/open", str(self.repo)], b.home)
            action("conversation", thread=tid)
            run.assert_called_with(["/usr/bin/open","codex://threads/"+tid], b.home)
            with self.assertRaises(p.Invalid):
                action("conversation",thread=str(uuid.uuid4()))
            with self.assertRaises(p.Invalid):
                action("conversation",thread="file:///tmp")
            self.assertEqual(run.call_count, 2)

    def test_resume_single_thread_across_stages_and_restart(self):
        j,b = self.j,self.board
        tid = str(uuid.uuid4())
        seen = []
        def ask(work, data, **opts):
            self.assertEqual(work,b.work(j))
            self.assertEqual(opts["project"],self.repo)
            seen.append(opts["thread_id"])
            opts["on_thread"](tid)
            self.assertEqual(j["conversation"]["id"],tid)
            return {}
        with patch.object(p,"ask",side_effect=ask), patch.object(p,"check_link"):
            b.ask(j,{},threading.Event(),plan=True)
            b.update(j,"waiting","需补充")
            b.change(dict(action="feedback",id=j["id"],rev=j["rev"],text="新补充"))
            b.ask(j,{"补充":j["feedback"]},threading.Event(),plan=True)
            b.ask(j,{},threading.Event())
            b.update(j,"paused","保留进度",rounds=1)
            b=Board(b.home,b.repo)
            self.addCleanup(b.db.close)
            b.linked=True
            j=b.jobs["N-001"]
            b.ask(j,{},threading.Event())
        self.assertEqual(seen,[None,tid,tid,tid])
        self.assertEqual(j["conversation"]["phase"],"返修")
        self.assertEqual(j["conversation"]["turns"],4)
        self.assertNotIn("sessions", j)
        with patch.object(p,"run") as run:
            b.change(dict(action="conversation",thread=tid,id=j["id"],rev=j["rev"]))
            run.assert_called_once_with(["/usr/bin/open","codex://threads/"+tid],b.home)

    def test_legacy_history_unchanged(self):
        j,b=self.j,self.board
        old = [dict(id=str(uuid.uuid4()),phase=k) for k in ("历史整理","拆解","开发")]
        j.update(sessions=old)
        j.pop("conversation",None)
        b.update(j,"review","待验收")
        self.assertEqual(j["sessions"],old)
        self.assertNotIn("chatPending",j)
        self.assertNotIn("conversation",j)

    def test_review_acceptance_sync_is_idempotent_and_never_authorizes_push(self):
        j,b=self.j,self.board
        entry = dict(id=str(uuid.uuid4()), title="测试")
        artifact=self.home/"candidate.app"
        artifact.mkdir()
        b.update(j,"review","交付",conversation=entry,sha="c"*40,passed=8,
                 checks=["手动检查"],artifact=str(artifact))
        first=j["chatPending"][0]
        self.assertIn("8 项自动测试通过",first["text"])
        with patch("codex_chat.converse",side_effect=p.Invalid("暂时离线")):
            b.sync_note(j,first,threading.Event())
        self.assertTrue(j["chatError"])
        self.assertEqual(j["state"],"review")
        b.change(dict(action="accept",id=j["id"],rev=j["rev"]))
        self.assertEqual(len(j["chatPending"]),2)
        self.assertIn("尚未推送",j["chatPending"][1]["text"])
        rev=j["rev"]
        with patch("codex_chat.converse",return_value={"action":"release"}) as call:
            for note in list(j["chatPending"]):
                b.sync_note(j,note,threading.Event())
            self.assertEqual([c.args[-2] for c in call.call_args_list],[entry["id"]]*2)
        self.assertFalse(j["chatPending"])
        self.assertEqual((j["state"],j["rev"]),("accepted",rev))

    def test_different_thread_cannot_replace_the_original(self):
        j,b=self.j,self.board
        tid=str(uuid.uuid4())
        j["conversation"]=dict(id=tid,at="now",turns=1)
        def ask(work,data,**opts):
            opts["on_thread"](str(uuid.uuid4()))
        with patch.object(p,"check_link"), patch.object(p,"ask",side_effect=ask):
            with self.assertRaises(p.Invalid):
                b.ask(j,{},threading.Event())
        self.assertEqual(j["conversation"]["id"],tid)

    def test_no_edit_after_branch_changed(self):
        with patch.object(p,"check_link",side_effect=p.Invalid("changed")), patch.object(p,"ask") as ask:
            with self.assertRaises(p.Invalid):
                self.board.ask(self.j,{},threading.Event())
            ask.assert_not_called()

    def test_only_final_message_is_used(self):
        c = Client(SimpleNamespace(),None,2)
        c.read = Mock(side_effect=[
            dict(method="item/completed",params={"item":dict(type="agentMessage",text="进展",phase="commentary")}),
            dict(method="item/completed",params={"item":dict(type="agentMessage",text='{"answer":"ok"}',phase="final_answer")}),
            dict(method="turn/completed",params={"turn":{"status":"completed"}})])
        c.receive()
        self.assertFalse(c.answer)
        c.receive()
        c.receive()
        self.assertEqual(c.answer,'{"answer":"ok"}')
        self.assertEqual(c.finished["status"],"completed")

    def test_reject_wrong_sandbox_before_turn(self):
        c=Client(SimpleNamespace(), None, 10)
        c.send=Mock()
        c.call=Mock(side_effect=[{},dict(config={}),dict(data=[]),
                                 dict(runtimeWorkspaceRoots=[str(self.repo)],cwd=str(self.repo),
                                      sandbox=dict(type="dangerFullAccess"))])
        callback=Mock()
        with self.assertRaises(p.Invalid):
            c.run(self.repo,self.home,"测试","只读","输入",p.PLAN,True,callback)
        callback.assert_not_called()
        self.assertFalse(any(args[0][0]=="turn/start" for args in c.call.call_args_list))

    def test_writer_recovery_keeps_prior_thread_and_uses_new_one_after_restart(self):
        b,j = self.board,self.j
        prior, replacement = str(uuid.uuid4()),str(uuid.uuid4())
        j["conversation"]=dict(id=prior,title="历史",at="yesterday",turns=6)
        def resume(work,data,**options):
            self.assertEqual(options["thread_id"],prior)
            options["on_thread"](replacement,forked_from=prior)
            return {}
        with patch.object(p,"check_link"),patch.object(p,"ask",side_effect=resume):
            b.ask(j, {}, threading.Event())
        restarted=Board(b.home,b.repo)
        self.addCleanup(restarted.db.close)
        j=restarted.jobs[j["id"]]
        self.assertEqual(j["conversation"]["id"],replacement)
        self.assertEqual(j["conversation"]["turns"],7)
        self.assertEqual([old["id"] for old in j["priorConversations"]],[prior])
        with patch.object(p,"run") as run:
            for thread in prior,replacement:
                restarted.change(dict(id=j["id"],rev=j["rev"],action="conversation",thread=thread))
                self.assertEqual(run.call_args.args[0][-1],"codex://threads/"+thread)

    def test_only_rejected_resume_can_fork_and_send_once(self):
        from codex_chat import WriterBusy
        tid,other=str(uuid.uuid4()),str(uuid.uuid4())
        for case in ("idle","active","inProgress","changed","mismatch","unsafe","receipt","unrelated","turn-error"):
            with self.subTest(case=case):
                c=Client(SimpleNamespace(),None,10)
                c.send=Mock()
                calls=[]
                callback=Mock()
                def call(method, **kw):
                    calls.append(method)
                    if method=="initialize":return {}
                    if method=="config/read":return {"config":{}}
                    if method=="thread/resume":
                        if case=="unrelated":raise p.Invalid("offline")
                        raise WriterBusy("already has an active writer")
                    if method=="thread/read":
                        state="active" if case=="active" else "notLoaded"
                        last="B" if case=="changed" and calls.count(method)>1 else "A"
                        return {"thread":dict(id=tid,status={"type":state},
                                              turns=[dict(id=last,items=[],status="inProgress" if case=="inProgress" else "completed")])}
                    if method=="thread/fork":
                        self.assertEqual(kw["threadId"],tid)
                        self.assertEqual(kw["lastTurnId"],"A")
                        self.assertEqual(kw["approvalPolicy"],"never")
                        self.assertFalse(kw["ephemeral"])
                        return dict(thread=dict(id=other,ephemeral=False,forkedFromId="wrong" if case=="mismatch" else tid),
                                    cwd=str(self.home),runtimeWorkspaceRoots=[str(self.home)],
                                    sandbox=dict(type="workspaceWrite",networkAccess=case=="unsafe"))
                    if method=="turn/start":
                        self.assertEqual(kw["threadId"],other)
                        if case=="turn-error":raise p.Invalid("already has an active writer")
                        c.finished={"status":"completed"}
                        c.answer="{}"
                        return {}
                    self.fail(method)
                c.call=call
                def run():
                    return c.run(self.repo,self.home,"测试","开发","补充",p.RESULT,False,callback,
                                 thread_id=tid,receipt="仅记录" if case=="receipt" else None)
                if case=="idle":
                    self.assertEqual(run(),{})
                    callback.assert_called_once_with(other,forked_from=tid)
                else:
                    with self.assertRaises(p.Invalid):
                        run()
                    callback.assert_not_called()
                self.assertEqual(calls.count("turn/start"),int(case in ("idle","turn-error")))
                self.assertEqual(calls.count("thread/fork"),int(case not in ("active","inProgress","receipt","unrelated")))

    def test_worker_rejects_writer_error_for_another_thread(self):
        from codex_chat import WriterBusy
        tid = str(uuid.uuid4())
        for sent,expected in ((tid,WriterBusy),("other",p.Invalid)):
            c=Client(SimpleNamespace(),None,10)
            c.send=Mock()
            c.receive=Mock(return_value={"id":1,"error":{"message":f"thread {sent} already has an active writer"}})
            with self.assertRaises(p.Invalid) as err:
                c.call("thread/resume",threadId=tid)
            self.assertIs(type(err.exception),expected)
