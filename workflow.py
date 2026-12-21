"""Optional software-project stages. Configuration is local and pinned at intake."""
from datetime import datetime
import hashlib
from pathlib import Path
import re
import shutil
import tempfile
import uuid

import acceptance
import integration
import pipeline as p
import project_setup as setup
from project_setup import check
import release
import review_batch as batches


MAIN = "refs/heads/main"


def uses_remote(opts):
    return "github" in (opts.get("base"), opts.get("delivery"))


def enabled(opts):
    return any(opts.get(key) for key in ("test","package","tag","related","joint")) or uses_remote(opts)


def destination(b, j):
    project = b.projects[j["project"]]
    check(b.linked and j["kind"] == "dev" and project.get("rootId") and j.get("destination")
          and project.get("github")==j["destination"], "请先在本机核对原项目的 GitHub 连接")
    root = setup.bound_folder(project)
    repo = setup.github_name(j["destination"])
    check(setup.origin(root) == repo and (root/".git").exists()
          and Path(p.git(root,"rev-parse","--show-toplevel")).resolve()==root, "项目 origin 已变化")
    urls = release.remote(root,"remote","get-url","--push","--all","origin").splitlines()
    check(len(urls)==1 and setup.github_name(urls[0])==repo and
          urls[0].startswith(("https://github.com/", "git@github.com:", "ssh://git@github.com/")),
          "远端推送地址与项目不一致")
    return urls[0]


def refs(root, url, stop=None):
    lines = release.remote(root,"ls-remote","--refs",url,MAIN,"refs/tags/v*",stop=stop)
    return {name:sha for sha,name in (line.split() for line in lines.splitlines())}


def baseline(b, j, stop):
    root = setup.bound_folder(b.projects[j["project"]])
    mode = j["workflow"]["base"]
    if mode != "github":
        return p.head(root, MAIN if mode=="main" else "HEAD")
    url = destination(b,j)
    sha = refs(root,url,stop).get(MAIN)
    check(sha and re.fullmatch("[a-f0-9]{40}",sha), "未找到 GitHub main。空仓库请从本地 main 开始")
    release.remote(root,"fetch","--no-tags","--no-recurse-submodules","--no-write-fetch-head",url,sha,stop=stop)
    return p.head(root,sha)


def version(root, remote=None):
    tags = p.git(root,"tag","--list","v*").splitlines()
    tags.extend(k.removeprefix("refs/tags/") for k in remote or {} if k.startswith("refs/tags/v"))
    numbers = [t[1:] for t in tags if release.VERSION.fullmatch(t[1:])]
    latest = max(numbers,default="0.0.0",key=lambda s:tuple(map(int,s.split("."))))
    number = release.next_version(latest)
    check(number,"版本超出自动递增范围，请核对现有标签")
    return number


def eligible(b,j):
    return bool(j["kind"]=="dev" and j.get("workflow",{}).get("joint") and not j.get("batch")
                and j["state"] in ("review","verify") and j.get("sha") and j.get("base")
                and not j.get("dependsOn") and not j.get("stopRequested") and not j.get("accepted")
                and j["id"] not in b.running and j["id"] not in b.purging
                and not any(x.get("dependsOn")==j["id"] and x["state"] not in ("done","cancelled","archived")
                            for x in b.jobs.values()))


def compatible(a,b):
    return all(a.get(k)==b.get(k) for k in ("kind","project","base","workflow","destination"))


def join(b,j,data):
    pins = data.get("members")
    check(isinstance(pins,list) and 2<=len(pins)<=len(b.jobs),"请选择同一项目的独立需求")
    rows = []
    for pin in pins:
        check(isinstance(pin,dict) and isinstance(pin.get("id"),str),"成员编号无效")
        item = b.jobs.get(pin["id"])
        check(item and eligible(b,item) and item["state"]=="review" and compatible(j,item)
              and item["rev"]==pin.get("rev"),"仅可联合同一项目、基线、配置的待验收需求")
        rows.append(item)
    check(rows[0] is j and len(set(x["id"] for x in rows))==len(rows),"请重新核对联合验收需求")
    batches.start(b,rows,manual=True)


def gathering(b,j):
    return (j["state"]=="verify" and not j.get("separateReview") and eligible(b,j)
            and any(x["state"]=="coding" and compatible(j,x) and not x.get("dependsOn") for x in b.jobs.values())
            and 0 <= (datetime.now().astimezone()-datetime.fromisoformat(j["updated"]).astimezone()).total_seconds() < 20)


def schedule(b):
    groups = []
    for j in b.jobs.values():
        if j["kind"]!="dev" or j["id"] in b.running or j["id"] in b.purging:
            continue
        if j.get("dependsOn") and not b.dependency(j):
            if j["state"]=="packready":
                migrate(b,j)
            elif j["state"]=="inbox" and not j.get("base"):
                b.update(j,"inbox","前置已交付，从最新 main 开始",dependsOn="")
        if j["state"]=="verify" and not j.get("separateReview") and eligible(b,j):
            group = next((rows for rows in groups if compatible(j,rows[0])),None)
            if group is None:
                groups.append([j])
            else:
                group.append(j)
    for rows in groups:
        if len(rows)>1:
            batches.start(b,rows)


def migrate(b,j,operation=None,redo=False,*,target="",approved=False):
    check(not j.get("batch") and j.get("workflow",{}).get("base") in ("main","github"),
          "请先拆分并选择 main 基线")
    carry = None
    if j.get("sha") and not redo:
        carry = dict(base=j["base"],sha=j["sha"],work=str(b.work(j)))
    if carry and j["state"]!="error":
        source(b,j)
    b.update(j,"inbox","保留旧副本，基于最新 main "+("迁移并复测" if carry else "重新开发"),
             operation=operation,origin="local" if operation else "auto",generation=j["generation"]+1,
             carry=carry,base="",sha="",branch="",dependsOn="",dependencyBase="",plannedDependent=False,
             autoTarget=target,carryApproval=j["sha"] if approved else "",approval="",localTicket="",
             conflicts=[],needsRecheck=True,mergeTested="",
             question="",installedPath="",separateReview=True,**batches.cleared())


def plan(b,j,stop):
    work = b.work(j)
    parent = b.dependency(j)
    if parent:
        check(compatible_policy(parent,j) and not parent.get("batch"),"前置需求配置已变化")
        if not parent.get("sha") or parent["state"] not in integration.CANDIDATE:
            b.update(j,"inbox","等待前置提交")
            return
    base = j["base"] or (parent["sha"] if parent else baseline(b,j,stop))
    source = b.work(parent) if parent else setup.bound_folder(b.projects[j["project"]])
    branch = "codex/"+j["id"].lower()
    p.snapshot(source, work, base, branch, stop)
    b.update(j,"planning","已准备独立分支 · "+base[:8],base=base,branch=branch,
             dependencyBase=base if parent else "",dependsOn=parent["id"] if parent else "")
    if j.get("carry"):
        old = j["carry"]
        if old["base"]!=base:
            import merge_queue as lane
            local = lane.platform(b,j)
            conflicts, applied = integration.transplant(work,base,old,stop,local,platform=local)
            if local and conflicts and applied:
                b.update(j,"ready","已准备三方合并，交原执行 AI 处理冲突 · "+"、".join(conflicts),
                         conflicts=conflicts,carryApproval="",needsRecheck=True)
                return True
            check(applied and not conflicts,"迁移冲突，已保留原副本。请核对或从 main 重做 · "+"、".join(conflicts))
            sha,files,stat = p.record_changes(work,base,base,j["id"]+" "+j["title"],generic=True)
        else:
            # A recheck on the same main must preserve the exact candidate.
            p.git(work,"fetch","--no-tags","--no-write-fetch-head",old["work"],old["sha"])
            p.git(work,"merge","--ff-only",old["sha"])
            sha, files, stat = old["sha"],j["files"],j["stat"]
        import merge_queue as lane
        carry_ok = (lane.platform(b,j) and not acceptance.runtime_kind(j)
                    and j.get("carryApproval")==old["sha"] and not j.get("stopRequested")
                    and not j["workflow"].get("tag") and lane.patch_matches(work,base,sha,old))
        b.update(j,"verify","已迁移，等待核对新版本",sha=sha,files=files,stat=stat,carry=None,
                 carryApproval=sha if carry_ok else "",needsRecheck=not carry_ok)
        return True
    if j.get("plannedDependent"):
        b.update(j,"ready","已准备关联需求基线",plannedDependent=False)
        return True
    return False


def compatible_policy(a,b):
    return all(a.get(k)==b.get(k) for k in ("kind","project","workflow","destination"))


def after_plan(b,j,plan):
    with b.lock:
        parent, paths = integration.predecessor({**j,**plan},b.jobs)
        if not parent or j.get("dependsOn") or j.get("sha") or p.git(b.work(j),"status","--porcelain"):
            return False
        b.update(j,"inbox","关联 "+parent+" · "+"、".join(paths),dependsOn=parent,plannedDependent=True,
                 generation=j["generation"]+1,base="",branch="",**plan)
        return True


def source(b,j):
    work = b.build_work(j)
    if j.get("batch"):
        batches.verify(b,j)
    check(j["sha"] and p.head(work,"HEAD")==j["sha"] and not p.git(work,"status","--porcelain")
          and work.resolve()==work.absolute(),"验收提交或目录已变化，请重新核对")
    p.git(work,"merge-base","--is-ancestor",j["base"],j["sha"])
    return work


def fingerprint(path):
    check(path.exists() and not path.is_symlink() and path.resolve()==path.absolute(),
          "指定产物不存在或路径包含链接")
    digest = hashlib.sha256()
    files = 0
    for item in ([path] if path.is_file() else sorted(path.rglob("*"))):
        check(not item.is_symlink() and (item.is_file() or item.is_dir()),"产物中存在链接或特殊文件")
        if item.is_file():
            check(item.stat().st_nlink==1 and not item.stat().st_mode & 0o6000,"产物含硬链接或特殊权限")
            files += 1
            digest.update(str((str(item.relative_to(path)), item.stat().st_mode,p.digest(item))).encode())
    check(files,"打包产物为空")
    return digest.hexdigest()


def build(b,j,step,stop):
    opts = j["workflow"]
    work = source(b,j)
    with tempfile.TemporaryDirectory(dir=work.parent) as tmp:
        root = Path(tmp)
        p.export_tree(work,root,j["sha"])
        output = root/opts["artifact"] if step=="package" and opts.get("artifact") else None
        if output:
            check(not output.exists(),"指定的产物路径已存在于源码中，请改用独立的构建输出")
        args = setup.command(opts[step])
        if "/" in args[0]:
            args[0] = str(root/args[0])
        else:
            args[0] = shutil.which(args[0],path=p.PATH)
            check(args[0],"找不到构建工具，请检查本机安装和命令名称")
        p.sandbox(root,args,stop=stop,timeout=1200,isolated=True)
        if not output:
            return {}
        checksum = fingerprint(output)
        folder = work.parent/"artifacts"/uuid.uuid4().hex
        folder.mkdir(parents=True)
        output.rename(folder/output.name)
        return dict(artifact=str(folder/output.name),checksum=checksum)


def product(b,j,installed=False):
    path = Path(j.get("installedPath" if installed else "artifact") or "")
    root = install_root(b,j) if installed else b.build_work(j).parent/"artifacts"
    check(path.is_relative_to(root) and path.name==Path(j["workflow"]["artifact"]).name
          and fingerprint(path)==j.get("checksum"),"验收产物有变化，请重新打包")
    return path


def install_root(b,j):
    home = Path.home()/"Applications"/"DevOps" if b.linked else b.home/"demo-install"
    return home/j["project"]


def install(b,j,stop):
    src = product(b,j)
    root = install_root(b,j)
    check(root.resolve()==root.absolute() and re.fullmatch("[a-f0-9]{32}",j["project"]),"项目安装位置异常")
    root.mkdir(parents=True,exist_ok=True)
    # Each accepted candidate keeps its own location. Do not overwrite an installed application.
    dest = root/(j["id"]+"-"+j["sha"][:12]+"-"+uuid.uuid4().hex[:8])
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        path = Path(tmp)/src.name
        (shutil.copytree if src.is_dir() else shutil.copy2)(src,path)
        check(fingerprint(path)==j["checksum"],"安装副本校验失败")
        b.protect_commit(j)
        Path(tmp).rename(dest)
    return str(dest/src.name)


def review(b,j,stop):
    opts = j["workflow"]
    source(b,j)
    root = setup.bound_folder(b.projects[j["project"]])
    remote = refs(root,destination(b,j),stop) if opts["delivery"]=="github" else {}
    number = version(root,remote) if opts.get("tag") else ""
    import merge_queue as lane
    if lane.platform(b,j):
        lane.regression(b.build_work(j), j["sha"], stop)
        with b.lock:
            if j.get("carryApproval")==j["sha"] and not j.get("stopRequested"):
                b.update(j,"release","原补丁未变且复测通过，返回本地合并队列",
                         mergeTested=j["sha"],localTicket=j["sha"],accepted=j["sha"],
                         approval=confirmation(j),carryApproval="",error="")
                return
    b.update(j,"review","已完成所选步骤，等待本机验收"+(" · v"+number if number else ""),
             number=number,error="",accepted="")


def run(b,j,stage,stop):
    opts = j["workflow"]
    if stage=="releasing":
        publish(b,j,stop)
        return
    if stage=="testing":
        if j.get("batch") and not j["sha"]:
            batches.prepare(b,j,stop)
        source(b,j)
        if opts.get("test"):
            build(b,j,"test",stop)
        b.update(j,stage,"自动测试命令通过" if opts.get("test") else "已核对需求提交",
                 passed=int(bool(opts.get("test"))),testedSHA=j["sha"],artifact="",checksum="",installedPath="")
        if j.get("dependsOn") or opts.get("package"):
            b.update(j,"packready","等待前置需求合入 main" if j.get("dependsOn") else "等待自动打包")
            return
    elif stage=="packaging":
        check(j["testedSHA"]==j["sha"] and not j.get("dependsOn"),"提交需要重新核对")
        fields = build(b,j,"package",stop)
        b.update(j,"staged" if opts["install"] else stage,"打包完成",**fields)
        if opts["install"]:
            return
    elif stage=="installing":
        check(j["testedSHA"]==j["sha"] and opts.get("install"),"请先重新打包")
        b.update(j,stage,"已安装到本项目独立目录",installedPath=install(b,j,stop))
    else:
        raise p.Invalid("不支持此项目环节")
    review(b,j,stop)


def confirmation(j):
    opts = j["workflow"]
    tokens = [opts["delivery"],j["sha"]]
    if opts["delivery"]=="github":
        tokens.append(j["destination"])
    if opts.get("tag"):
        tokens.append("v"+j["number"])
    if j.get("batch"):
        tokens.append("、".join(j["batch"]["ids"]))
    return " ".join(tokens)


def evidence(b,j):
    check(not j.get("dependsOn") and j.get("testedSHA")==j["sha"] and j["sha"],"提交与验收记录不一致，请重新验证")
    if j["workflow"].get("artifact"):
        product(b,j)
    if j["workflow"].get("install"):
        product(b,j,True)
    return source(b,j)


def write_tag(root,number,sha):
    ref = "refs/tags/v"+number
    existing = p.git(root,"rev-parse","--verify","-q",ref,ok_codes=(0,1))
    check(not existing or existing==sha,"版本标签已被占用，请重新核对")
    if not existing:
        p.git(root,"update-ref",ref,sha,"0"*40)


def accept(b,j,data):
    opts = j["workflow"]
    check(data.get("confirm")==confirmation(j),"验收提交、仓库、版本或成员已变化，请重新核对")
    work = evidence(b,j)
    project = b.projects[j["project"]]
    root = setup.bound_folder(project)
    if opts["delivery"]=="github":
        destination(b,j)
        import merge_queue as lane
        b.update(j,"release","已确认验收和推送目标，等待发布复核",operation="accept",origin="local",
                 accepted=j["sha"],approval=confirmation(j),error="",mergeOrder=lane.next_order(b))
        return
    if opts.get("tag"):
        check(version(root)==j["number"],"版本已更新，请重新验证")
    message = setup.deliver(project,work,j,opts["delivery"]+" "+j["sha"])
    if opts.get("tag"):
        write_tag(root,j["number"],j["sha"])
        message += " · v"+j["number"]
    b.update(j,"done",message,operation="accept",origin="local",accepted=j["sha"],deliveryResult=message)


def publish(b,j,stop):
    opts = j["workflow"]
    check(b.linked and opts["delivery"]=="github" and j.get("accepted")==j["sha"]
          and j.get("approval")==confirmation(j),"需要本机对该提交和目标仓库的推送确认")
    project = b.projects[j["project"]]
    root = setup.bound_folder(project)
    work = evidence(b,j)
    url = destination(b,j)
    if opts.get("test"):
        build(b,j,"test",stop)
    sha, base = j["sha"], j["base"]
    tag = "refs/tags/v"+j["number"] if opts["tag"] else ""
    def received(values):
        return values.get(MAIN)==sha and (not tag or values.get(tag)==sha)
    before = refs(root,url,stop)
    check(received(before) or (before.get(MAIN)==base or (opts["base"]=="main" and MAIN not in before)),
          "GitHub main 已变化，未覆盖。请核对后更新基线并重新验收")
    if tag and not received(before):
        check(tag not in before and version(root,before)==j["number"],"标签已变化，请重新验证")
    evidence(b,j)
    check(destination(b,j)==url,"项目远端已变化")
    b.protect_commit(j)
    if opts["base"]=="main":
        local = dict(j,workflow=dict(opts,delivery="main"))
        setup.deliver(project,work,local,"main "+sha)
    else:
        p.git(root,"fetch","--no-tags","--no-write-fetch-head","--no-recurse-submodules",str(work),sha)
    if not received(before):
        targets = [sha+":"+MAIN] + ([sha+":"+tag] if tag else [])
        try:
            release.remote(root,"push","--atomic","--no-follow-tags",url,*targets)
        except p.Invalid:
            if not received(refs(root,url)):
                raise
    check(received(refs(root,url)),"尚未核实远端提交和标签，请核对后重试")
    if tag:
        write_tag(root,j["number"],sha)
    message = "已核实 "+j["destination"]+" 的 GitHub main · "+sha[:8]+(" · v"+j["number"] if tag else "")
    b.update(j,"done",message,deliveryResult=message,approval="",error="")
