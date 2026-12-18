"""Local-only Nexus beta packaging. Never launch, install, change refs or contact GitHub."""
import os
from pathlib import Path
import plistlib
import re

import pipeline as p

FOLDER = Path("docs/distribution/github")
NAME = "Nexus（内测版）"
IDENTITY = dict(CFBundleIdentifier="com.lucasfong.codex-notch.beta", CFBundlePackageType="APPL",
                CFBundleName=NAME, CFBundleDisplayName=NAME, NexusEdition="beta")


def output_folder(work):
    folder = work / FOLDER
    if not folder.is_dir() or folder.resolve() != work.resolve() / FOLDER:
        raise p.Invalid("该提交缺少独立的内测包目录，或目录指向工作树外")
    return folder


def reserve(home, work, version, remote_tags=()):
    # Reservations survive deletion of a DMG and span all tasks on this Mac.
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise p.Invalid("内测包需要三段式版本号")
    catalog = home / "beta"
    catalog.mkdir(exist_ok=True, mode=0o700)
    if catalog.resolve() != home.resolve() / "beta":
        raise p.Invalid("内测产物目录不可使用符号链接")
    prefix = "Nexus-" + version + "-beta."
    existing = [item.name for folder in (output_folder(work), catalog) for item in folder.iterdir()]
    existing.extend("Nexus-" + tag[1:] for tag in remote_tags if tag.startswith("v"))
    for repo in (work, home / "mirror.git"):
        if (repo / "HEAD").is_file() or repo == work:
            tags = p.git(repo, "tag", "--list", f"v{version}-beta.*")
            existing.extend("Nexus-" + tag[1:] for tag in tags.splitlines())
    pattern = re.compile(re.escape(prefix) + r"([1-9][0-9]{0,17})(?:\.dmg)?$")
    n = max((int(m[1]) for item in existing if (m := pattern.fullmatch(item))), default=0) + 1
    reservation = catalog / (prefix + str(n))
    reservation.mkdir(mode=0o700)
    return reservation, str(n)


def prepare(build, version, revision):
    # Never allow a project-supplied plist to override the executable or permissions.
    fragment = build / "docs/distribution/beta.plist"
    if not fragment.is_file() or plistlib.loads(fragment.read_bytes()) != IDENTITY:
        raise p.Invalid("此提交的内测标识与打包约定不符")
    if not (build / "Sources/NotchUsageCore/NexusEdition.swift").is_file():
        raise p.Invalid("当前提交不支持内测版隔离")
    path = build / p.PLIST
    info = plistlib.loads(path.read_bytes())
    if (info.get("CFBundleIdentifier") != "com.lucasfong.codex-notch"
            or info.get("CFBundleExecutable") != "NotchUsage"
            or (info.get("CFBundleShortVersionString"), info.get("CFBundleVersion")) != version):
        raise p.Invalid("源码的应用标识或版本号与基线不一致")
    info.update(IDENTITY, NexusBetaRevision=revision)
    path.write_bytes(plistlib.dumps(info))
    return info


def check_contents(app):
    # The public image may contain only the files shipped by the current bundle scripts.
    allowed = {"Info.plist", "MacOS/NotchUsage", "MacOS/wecom-cli", "_CodeSignature/CodeResources",
               "Resources/PicGoCoreWorker.cjs", "Resources/AppIcon.icns", "Resources/FloatingBallIcon.png",
               "Resources/WeComCLI-LICENSE.txt"}
    directories = {"Contents", "Contents/MacOS", "Contents/Resources", "Contents/Resources/SidebarIcons",
                   "Contents/_CodeSignature"}
    for file in app.rglob("*"):
        path = file.relative_to(app).as_posix()
        resource = path.removeprefix("Contents/")
        if (file.is_symlink() or not (path in directories if file.is_dir() else
                file.is_file() and path.startswith("Contents/") and (resource in allowed or
                re.fullmatch(r"Resources/SidebarIcons/[A-Za-z0-9_-]+\.(?:png|svg|icns)", resource)))):
            raise p.Invalid("内测包出现未核对的文件，已停止公开发布 · " + path)


def verify_bundle(app, info):
    if (app.is_symlink() or app.name != NAME + ".app"
            or plistlib.loads((app / "Contents/Info.plist").read_bytes()) != info):
        raise p.Invalid("内测应用的文件名或版本信息不符")
    check_contents(app)
    return p.verify(app, beta=True)


def image(stage, app, name, info, stop):
    source = stage / "volume"
    source.mkdir()
    expected = verify_bundle(app, info)
    app.rename(source / app.name)
    (source / "Applications").symlink_to("/Applications")
    dmg = stage / name
    mount = stage / "mount"
    mount.mkdir()
    def disk(*args):
        p.run(["/usr/bin/hdiutil", *args], stage, timeout=180, stop=stop)
    disk("create", "-quiet", "-fs", "HFS+", "-format", "UDZO", "-volname", "Nexus Beta",
         "-srcfolder", str(source), str(dmg))
    disk("verify", str(dmg))
    # Always wait for attach/detach, even when cancellation arrives during the mount.
    p.run(["/usr/bin/hdiutil", "attach", "-readonly", "-nobrowse", "-noautoopen",
           "-mountpoint", str(mount), str(dmg)], stage, timeout=90)
    try:
        if verify_bundle(mount / app.name, info) != expected:
            raise p.Invalid("镜像中的可执行文件与签名后的文件不一致")
        if not (mount / "Applications").is_symlink() or os.readlink(mount / "Applications") != "/Applications":
            raise p.Invalid("应用程序快捷方式不正确")
    finally:
        p.run(["/usr/bin/hdiutil", "detach", str(mount)], stage, timeout=90)
    return dmg
