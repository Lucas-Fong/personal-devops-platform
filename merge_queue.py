"""Local main delivery and shared queue ordering. Never authorizes a remote push."""
import os
from pathlib import Path
import shutil
import tempfile
import time

import pipeline as p
import project_setup as setup
import workflow
import review_batch as batches


def platform(b, j):
    opts = j.get("workflow", {})
    project = b.projects.get(j.get("project"), {})
    return (j.get("kind") == "dev" and opts.get("base") == opts.get("delivery") == "main"
            and project.get("repo") == str(b.platform_root) and bool(project.get("rootId")))


def next_order(b):
    return max(time.time_ns() // 1000, 1 + max((x.get("mergeOrder", 0) for x in b.jobs.values()), default=0))


def positions(b):
    line = [x for x in b.jobs.values() if x["state"] in ("release","releasing")
            and batches.leader(x) == x["id"]]
    line.sort(key=lambda x: (x["state"] != "releasing", x.get("mergeOrder",0), x["id"]))
    return {item["id"]: i for i,item in enumerate(line,1)}


def inspect(root):
    branch = p.git(root,"symbolic-ref","-q","--short","HEAD",ok_codes=(0,1))
    if branch != "main":
        return "", "当前检出的是 " + (branch or "分离提交") + "，请先核对并切回 main"
    sha = p.head(root)
    changes = p.git(root,"-c","core.quotePath=false","status","--porcelain","--untracked-files=normal").splitlines()
    if changes:
        return sha, f"本地 main 有 {len(changes)} 项未提交。请先保存改动，工作台不会覆盖文件。涉及 " + "、".join(x.strip()[:100] for x in changes[:4])
    return sha, ""


def preview(root, work, current, base, sha):
    # All transient objects belong to a throwaway directory, including conflict blobs.
    with tempfile.TemporaryDirectory() as td:
        objects = [p.git(repo,"rev-parse","--path-format=absolute","--git-path","objects")
                   for repo in (root, work)]
        out = p.git(root,"merge-tree","--write-tree","--no-messages","--name-only","-z",
                    "--merge-base="+base,current,sha,timeout=20,ok_codes=(0,1),
                    env=dict(p.ENV,GIT_OBJECT_DIRECTORY=td,
                             GIT_ALTERNATE_OBJECT_DIRECTORIES=os.pathsep.join(objects)))
        return out.rstrip("\0").split("\0")[1:]


def nexus_preview(b):
    """Nexus uses the synchronized mirror, never the user's unrelated local checkout."""
    with b.lock:
        jobs = [dict(j) for j in b.jobs.values() if j["kind"]=="nexus"
                and j["state"] in ("review","accepted") and not j.get("batch") and not j.get("dependsOn")
                and j["id"] not in b.running and j.get("sha") and j.get("base")
                and b.main not in (j["base"],j.get("releaseSHA"))]
        head,source=b.main,b.source
        if not jobs or not b.sync_remote or not b.synced or not head or b.warning or b.problem:
            return {}
    checks={}
    for j in jobs:
        key=j["id"]
        prior=b.main_checks.get(key,{})
        if prior.get("head")==head and prior.get("sha")==j["sha"]:
            checks[key]=prior
            continue
        try:
            files=preview(source,b.work(j),head,j["base"],j["sha"])
        except (OSError,p.Invalid):
            continue
        checks[key]=dict(head=head,sha=j["sha"],stale=True,files=files,problem="")
    return checks


def scan(b):
    """Run Git outside the scheduler lock. Publish only still-current observations."""
    remote_checks = nexus_preview(b)
    with b.lock:
        candidates = [dict(j) for j in b.jobs.values() if platform(b,j)
                      and j["state"] in ("review","inbox","release") and not j.get("stopRequested")
                      and not j.get("batch") and not j.get("dependsOn") and j["id"] not in b.running]
        if not candidates:
            b.main_checks = remote_checks
            return
        project = b.projects[candidates[0]["project"]]
    try:
        root = setup.bound_folder(project)
        head, issue = inspect(root)
    except (OSError,p.Invalid) as exc:
        root, head, issue = None, "", p.clean(str(exc))[:220]
    results = {}
    for j in candidates:
        key = j["id"]
        stale = bool(head and j.get("sha") and head not in (j["base"],j["sha"]))
        conflicts, problem = [], issue
        if stale and not issue and j["state"]=="review":
            prior = b.main_checks.get(key, {})
            try:
                if prior.get("head")==head and prior.get("sha")==j["sha"] and not prior.get("problem"):
                    conflicts = prior["files"]
                else:
                    conflicts = preview(root,b.work(j),head,j["base"],j["sha"])
            except (OSError,p.Invalid) as exc:
                problem = "无法预检合并 · " + p.clean(str(exc))[:180]
        results[key] = dict(head=head,sha=j.get("sha"),stale=stale,files=conflicts,problem=problem)
    with b.lock:
        b.main_checks = remote_checks
        for old in candidates:
            key = old["id"]
            j = b.jobs.get(key)
            if not j or j["rev"] != old["rev"] or key in b.running or not platform(b,j):
                continue
            observation = results[key]
            b.main_checks[key] = observation
            # Do not move cards already awaiting review at upgrade, or disturb an open draft.
            if (j["state"]=="review" and j.get("autoIntegrate") and observation["stale"]
                    and not observation["problem"] and not j.get("error") and not b.cfg["pause"]
                    and key not in b.purging and key not in b.chat_sync and not j.get("carry")
                    and not j.get("accepted") and j.get("autoTarget") != head):
                try:
                    workflow.migrate(b,j,target=head)
                except (OSError,p.Invalid) as exc:
                    b.update(j,"review","自动更新已暂停，原副本保留",error=p.clean(str(exc))[:220])


def blocked(b,j):
    return (j["state"] in ("inbox","release") and platform(b,j)
            and b.main_checks.get(j["id"],{}).get("problem"))


def enqueue(b,j,data):
    setup.check(j.get("sha") and data.get("confirm")==workflow.confirmation(j),
                "验收提交、版本或成员已变化，请重新核对")
    setup.check(not j.get("dependsOn"),"请先等待前置需求合并")
    if workflow.enabled(j["workflow"]):
        workflow.evidence(b,j)
    else:
        workflow.source(b,j)
    setup.bound_folder(b.projects[j["project"]])
    b.update(j,"release","已验收，排队复测并合并本地 main",origin="local",operation="accept",
             mergeOrder=next_order(b), accepted=j["sha"],approval=workflow.confirmation(j),
             localTicket=j["sha"],error="",carryApproval="",needsRecheck=False)


def regression(work, sha, stop):
    # No code from the candidate runs in the server or in a writable checkout.
    with tempfile.TemporaryDirectory(prefix="devops-verify-") as tmp:
        root=Path(tmp).resolve()
        p.export_tree(work,root,sha)
        node=shutil.which("node",path=p.PATH)
        python=shutil.which("python3",path=p.PATH)
        scripts=[str(path.relative_to(root)) for path in sorted((root/"tests").glob("test_*.js"))]
        setup.check(node and python and scripts, "缺少工作台回归环境或前端测试")
        # On macOS the /usr/bin/git shim attempts to write an xcrun cache outside the sandbox.
        script = """import sys, unittest, pathlib, compileall
sys.path.insert(0,'tests')
import pipeline
git='/Library/Developer/CommandLineTools/usr/bin/git'
if pathlib.Path(git).is_file(): pipeline.GIT[0]=git
if not compileall.compile_dir('.',quiet=2): sys.exit(1)
names=['test_integration','test_projects','test_merge_queue']
if pathlib.Path('acceptance.py').is_file() or pathlib.Path('tests/test_acceptance.py').is_file():
    names.append('test_acceptance')
suite=unittest.defaultTestLoader.loadTestsFromNames(names)
sys.exit(not unittest.TextTestRunner().run(suite).wasSuccessful())
"""
        p.sandbox(root,[python,"-c",script],isolated=True,timeout=360,stop=stop)
    with tempfile.TemporaryDirectory(prefix="devops-js-") as tmp:
        root=Path(tmp).resolve()
        p.export_tree(work,root,sha)
        p.sandbox(root,[node,"--test",*scripts],isolated=True,timeout=180,stop=stop)


def patch_matches(work,base,sha,old):
    # Compare complete paths, both object IDs and modes, never a capped textual diff.
    def delta(repo,a,b):
        with tempfile.TemporaryFile() as output:
            p.git(repo,"diff","--raw","--no-abbrev","--no-ext-diff","--no-textconv",
                  "--no-renames","-z",a,b,"--",dest=output)
            output.seek(0)
            return output.read(2_000_000)
    after=delta(work,base,sha)
    return bool(after) and len(after)<2_000_000 and after==delta(Path(old["work"]),old["base"],old["sha"])


def defer_if_changed(b,j,root):
    current,problem=inspect(root)
    if problem:
        with b.lock:
            b.main_checks[j["id"]]=dict(problem=problem)
            b.update(j,"release","验收已记录，等待本地 main 恢复 · "+problem)
        return True
    if current not in (j["base"],j["sha"]):
        setup.check(not j.get("batch"),"联合候选的基线已更新，请拆分后复测")
        b.protect_commit(j)
        workflow.migrate(b,j,target=current,approved=True)
        return True
    return False


def publish(b,j,stop):
    setup.check(platform(b,j) and j.get("localTicket")==j.get("accepted")==j["sha"] and j["sha"]
                and j.get("approval")==workflow.confirmation(j), "缺少当前本地提交的验收记录")
    project=b.projects[j["project"]]
    root=setup.bound_folder(project)
    work=workflow.evidence(b,j) if workflow.enabled(j["workflow"]) else workflow.source(b,j)
    if defer_if_changed(b,j,root):
        return
    if j.get("mergeTested")!=j["sha"]:
        regression(work,j["sha"],stop)
    opts=j["workflow"]
    if opts.get("test") and j.get("mergeTested")!=j["sha"]:
        workflow.build(b,j,"test",stop)
    if opts.get("tag"):
        setup.check(workflow.version(root)==j["number"],"本地版本已更新，请复测")
    workflow.source(b,j)
    if defer_if_changed(b,j,root):
        return
    b.protect_commit(j)
    setup.deliver(project,work,j,"main "+j["sha"])
    if opts.get("tag"):
        workflow.write_tag(root,j["number"],j["sha"])
    message="复测通过，已合并本地 main · "+j["sha"][:8]+"，未推送"
    b.update(j,"done",message,deliveryResult=message,deliveredSHA=j["sha"],approval="",localTicket="",error="")
