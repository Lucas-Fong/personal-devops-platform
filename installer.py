"""Transactional swap of the signed local Nexus app. Never touches user settings."""
import ctypes
import json
import os
from pathlib import Path
import plistlib
import shutil
import tempfile
import uuid

import pipeline as p

TARGET = Path.home()/"Applications/Nexus.app"


def identity(path):
    return plistlib.loads((path/"Contents/Info.plist").read_bytes())["CFBundleIdentifier"]


def lifecycle(action, app):
    return p.run(["/usr/bin/swift", str(p.PROJECT/"lifecycle.swift"), action, str(app), identity(app)],
                 app.parent, timeout=45)


def swap(left, right):
    fn = ctypes.CDLL(None, use_errno=True).renamex_np
    fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    if fn(os.fsencode(left), os.fsencode(right), 2):  # RENAME_SWAP on macOS
        raise OSError(ctypes.get_errno(), "应用目录无法原子交换")


def copy_verified(source, target, checksum):
    p.run(["/usr/bin/ditto", str(source),str(target)],target.parent,timeout=120)
    if p.verify(target) != checksum:
        raise p.Invalid("复制后签名或校验值不符")


def replace(candidate, target, folder, expected, checksum, notify):
    """Keep a signed backup before requesting a graceful quit. Fail closed on concurrent edits."""
    if target.is_symlink() or target.parent.is_symlink() or not target.is_dir():
        raise p.Invalid("未找到可安全替换的 Nexus 安装目录")
    if candidate.name != target.name or p.verify(candidate) != checksum:
        raise p.Invalid("验收包已经变化")
    if p.verify(target) != expected:
        raise p.Invalid("本机 Nexus 已由其他操作更新，保留当前安装，请核对后再安装")
    if identity(candidate) != identity(target):
        raise p.Invalid("应用标识与本机版本不一致")
    if shutil.disk_usage(target).free < 300 * 1024**2:
        raise p.Invalid("本机剩余空间不足，无法同时保留备份和新应用")
    folder.mkdir(parents=True,exist_ok=True)
    backup_dir=folder/uuid.uuid4().hex
    backup_dir.mkdir(mode=0o700)
    backup=backup_dir/target.name
    copy_verified(target, backup, expected)
    with tempfile.TemporaryDirectory(prefix=".nexus-swap-",dir=target.parent) as td:
        staged=Path(td)/target.name
        copy_verified(candidate,staged,checksum)
        notify(str(backup), expected)
        if p.verify(target)!=expected:
            raise p.Invalid("备份期间安装版发生变化，已取消替换")
        was_running=lifecycle("stop",target)=="running"
        replaced=False
        try:
            if p.verify(target)!=expected:
                raise p.Invalid("应用退出时检测到外部更新")
            swap(staged,target)
            replaced=True
            if p.verify(target)!=checksum:
                raise p.Invalid("安装后校验失败")
            pid=lifecycle("start",target)
            return str(backup),pid
        except Exception as exc:
            if replaced:
                try:
                    lifecycle("stop",target)
                    swap(staged,target)
                    if p.verify(target)!=expected:
                        raise p.Invalid("回退校验失败")
                    if was_running:
                        lifecycle("start",target)
                except Exception as recovery:
                    raise p.Invalid(f"更新失败，自动回退未能核实，备份保存在 {backup}。{recovery}") from exc
                raise p.Invalid(f"更新失败，已回退到原安装版。{exc}") from exc
            if was_running:
                lifecycle("start",target)
            raise
