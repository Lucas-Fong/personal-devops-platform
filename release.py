"""Publish only an explicitly accepted, tested local revision. Never force a ref."""
import os
import re
import tempfile
from pathlib import Path

import pipeline as p

VERSION = re.compile(r"(0|[1-9][0-9]{0,3})(\.(0|[1-9][0-9]{0,3})){2}")


def next_version(current):
    if not VERSION.fullmatch(current or ""):
        return ""
    major, minor, patch = map(int, current.split("."))
    if patch < 9999:
        return f"{major}.{minor}.{patch + 1}"
    if minor < 9999:
        return f"{major}.{minor + 1}.0"
    return f"{major + 1}.0.0" if major < 9999 else ""


def destination():
    url = p.git(p.REPO, "remote", "get-url", "--push", "origin")
    if not re.fullmatch(r"(https://github\.com/|git@github\.com:)Lucas-Fong/Nexus(?:\.git)?", url, re.I):
        raise p.Invalid("origin 与 Nexus 仓库不符，已停止推送")
    return url


def remote(root, *args, timeout=120, stop=None):
    env = {k: v for k, v in p.ENV.items() if k not in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")}
    if os.getenv("SSH_AUTH_SOCK"):
        env["SSH_AUTH_SOCK"] = os.environ["SSH_AUTH_SOCK"]
    return p.git(root, *args, env=env, timeout=timeout, stop=stop)


def link_task(repo, work, base, branch, stop=None):
    """Fetch pinned objects without moving any project branch or tracking ref."""
    if not re.fullmatch(r"[0-9a-f]{40}", base) or not re.fullmatch(r"codex/nexus-n-\d+(-r\d+)?", branch):
        raise p.Invalid("需求分支或基线无效")
    if not work.exists():
        work.parent.mkdir(parents=True, exist_ok=True)
        if work.parent.is_symlink() or work.is_symlink():
            raise p.Invalid("需求目录不能是符号链接")
        try:
            p.git(repo, "ls-tree", "-r", "--name-only", base, stop=stop)
        except p.Invalid:
            remote(repo, "-c", "fetch.unpackLimit=1", "fetch", "--refetch", "--no-tags",
                   "--no-recurse-submodules", "--no-write-fetch-head", "--no-auto-maintenance",
                   destination(), base, timeout=300, stop=stop)
        p.git(repo, "worktree", "add", "--no-track", "-b", branch, str(work), base,
              timeout=300, stop=stop)
    p.check_link(repo, work, branch, base)


def refs(root, url, tag):
    lines = remote(root, "ls-remote", "--refs", url, "refs/heads/main", tag)
    return {name: sha for sha, name in (line.split() for line in lines.splitlines())}


def sync_main(home, repo):
    """Resolve branch drift without fetching into the user's repository."""
    url = destination()
    lines = remote(home, "ls-remote", "--refs", url, "refs/heads/main")
    sha, ref = lines.split()
    if ref != "refs/heads/main" or not re.fullmatch("[a-f0-9]{40}", sha):
        raise p.Invalid("未查到 GitHub main")
    cache = home / "mirror.git"
    if not (cache/"HEAD").exists():
        p.git(home, "init", "--bare", "--quiet", "-b", "main", str(cache))
    if not (cache/"refs/heads/main").exists() or p.head(cache) != sha:
        remote(cache, "fetch", "--quiet", "--depth=1", "--no-tags", "--no-recurse-submodules",
               url, "refs/heads/main")
        sha = p.head(cache, "FETCH_HEAD")
        p.git(cache, "update-ref", "refs/heads/main", sha)
    return cache, sha


def prepare(work, sha, target, number):
    if p.head(work, "HEAD") != sha or p.git(work, "status", "--porcelain"):
        raise p.Invalid("工作目录已变更，请重新验收")
    old, build = p.version(work, sha)
    if not VERSION.fullmatch(number):
        raise p.Invalid("请输入三段式正式版本号")
    if tuple(map(int, number.split("."))) <= tuple(map(int, old.split("."))):
        raise p.Invalid("正式版本必须高于当前版本")
    target.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as td:
        repo = Path(td) / "release"
        branch = p.git(work, "symbolic-ref", "--short", "HEAD")
        p.git(td, "clone", "--quiet", "--no-tags", "--single-branch", "--branch", branch,
              work.as_uri(), str(repo))
        if p.head(repo, "HEAD") != sha:
            raise p.Invalid("候选提交已变化")
        file = repo / p.PLIST
        content = file.read_text()
        for key, val in (("CFBundleShortVersionString", number), ("CFBundleVersion", str(int(build)+1))):
            content, n = re.subn(r"(<key>"+key+r"</key>\s*<string>)[^<]+", r"\g<1>"+val, content)
            if n != 1:
                raise p.Invalid("不认识当前版本配置")
        file.write_text(content)
        p.git(repo, "add", p.PLIST)
        p.commit(repo, "Release Nexus "+number)
        repo.rename(target)
    return p.head(target, "HEAD")


def push(repo, sha, base, number, candidate, url):
    if p.head(repo, "HEAD") != sha or p.head(repo, "HEAD^") != candidate:
        raise p.Invalid("发布提交与验收版本不一致")
    p.git(repo, "merge-base", "--is-ancestor", base, candidate)
    if p.git(repo, "diff", "--name-only", candidate, sha) != p.PLIST or p.version(repo, sha)[0] != number:
        raise p.Invalid("发布提交只允许调整版本")
    tag = "refs/tags/v" + number
    main = "refs/heads/main"
    before = refs(repo, url, tag)
    if before.get(main) == sha and before.get(tag) == sha:
        return
    if before.get(main) != base or tag in before:
        raise p.Invalid("远端 main 或版本标签已变化。请核对远端，基于最新 main 重新测试和验收")
    try:
        remote(repo, "push", "--atomic", url, sha+":"+main, sha+":"+tag)
    except p.Invalid as err:
        if refs(repo, url, tag) != {main: sha, tag: sha}:
            raise p.Invalid("推送未核实，请先核对远端记录\n" + str(err)) from err
    if refs(repo, url, tag) != {main: sha, tag: sha}:
        raise p.Invalid("推送后未能核实 main 与标签，先核对远端再重试")

