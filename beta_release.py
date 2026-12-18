"""Explicit project-level beta distribution. No queue acceptance or main writes."""
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import uuid

import beta_dmg as dmg
import pipeline as p
import release

SOURCE = "Lucas-Fong/Nexus"
PROJECT = "Lucas-Fong/Nexus-Beta"
# The public tag must only ever point to the independent README-only root.
PUBLIC_ROOT = "be6fd899f00dc61954b1f14eea015197f5bc28b5"
BRANCH = "release/beta"
HEAD = "refs/heads/" + BRANCH
MAIN = "refs/heads/main"
TAGS = "refs/tags/"
TAG = re.compile(r"v(\d+\.\d+\.\d+)-beta\.([1-9]\d{0,17})")


def check(value, message):
    if not value:
        raise p.Invalid(message)


def github(root, *args):
    return p.run(["gh", *args], root, timeout=600, env=dict(p.ENV, GH_HOST="github.com",
                 GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", NO_COLOR="1"))


def api(root, endpoint, *args):
    return json.loads(github(root, "api", "repos/" + PROJECT + "/" + endpoint, *args))


def destinations(root):
    for repo, number, visibility in ((SOURCE, 1485305654, "private"), (PROJECT, 1502152251, "public")):
        data = json.loads(github(root, "api", "repos/" + repo))
        check((data["id"], data["full_name"], data["visibility"]) == (number, repo, visibility)
              and data["permissions"]["push"] and not data["archived"], "请核对源码库和下载库的身份、可见性与写权限")
    return {ref["ref"]:ref["object"]["sha"] for ref in api(root, "git/matching-refs/tags/v")}


def public_feed(tree):
    # Only transform the disposable beta build. A changed upstream contract needs review.
    checker = tree / "Sources/NotchUsageCore/NexusUpdateChecker.swift"
    check(checker.is_file() and not checker.is_symlink() and checker.resolve().is_relative_to(tree.resolve()),
          "找不到内测更新代码")
    text = checker.read_text()
    for prefix, suffix in (("https://github.com/", '"'), ("repos/", '/"')):
        before, after = prefix + SOURCE + suffix, prefix + PROJECT + suffix
        check(text.count(before) + text.count(after) == 1, "内测更新地址的实现已变化，请先核对")
        text = text.replace(before, after)
    checker.write_text(text)


def catalog(root):
    # Includes drafts, unlike looking up a published release by tag.
    found = {}
    for page in range(1, 51):
        batch = api(root, f"releases?per_page=20&page={page}")
        check(isinstance(batch, list), "读取 GitHub 预发布列表失败")
        for row in batch:
            name = row["tag_name"]
            if TAG.fullmatch(name):
                check(name not in found, "存在重名的 GitHub 预发布，已停止")
                found[name] = row
        if len(batch) < 20:
            return found
    raise p.Invalid("内测更新检查范围已满，请先整理历史发布")


def refs(repo, url):
    lines = release.remote(repo, "ls-remote", "--refs", url, MAIN, HEAD, "refs/tags/v*-beta.*")
    return {ref: sha for sha, ref in (line.split() for line in lines.splitlines())}


def checked_asset(row, item):
    check(row["tag_name"] == item["tag"] and row["prerelease"] is True,
          "GitHub 预发布的版本或渠道不符")
    assets = row["assets"]
    check(len(assets) == 1 and assets[0]["name"] == item["name"], "预发布必须只包含本次内测 DMG")
    asset = assets[0]
    check(asset["state"] == "uploaded" and asset["id"] > 0 and asset["size"] == item["size"]
          and asset.get("digest") == "sha256:" + item["sha256"], "GitHub 附件的状态、大小或 SHA-256 校验失败")


def anonymous(root, tag):
    # Match an unauthenticated client. Do not read a local curl config or send CLI credentials.
    check(TAG.fullmatch(tag), "内测标签无效")
    url = "https://api.github.com/repos/" + PROJECT + "/releases/tags/" + tag
    return json.loads(p.run(["/usr/bin/curl", "-q", "-fsS", "--max-time", "20", url], root, timeout=25))


def upload(repo, path, item, report, verify_refs):
    tag = item["tag"]
    row = catalog(repo).get(tag)
    if not row:
        github(repo, "release", "create", tag, "--repo", PROJECT, "--verify-tag", "--target", PUBLIC_ROOT,
               "--draft", "--prerelease", "--latest=false", "--title", "Nexus " + tag[1:],
               "--notes", "下载 DMG，拖入「应用程序」。已安装内测版可使用「更新」。\n\nSHA-256  " + item["sha256"])
        row = catalog(repo).get(tag)
    check(row and row["prerelease"] is True and row["id"] > 0, "未找到对应的内测预发布")
    endpoint = "releases/" + str(row["id"])
    if row["draft"]:
        if not row["assets"]:
            github(repo, "release", "upload", tag, str(path), "--repo", PROJECT)
        row = api(repo, endpoint)
        checked_asset(row, item)
        check(row["draft"] is True, "草稿状态发生变化，请核对 GitHub")
        verify_refs()
        report("正在发布已核对的 GitHub 预发布")
        api(repo, endpoint, "-X", "PATCH", "-F", "draft=false", "-F", "prerelease=true", "-f", "make_latest=false")
    report("正在核验未登录用户的下载入口")
    visible = anonymous(repo, tag)
    check(visible and visible["id"] == row["id"] and visible["draft"] is False, "未能核实 GitHub 已发布记录")
    checked_asset(visible, item)
    verify_refs()
    return "https://github.com/" + PROJECT + "/releases/tag/" + tag


def build(home, repo, item, known, stop, report):
    version = p.version(repo, item["sha"])
    check(version[0] == item["version"] and release.VERSION.fullmatch(version[0]), "所选版本与 main 不一致")
    check(shutil.disk_usage(home).free >= 2 * 2**30, "内测打包需要至少 2 GB 可用空间")
    reservation, revision = dmg.reserve(home, repo, version[0], known)
    name = reservation.name + ".dmg"
    tag = "v" + version[0] + "-beta." + revision
    report("正在运行全量测试", tag=tag)
    with tempfile.TemporaryDirectory(prefix="beta-test-", dir="/private/tmp") as tmp:
        p.export_tree(repo, Path(tmp), item["sha"])
        passed = p.test_build(Path(tmp), stop=stop)
    report(f"{passed} 项测试通过，正在打包并核验内测版签名和镜像")
    with tempfile.TemporaryDirectory(prefix="beta-image-", dir="/private/tmp") as tmp:
        stage = Path(tmp)
        p.export_tree(repo, stage, item["sha"])
        public_feed(stage)
        info = dmg.prepare(stage, version, revision)
        app = p.package(stage, beta=True, stop=stop)
        image = dmg.image(stage, app, name, info, stop)
        check(0 < image.stat().st_size <= 2**31, "内测包大小超出应用更新支持范围")
        result = dict(sha=item["sha"], version=version[0], build=version[1], revision=revision,
                      tag=tag, name=name, passed=passed, size=image.stat().st_size, sha256=p.digest(image))
        os.link(image, reservation / name)
        (reservation / "manifest.json").write_text(json.dumps(result, indent=2))
        return result


def publish(home, request, stop, report, protect):
    url = release.destination()
    sha = request["sha"]
    with tempfile.TemporaryDirectory(prefix="nexus-distribution-", dir="/private/tmp") as tmp:
        repo = Path(tmp) / "source"
        release.remote(Path(tmp), "clone", "--quiet", "--single-branch", "--branch", "main",
                       "--no-tags", "--", url, str(repo), timeout=300, stop=stop)
        check(p.head(repo) == sha, "GitHub main 已变化，请同步并重新确认要发布的版本")
        public = Path(tmp)
        public_tags = destinations(public)
        start = refs(repo, url)
        known = set(catalog(public)) | {ref[len(TAGS):] for ref in (*start, *public_tags) if ref.startswith(TAGS)}
        if request.get("artifact"):
            item = request["artifact"]
        else:
            item = build(home, repo, request, known, stop, report)
            report("已核验内测 DMG，准备推送", tag=item["tag"], artifact=item)
        tag = item["tag"]
        check(TAG.fullmatch(tag) and tag == f'v{request["version"]}-beta.{item["revision"]}'
              and item["sha"] == sha and item["name"] == "Nexus-" + tag[1:] + ".dmg", "内测发布记录不匹配")
        path = home / "beta" / Path(item["name"]).stem / item["name"]
        check(path.resolve() == home.resolve() / path.relative_to(home) and path.is_file() and path.stat().st_size == item["size"]
              and p.digest(path) == item["sha256"], "本地内测包已变更，已停止推送")
        protect()
        tag_ref = TAGS + tag
        def verify():
            remote = refs(repo, url)
            target = api(public, "git/ref/tags/" + tag)
            check(target["object"]["sha"] == PUBLIC_ROOT and target["object"]["type"] == "commit",
                  "公开下载标签没有指向独立的说明文件提交")
            check(remote.get(HEAD) == sha and remote.get(tag_ref) == sha, "未核实内测分支及标签，请核对远端")
        current = refs(repo, url)
        check(current.get(MAIN) == sha, "打包期间 main 有更新，未发布，请重新确认")
        public_tags = destinations(public)
        if tag_ref not in current:
            check(current.get(HEAD) == start.get(HEAD) and tag not in catalog(public) and tag_ref not in public_tags,
                  "内测分支或预发布已变化，请重新核对")
            if HEAD in current:
                p.git(repo, "merge-base", "--is-ancestor", current[HEAD], sha)
            report("正在推送 release/beta 和内测标签")
            release.remote(repo, "push", "--atomic", url, sha + ":" + HEAD, sha + ":" + tag_ref)
        else:
            check(request.get("artifact"), "内测标签已被占用，未覆盖")
        # No checkout or source refs are pushed to the public repository.
        remote = refs(repo, url)
        check(remote.get(HEAD) == sha and remote.get(tag_ref) == sha, "未核实私有内测分支和标签")
        if tag_ref not in public_tags:
            api(public, "git/refs", "-X", "POST", "-f", "ref=" + tag_ref, "-f", "sha=" + PUBLIC_ROOT)
        else:
            check(request.get("artifact") and public_tags[tag_ref] == PUBLIC_ROOT, "下载库已存在同名标签")
        verify()
        report("正在上传并核对公开下载库的 GitHub 预发布附件")
        return upload(public, path, item, report, verify)


class Channel:
    """Persist progress separately from jobs. A restart never repeats a publication."""
    def __init__(self, board, state):
        self.board = board
        self.state = state
        self.stop = None
        if self.busy:
            self.report("内测发布中断，请核对 GitHub 记录", busy=False, locked=False, failed=True)

    @property
    def busy(self):
        return self.state.get("busy", False)

    def report(self, message, **changes):
        with self.board.lock:
            self.state = dict(self.state, message=message, **changes)
            self.board.save("betaRelease", self.state)

    def protect(self):
        with self.board.lock:
            if self.stop.is_set():
                raise p.Stopped()
            self.report("准备推送内测分支和标签", locked=True)

    def change(self, data, origin):
        b = self.board
        with b.lock:
            check(origin == "local" and b.linked and b.sync_remote and b.target
                  and data.get("project") == "nexus" and not data.get("id"), "仅允许从本机 Nexus 项目发布内测版")
            check(data.get("previous") == self.state.get("run", ""), "发布记录已变化，请刷新后再操作")
            if data["action"] == "stopDistribution":
                check(self.busy and not self.state.get("locked"), "已进入 GitHub 推送阶段或操作已结束")
                self.stop.set()
                self.report("正在停止内测发布")
                return {}
            check(not self.busy and not b.build_busy() and not any(
                j["state"] in ("release", "releasing") for j in b.jobs.values()), "有其他构建或发布正在进行")
            check(not b.cfg["pause"] and b.synced and not (b.syncing or b.sync_requested or b.problem or b.warning),
                  "请先恢复调度并同步 GitHub main")
            check(data.get("sha") == b.main and data.get("version") == b.revision
                  and re.fullmatch("[0-9a-f]{40}", b.main), "main 已变化，请重新核对发布内容")
            check(data.get("confirm") == PROJECT + "@" + BRANCH, "请确认推送内测分支并发布 GitHub 预发布")
            request = dict(sha=b.main, version=b.revision, run=uuid.uuid4().hex, busy=True)
            if data["action"] == "retryDistribution":
                check(self.state.get("failed") and self.state.get("artifact") and self.state["sha"] == b.main,
                      "没有可继续发布的同一份内测包")
                request.update(artifact=self.state["artifact"], tag=self.state["tag"])
            self.state = {}
            self.stop = threading.Event()
            self.report("正在核对远端 main 和内测版本", **request)
            threading.Thread(target=self.execute, args=(request,), name="nexus-beta", daemon=True).start()
            return {}

    def execute(self, request):
        try:
            link = publish(self.board.home, request, self.stop, self.report, self.protect)
        except p.Stopped:
            self.report("本次发布已停止，未推送", busy=False, locked=False)
        except Exception as exc:
            self.report("内测发布未完成", busy=False, locked=False, failed=True,
                        error=(p.clean(str(exc)) or type(exc).__name__)[:900])
        else:
            self.report("已核实 GitHub 预发布及下载附件", busy=False, locked=False, link=link)
