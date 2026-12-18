"""Exercise local DMG isolation with disposable data and repositories only."""
import json
import shutil
from pathlib import Path
import plistlib
import tempfile
import threading
import unittest
from unittest.mock import patch

import beta_dmg as beta
from board import Board
import beta_release as channel
import pipeline as p


class BetaPackaging(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.home = root/"board"
        self.repo = root/"repo"
        self.repo.mkdir()
        p.git(self.repo, "init", "-q", "-b", "main")
        for directory in ("Resources", "Sources/NotchUsageCore", beta.FOLDER):
            (self.repo/directory).mkdir(parents=True)
        self.original = dict(CFBundleIdentifier="com.lucasfong.codex-notch", CFBundleExecutable="NotchUsage",
                             CFBundleShortVersionString="1.13.0", CFBundleVersion="18", NSUsage="preserve")
        (self.repo/p.PLIST).write_bytes(plistlib.dumps(self.original))
        p.git(self.repo, "add", ".")
        p.commit(self.repo, "main")
        self.base = p.head(self.repo)
        p.git(self.repo, "switch", "-c", "codex/test")
        (self.repo/"docs/distribution/beta.plist").write_bytes(plistlib.dumps(beta.IDENTITY))
        (self.repo/beta.FOLDER/"README.md").write_text("output")
        (self.repo/"Sources/NotchUsageCore/NexusUpdateChecker.swift").write_text(
            '"https://github.com/Lucas-Fong/Nexus"\n"repos/Lucas-Fong/Nexus/"')
        (self.repo/"Sources/NotchUsageCore/NexusEdition.swift").write_text("// test")
        p.git(self.repo, "add", ".")
        p.commit(self.repo, "beta")
        self.sha = p.head(self.repo, "HEAD")
        self.board = Board(self.home, self.repo)
        self.addCleanup(self.board.db.close)
        key = self.board.change(dict(action="add", text="本地打包"))["id"]
        self.j = self.board.jobs[key]
        self.board.update(self.j, "review", "tested", base=self.base, sha=self.sha, passed=589,
                          checksum="local", artifact="local.app", accepted="")

    def act(self, action, **kwargs):
        return self.board.change(dict(id=self.j["id"], rev=self.j["rev"], action=action), **kwargs)

    def test_private_files_and_links_are_excluded_from_distribution(self):
        app=self.home/"Sample.app"
        assets=app/"Contents/Resources/SidebarIcons"
        assets.mkdir(parents=True)
        (assets/"ok.png").touch()
        beta.check_contents(app)
        for name in ("secret.env", "Source.swift", ".git", "local-config.json"):
            (assets/name).touch()
            with self.assertRaises(p.Invalid):
                beta.check_contents(app)
            (assets/name).unlink()
        (assets/"link.png").symlink_to(assets/"ok.png")
        with self.assertRaises(p.Invalid):
            beta.check_contents(app)

    def test_public_feed_is_scoped_and_fails_closed_on_unknown_implementation(self):
        path=self.repo/"Sources/NotchUsageCore/NexusUpdateChecker.swift"
        channel.public_feed(self.repo)
        channel.public_feed(self.repo)
        self.assertEqual(path.read_text().count("Lucas-Fong/Nexus-Beta"),2)
        path.write_text("unrecognized")
        with self.assertRaises(p.Invalid):
            channel.public_feed(self.repo)
        self.assertEqual(path.read_text(),"unrecognized")

    def test_revision_checks_tags_files_and_other_tasks(self):
        p.git(self.repo,"tag","v1.13.0-beta.3")
        (self.repo/beta.FOLDER/"Nexus-1.13.0-beta.7.dmg").write_bytes(b"old")
        self.assertEqual(beta.reserve(self.home,self.repo,"1.13.0")[1],"8")
        self.assertEqual(beta.reserve(self.home,self.repo,"1.13.0")[1],"9")
        with self.assertRaises(p.Invalid):
            beta.reserve(self.home,self.repo,"../bad")

    def test_unexpected_plist_and_symlink_rejected(self):
        (self.repo/"docs/distribution/beta.plist").write_bytes(plistlib.dumps(dict(beta.IDENTITY, added=True)))
        with self.assertRaises(p.Invalid):
            beta.prepare(self.repo, ("1.13.0","18"), "1")
        directory = self.repo/beta.FOLDER
        directory.rename(self.home/"elsewhere")
        directory.symlink_to(self.home/"elsewhere")
        with self.assertRaises(p.Invalid):
            beta.output_folder(self.repo)

    def request(self):
        return dict(action="publishDistribution", project="nexus", sha=self.base, version="1.13.0",
                    previous="", confirm="Lucas-Fong/Nexus-Beta@release/beta")

    def enable(self):
        b = self.board
        b.linked = b.sync_remote = True
        b.sync_requested = False
        b.target, b.synced = self.home/"never-install", "synced"
        return b

    def test_visibility_or_owner_change_blocks_all_writes(self):
        for row in (dict(id=1,full_name=channel.SOURCE,visibility="private"),
                    dict(id=1485305654,full_name=channel.SOURCE,visibility="public")):
            with patch.object(channel,"github",return_value=json.dumps(row)) as gh:
                with self.assertRaises(p.Invalid):
                    channel.destinations(self.home)
                self.assertEqual(gh.call_count,1)

    def test_explicit_local_confirmation_only_and_private_state(self):
        b = self.board
        with self.assertRaises(p.Invalid):
            self.act("beta")
        req = self.request()
        with self.assertRaises(p.Invalid):
            b.change(req)
        self.enable()
        with patch("beta_release.threading.Thread") as thread:
            for fields in (dict(sha=self.sha),dict(previous="old"),dict(confirm=""),dict(project="dev"),dict(id=self.j["id"])):
                with self.assertRaises(p.Invalid):
                    b.change(dict(req,**fields))
            for origin in ("notion","auto"):
                with self.assertRaises(p.Invalid):
                    b.change(req,origin=origin)
            with self.assertRaises(p.Invalid):
                b.change(req,remote={"id":"notion"})
            thread.assert_not_called()
            b.change(req)
            thread.return_value.start.assert_called_once()
            self.assertTrue(b.build_busy())
            self.assertEqual(self.j["state"],"review")
            with self.assertRaises(p.Invalid):
                b.change(req)
            again=Board(self.home,self.repo)
            self.addCleanup(again.db.close)
            self.assertEqual(list(again.jobs),[self.j["id"]])
            self.assertIn("中断",again.view()["distribution"]["message"])
            self.assertFalse(again.distribution.busy)
            self.assertEqual(again.jobs[self.j["id"]]["state"],"review")

    def test_stop_precedes_push_and_locked_request_cannot_be_interrupted(self):
        b = self.enable()
        with patch("beta_release.threading.Thread"):
            b.change(self.request())
        action = dict(self.request(),action="stopDistribution", previous=b.distribution.state["run"])
        b.change(action)
        with self.assertRaises(p.Stopped):
            b.distribution.protect()
        b.distribution.stop = threading.Event()
        b.distribution.protect()
        with self.assertRaises(p.Invalid):
            b.change(action)

    def isolated_publish(self, request=None, bad_digest=False, drift=False):
        # Temporary local Git remote. Never contacts GitHub or builds an actual DMG.
        p.git(self.repo,"branch","-f","main",self.sha)
        rows = getattr(self,"rows",{})
        self.rows = rows
        refs = getattr(self,"public_refs",{})
        self.public_refs = refs
        commands = self.commands = []
        def gh(root, *args):
            commands.append(args[:2])
            if args[0] == "api":
                if args[1] in ("repos/"+channel.PROJECT, "repos/"+channel.SOURCE):
                    name=args[1].removeprefix("repos/")
                    public=name == channel.PROJECT
                    return json.dumps(dict(full_name=name, id=1502152251 if public else 1485305654,archived=False,
                            visibility="public" if public else "private", permissions=dict(push=True)))
                self.assertTrue(args[1].startswith("repos/Lucas-Fong/Nexus-Beta/"))
                self.assertNotIn(self.sha, " ".join(args))
                if "git/matching-refs" in args[1]:
                    return json.dumps([dict(ref=k,object=v) for k,v in refs.items()])
                if args[1].endswith("/git/refs"):
                    self.assertIn("sha=" + channel.PUBLIC_ROOT, args)
                    ref = next(arg[4:] for arg in args if arg.startswith("ref="))
                    self.assertNotIn(ref, refs)
                    refs[ref]=dict(sha=channel.PUBLIC_ROOT,type="commit")
                    return "{}"
                if "/git/ref/tags/" in args[1]:
                    return json.dumps(dict(object=refs["refs/tags/"+args[1].split("/")[-1]]))
                if args[1].endswith("/releases/7"):
                    if "PATCH" in args:
                        self.assertIn("make_latest=false",args)
                        rows["draft"] = False
                    return json.dumps(rows)
                return json.dumps([rows] if rows else [])
            if args[1] == "create":
                self.assertIn("--draft",args)
                self.assertIn("--verify-tag",args)
                self.assertIn("--prerelease",args)
                self.assertIn(channel.PUBLIC_ROOT,args)
                self.assertNotIn(self.sha, " ".join(args))
                self.assertIn(channel.PROJECT,args)
                rows.update(id=7, tag_name=args[2],draft=True,prerelease=True,assets=[])
            elif args[1] == "upload":
                path=Path(args[3])
                self.assertNotIn("--clobber",args)
                rows["assets"] = [dict(name=path.name,state="uploaded",id=11,size=path.stat().st_size,
                                       digest="sha256:"+("0"*64 if bad_digest else p.digest(path)))]
            else:
                self.fail(args)
        def package(build, *, beta, stop):
            self.assertTrue(beta)
            self.assertEqual(plistlib.loads((build/p.PLIST).read_bytes())["NexusEdition"],"beta")
            self.assertFalse((build/"test.log").exists())
            self.assertEqual((build/"Sources/NotchUsageCore/NexusUpdateChecker.swift").read_text().count("Lucas-Fong/Nexus-Beta"),2)
            return build/"Test.app"
        def tests(build,**kwargs):
            (build/"test.log").touch()
            return 600
        def image(stage, app, name, info, stop):
            path=stage/name
            path.write_bytes(b"isolated sample")
            if drift:
                p.git(self.repo,"branch","-f","main",self.base)
            return path
        def report(message, **fields):
            if "artifact" in fields:
                self.saved = fields["artifact"]
        with (patch.object(channel.release,"destination",return_value=str(self.repo)), patch.object(channel,"github",gh),
              patch.object(channel,"anonymous",side_effect=lambda _,tag: rows if rows.get("tag_name")==tag else {}),
              patch.object(p,"test_build",tests),patch.object(p,"package",package),patch.object(beta,"image",image),
              patch.object(shutil,"disk_usage",return_value=shutil._ntuple_diskusage(10**10,0,10**10))):
            return channel.publish(self.home, request or dict(self.request(),sha=self.sha), threading.Event(), report, lambda:None)

    def test_only_private_branch_and_tag_pushed_draft_checked_and_retry_idempotent(self):
        p.git(self.repo,"tag","v1.13.0-beta.8",self.base)
        link = self.isolated_publish()
        self.assertEqual(link,"https://github.com/Lucas-Fong/Nexus-Beta/releases/tag/v1.13.0-beta.9")
        self.assertEqual(self.public_refs["refs/tags/v1.13.0-beta.9"]["sha"], channel.PUBLIC_ROOT)
        self.assertNotIn("Nexus-Beta",(self.repo/"Sources/NotchUsageCore/NexusUpdateChecker.swift").read_text())
        self.assertEqual(p.head(self.repo,channel.HEAD),self.sha)
        self.assertEqual(p.head(self.repo,"refs/tags/v1.13.0-beta.9"),self.sha)
        self.assertEqual(p.head(self.repo),self.sha)
        self.assertEqual(self.saved["passed"],600)
        saved = self.home/"beta"/Path(self.saved["name"]).stem
        self.assertEqual(json.loads((saved/"manifest.json").read_text()),self.saved)
        self.assertEqual(p.digest(saved/self.saved["name"]),self.saved["sha256"])
        self.assertFalse(list(self.repo.rglob("*.dmg")))
        self.assertFalse(self.rows["draft"])
        self.assertEqual(self.j["state"],"review")
        self.assertEqual(self.isolated_publish(dict(self.request(),sha=self.sha,artifact=self.saved)),link)
        self.assertFalse(any(c[0]=="release" for c in self.commands))

    def test_bad_attachment_never_published_and_retry_rejects_local_changes(self):
        with self.assertRaisesRegex(p.Invalid,"SHA-256"):
            self.isolated_publish(bad_digest=True)
        self.assertTrue(self.rows["draft"])
        (self.home/"beta"/Path(self.saved["name"]).stem/self.saved["name"]).write_bytes(b"changed")
        with self.assertRaisesRegex(p.Invalid,"已变更"):
            self.isolated_publish(dict(self.request(),sha=self.sha,artifact=self.saved))

    def test_no_publication_if_main_moved(self):
        with self.assertRaisesRegex(p.Invalid,"main 有更新"):
            self.isolated_publish(drift=True)
        self.assertFalse(self.rows)
        self.assertFalse(p.git(self.repo,"branch","--list","release/beta"))
        self.assertFalse(p.git(self.repo,"tag","--list"))
