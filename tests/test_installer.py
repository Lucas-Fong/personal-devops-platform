import plistlib
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import threading

import pipeline as p
import installer
from board import Board


@unittest.skipUnless(sys.platform == "darwin", "macOS installer")
class Installation(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        self.target = self.home/"Apps/Nexus Test.app"
        self.next = self.home/"releases/Nexus Test.app"
        self.old = self.make(self.target, "1")
        self.new = self.make(self.next, "2")

    def make(self,path,build):
        folder = path/"Contents/MacOS"
        folder.mkdir(parents=True)
        shutil.copyfile("/usr/bin/true",folder/"NotchUsage")
        (folder/"NotchUsage").chmod(0o755)
        (path/"Contents/Info.plist").write_bytes(plistlib.dumps(dict(
            CFBundleIdentifier="com.lucasfong.codex-notch.devops",CFBundleVersion=build,
            CFBundleName="Nexus Test",CFBundleExecutable="NotchUsage",CFBundlePackageType="APPL")))
        p.run(["/usr/bin/codesign","--force","--sign","-",str(path)],self.home)
        return p.verify(path)

    def change(self):
        return installer.replace(self.next,self.target,self.home/"backups",self.old,self.new,
                                 lambda backup,before: self.assertEqual(p.verify(Path(backup)),before))

    def test_failed_start_restores_previous_binary(self):
        with patch.object(installer,"lifecycle",side_effect=["running",p.Invalid("bad launch"),"idle","123"]):
            with self.assertRaisesRegex(p.Invalid,"已回退"):
                self.change()
        self.assertEqual(p.verify(self.target),self.old)

    def test_will_not_force_quit_or_overwrite_external_changes(self):
        with patch.object(installer,"lifecycle",side_effect=p.Invalid("refused")) as lifecycle:
            with self.assertRaisesRegex(p.Invalid,"refused"):
                self.change()
            lifecycle.assert_called_once_with("stop",self.target)
            self.assertEqual(p.verify(self.target),self.old)
            self.old="external"
            with self.assertRaisesRegex(p.Invalid,"其他操作更新"):
                self.change()
            self.assertEqual(lifecycle.call_count,1)

    def test_install_gate_and_rollback(self):
        with patch.object(Board,"refresh"):
            board=Board(self.home)
        self.addCleanup(board.db.close)
        board.main="a"*40
        board.target=self.target
        def create():
            j=board.jobs[board.change(dict(action="add",text="test"))["id"]]
            board.update(j,"staged","staged",base=board.main,sha=j["id"]*8,artifact=str(self.next),
                         passed=20,checksum=self.new)
            return j
        a,b=create(),create()
        board.sync_requested=False
        self.assertEqual(board.select()[1],"installing")
        with patch.object(installer,"lifecycle",side_effect=["running","121","running","122"]):
            board.install(a)
            self.assertEqual(a["state"],"review")
            self.assertEqual(p.verify(self.target),self.new)
            self.assertIsNone(board.select())
            board.change(dict(action="rollback",id=a["id"],rev=a["rev"]))
            self.assertEqual(board.select()[1],"rollingback")
            board.install(a,undo=True)
            self.assertEqual(a["state"],"paused")
            self.assertEqual(p.verify(self.target),self.old)
            self.assertIsNone(board.select())
            board.change(dict(action="settings",pause=False))
            self.assertEqual(board.select()[0],b)
        self.assertEqual(p.verify(Path(a["lastBackup"])),self.new)

if __name__=="__main__":
    unittest.main()
