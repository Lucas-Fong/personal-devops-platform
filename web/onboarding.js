"use strict";

function previewChanges(before, after) {
  const notes = [];
  if (before.path!==after.path || String(before.rootId)!==String(after.rootId)) notes.push("目录已移动或替换，请核对位置");
  if (before.repo!==after.repo || before.branch!==after.branch || before.head!==after.head) notes.push("Git 仓库、分支或提交已变化");
  if (before.remote!==after.remote) notes.push("远端地址已变化，请核对 GitHub 连接");
  if (before.dirty!==after.dirty) notes.push(after.dirty?"已有未提交改动":"工作区已清理");
  const old = before.hashes || {}, current = after.hashes || {};
  for (const f of after.files) {
    if (!Object.hasOwn(old,f)) notes.push("新增　"+f);
    else if (old[f]!==current[f]) notes.push("修改　"+f);
  }
  for (const f of before.files) if (!Object.hasOwn(current,f)) notes.push("移出　"+f);
  return notes;
}

function intervalCopy(seconds = 60) {
  if (!seconds) return "仅手动同步";
  return "每 " + (seconds % 60 ? seconds + " 秒" : seconds/60 + " 分钟") + "同步一次";
}
function deliveryCopy(mode) {
  return ({
    folder:"验收后将文稿保存到项目目录下的「交付成果」。",
    manual:"验收后保留独立副本，后续手动交付。",
    branch:"验收后写入项目的本地需求分支，不推送。",
    github:"本机验收确认后推送 GitHub main。",
    main:"验收后快进合并到本地 main，不推送。"
  })[mode] || "";
}
function setupSelect(id, label, value, pairs) {
  return `<label class="stack">${label}<select name="${id}">${pairs.map(([v,l])=>
    `<option value="${esc(v)}"${String(v)===String(value)?" selected":""}>${esc(l)}</option>`).join("")}</select></label>`;
}
function preferenceText(prefs) {
  if (typeof prefs?.text==="string") return prefs.text;
  return ["audience","output","verify","limits"].map(k=>prefs?.[k]).filter(Boolean).join("\n");
}

function toggleRequest(value, sentence) {
  if (value.includes(sentence)) return value.replace(sentence,"").trimEnd();
  const text=value.trimEnd();
  return text + (text && !/[。！？.!?]$/.test(text) ? "\n" : "") + sentence;
}

function branchHelp(base) {
  if (base==="github") return "从已连接的 GitHub main 获取最新提交。不会移动本地 main，远端不可用时暂停。";
  return base==="main" ? "适合多个需求并行。每个需求都从本地 main 的最新提交建独立分支。" :
    "适合接着当前工作做。每个需求从开工时的当前提交建分支，切换分支会影响后续需求。";
}

function deliveryHelp(mode, base) {
  if (mode==="github") return base==="github" ? "本机验收确认后推送到 GitHub main，保留本地 main。" :
    "本机验收确认后先快进本地 main，再推送 GitHub main。若远端为空，会上传本地提交历史。";
  if (mode==="main") return "本地 main 须已检出、没有未提交的改动且基线未变。不自动推送 GitHub。";
  if (mode==="branch") return "把验收通过的提交写入本地需求分支，保留 main 不变。不自动推送 GitHub。";
  return "改动留在工作台副本中，后续由你决定何时合并或发布。";
}

function flowSummary(o) {
  return [o.test?"测试":"",o.package?"打包":"",o.install?"安装":""].filter(Boolean).join(" · ") || "未开启";
}
function softwareOptions(o, nexus) {
  const toggle=(k,label,on)=>`<label class="flow-check"><input type="checkbox" name="${k}" ${on?"checked":""}>${label}</label>`;
  const command=(k,label,example)=>`<label class="stack">${label}<input class="field" name="${k}" maxlength="${k==="artifact"?240:500}" placeholder="${example}" value="${esc(o[k]||"")}" autocomplete="off"></label>`;
  const merge=["main","github"].includes(o.delivery);
  const related=o.related??nexus, joint=o.joint??nexus;
  const fields=`<div class="flow-options">
    ${toggle("related","关联开发",related)}${toggle("joint","联合验收",joint)}</div>
    <p class="small">关联开发可接着前置需求的提交做，等它合入 main 后复测。联合验收可将独立需求合成一份验收版。</p>`;
  if(nexus) return `<section class="project-flow">
    <h3>分支与验收</h3><p class="small">GitHub main · 每条需求使用独立分支和工作树</p>${fields}
    <h3>构建与发布</h3><p class="small">沿用 Nexus 构建流程。自动测试，在功能验收中按需打包、签名并安装。</p>
    <p class="small">验收后自动复测并合并 GitHub main，递增版本号并创建标签。内测发布单独确认。</p></section>`;
  return `<section class="project-flow">
    ${setupSelect("base","新需求从哪里开始",o.base,
      [["main","本地 main · 独立开发"],["head","当前提交 HEAD · 接着做"],["github","GitHub main · 跟随远端"]])}
    <p class="small" data-base-help>${branchHelp(o.base)}</p>${fields}
    ${related&&!merge?'<p class="notice amber">关联开发需要在下方选择合并至本地或 GitHub main。</p>':""}
    <details class="build-options"><summary>自动构建<span class="spacer"></span><small>${flowSummary(o)}</small></summary>
      <p class="small">使用本机已安装的工具，在离线临时副本中执行。只开启需要的步骤。</p>
      ${toggle("testOn","自动测试",o.testOn??!!o.test)}
      ${(o.testOn??!!o.test)?command("test","测试命令","例如 python3 -m unittest discover -s tests"):""}
      ${toggle("packOn","自动打包",o.packOn??!!o.package)}
      ${(o.packOn??!!o.package)?command("package","打包命令","例如 python3 scripts/build.py")+
        command("artifact","产物相对路径","例如 dist/MyApp.app 或 dist")+
        toggle("install","自动安装到独立目录",o.install)+
        (o.install?'<p class="small">每版分别复制到 ~/Applications/DevOps 下的项目目录，保留旧版。演练时只写入临时目录。</p>':""):""}
    </details>
    ${setupSelect("delivery","验收与发布",o.delivery,[["manual","保留需求副本，手动发布"],
        ["branch","写入本地需求分支"],["main","快进合并到本地 main"],["github","验收后推送 GitHub main"]])}
    <p class="small" data-delivery-help>${deliveryHelp(o.delivery,o.base)}</p>
    ${merge?toggle("tag","自动递增版本号并创建标签",o.tag):""}
    ${merge&&o.tag?'<p class="small">按已有 vX.Y.Z 标签递增补丁号，首次为 v0.0.1。保留项目中的版本文件。</p>':""}
    <p class="small flow-scope">仅对新需求生效。已有任务沿用接收时的配置。</p>
  </section>`;
}

function setupAdvanced(kind, options, legacy = false, notion = {}, editing = legacy) {
  const secs = options.interval ?? 60;
  const intervals = [...new Set([30,60,300,900,1800,3600,0,secs])].map(n=>[n,intervalCopy(n)]);
  if (!legacy) intervals.push(["custom","自定义…"]);
  const syncOptions=notion.enabled===false ? "" :
    `${setupSelect("setupInterval","Notion 同步频率",secs,intervals)}
    <label hidden class="stack" id="customInterval">间隔秒数（30 至 86400）<input type="number" class="field" name="customSeconds" min="30" max="86400" value="${secs || 60}"></label>
    <p class="small">Mac 唤醒且工作台在线时同步。</p>`;
  const delivery = kind==="nexus" || (!legacy && kind==="dev") ? softwareOptions(options,kind==="nexus") :
    !legacy ? setupSelect("delivery","验收后交付",options.delivery,[["folder","保存到项目目录 / 交付成果"],["manual","仅保留工作台副本"]]) : "";
  const scheduling = `${setupSelect("setupLimit","项目并行上限",options.parallel,[1,2,3,4].map(n=>[n,n+" 个任务"]))}
    <div class="setup-notion">${notion.panel||""}${syncOptions}</div>`;
  return `<details class="setup-extra" id="advanced">
    <summary>${icon("sliders")}高级配置<span class="spacer"></span><small>${["dev","nexus"].includes(kind)?"分支 · 验收 · 构建 · 发布":"交付"} · 并行 · Notion</small></summary>
    ${editing && delivery ? `<div class="config-fields">${delivery}<div>${scheduling}</div></div>` : delivery + scheduling}
  </details>`;
}

function startProjectWizard(project, openGitHub=false) {
  const d = $("setupDialog"), editing = !!project, env = state.onboarding;
  if (!env) return toast("请刷新工作台以加载项目设置");
  const stepNames = ["基础信息","项目偏好","服务连接","确认创建"];
  const builtin = kind=>kind==="dev" ?
    "沿用项目现有规范，保护已有数据。交付时说明改了什么、测试结果和未验证的部分。" :
    "先写结论，再列依据。交付可编辑的文稿，区分事实、推断和待确认项。";
  const quickChoices=()=>form.kind==="dev" ? [
    ["验收附截图","界面变更请附实际运行截图。"],["兼容旧版","保留旧版配置和快捷键。"],["只做网页","只做网页版，不打包本地应用。"]
  ] : [
    ["一页结论","首页用一页概括关键结论。"],["注明来源","每张表都标注数据来源和日期。"],["保留原稿","保留原稿，每次交付单独存档。"]
  ];
  const opts = kind=>({interval:60, parallel:2, base:"head", delivery:kind==="work"?"folder":"manual"});
  let step = editing ? 1 : 0, busy = false, original = null, source = editing ? "已保存" : "内置模板";
  const form = {dispatchProvider:project?.dispatchProvider || "", dispatchModel:project?.dispatchModel || "",
    executePool:project?.executePool || (project?.provider ? effectivePool(project) : null),
    name:project?.name || "", kind:project?.kind || "dev", directory:project?.repo || "",
    mode:"existing", folder:"", background:project?.background || "", nonce:crypto.randomUUID(),
    brief:project ? (project.prefs ? preferenceText(project.prefs) : project.config || "") : builtin("dev"), inherit:project?.inherit !== false,
    options:project ? {...project.options} : opts("dev"), template:"", templateName:"",
    notion:"skip", page:"",parent:"", auto:false, remote:"skip", github:project?.githubPending || "",
    git:!!project?.git, retry:false, useDocs:false, confirmBase:false};
  let info = editing ? {path:project.repo, facts:project.facts, remote:project.github,repo:project.git} : null;
  let projectId = project?.id, outcomes = {}, changes = [];
  const control = (op,label,cls="",sym="") => `<button type="button" class="btn ${cls}" data-setup="${op}">${sym?icon(sym):""}${label}</button>`;
  const inputField = (key,label,placeholder="",size=120) => `<label class="stack">${label}<input class="field" name="${key}" maxlength="${size}" placeholder="${esc(placeholder)}" value="${esc(form[key])}"></label>`;
  const area = (key,label,value,rows,limit,hint="") => `<label class="stack">${label}<textarea class="field" rows="${rows}" name="${key}" maxlength="${limit}" placeholder="${esc(hint)}">${esc(value)}</textarea></label>`;
  const check = (key,label) => `<label class="check-line"><input type="checkbox" name="${key}" ${form[key]?"checked":""}>${label}</label>`;
  const title = (iconName,text) => `<h3>${icon(iconName,18)} ${text}</h3>`;
  const part = (k,v) => `<div class="setup-pair"><span>${k}</span><b>${esc(v)}</b></div>`;
  const localGit = () => form.kind==="dev" || info?.repo || form.git || form.mode==="clone" || form.remote!=="skip";
  function basics() {
    const existing = form.mode==="existing";
    const card = (k,sym,examples,description) => `<button class="kind-card" type="button" data-setup="${k}" aria-pressed="${form.kind===k}">
      <strong>${icon(sym,18)} ${kinds[k]} <i>${icon("tick",13)}</i></strong><span>${examples}</span><small>${description}</small></button>`;
    return `${inputField("name","项目名称","例如 DevOps 工作台",60)}
      <div class="choice-label">项目类型</div>
      <div class="kind-options">${card("dev","code","应用、网站、脚本、Skill","独立开发，检查代码差异")}
        ${card("work","list","月报、研究、内容运营","按期交付，保留各轮文稿")}</div>
      <div class="choice-label">本地目录</div>
      <div class="setup-modes">${[["existing","已有目录"],["new","新建目录"],["clone","从 GitHub 导入"]].map(([v,l])=>
        `<button type="button" data-setup="${v}" aria-pressed="${form.mode===v}">${l}</button>`).join("")}</div>
      ${form.mode==="clone" ? inputField("github","GitHub 仓库","owner/repository 或仓库链接",220):""}
      <div class="folder-line"><input class="field" aria-label="${existing?"本地目录":"上级目录"}" name="directory" maxlength="2048"
        placeholder="${existing?"选择项目目录或粘贴绝对路径":"选择存放项目的上级目录"}" value="${esc(form.directory)}">
        ${control("choose","选择","","folder")}</div>
      ${existing?"":inputField("folder","新文件夹名称","默认使用项目名称",180)}
      ${area("background","项目介绍 <small>选填</small>",form.background,2,6000,"用一句话描述项目要解决的问题")}`;
  }
  function preferences() {
    const saved = env.templates.filter(item=>item.kind===form.kind);
    const facts = info?.facts?.join(" · ");
    const docs = (info?.facts || []).filter(name=>name.endsWith(".md"));
    const advanced=editing?setupAdvanced(form.kind,form.options,false,{
      panel:control("notion",project.binding?.enabled?"管理 Notion 知识库":"连接 Notion 知识库","flat","nodes"),
      enabled:!!project.binding?.enabled
    },editing):"";
    const templates = `<div class="setup-line"><strong>${kinds[form.kind]}</strong><span class="tag green">${esc(source)}</span>
        <span class="spacer"></span>${saved.length ? setupSelect("template","应用模板",form.template,[["","内置模板"],...saved.map(t=>[t.name,t.name])]):""}</div>`;
    const ai = projectAISelect(form.dispatchProvider,form.dispatchModel,form,!editing);
    return `${editing?`<div class="bound-root">${icon("folder")}<span>${esc(form.directory)}</span>${control("open","打开","flat")}</div>`:""}
      ${editing ? `<div class="config-fields">${templates}${ai}</div>` : templates + ai}
      <p class="brief-hint">可以直接用模板，也可以写一句最在意的事，让 AI 帮你补全。</p>
      <textarea class="field project-brief" name="brief" aria-label="项目偏好" rows="5" maxlength="3000" placeholder="${form.kind==="dev"?"例如，只做网页版，改界面时给我看截图。":"例如，先给一页结论，表格都要注明数据来源。"}">${esc(form.brief)}</textarea>
      <div class="brief-actions"><div class="brief-tags" aria-label="常用要求">${quickChoices().map(([label,text],i)=>
        `<button type="button" data-setup="quick${i}" aria-pressed="${form.brief.includes(text)}">${icon(form.brief.includes(text)?"tick":"plus",13)}${label}</button>`).join("")}</div>
      <div class="setup-line"><span class="spacer"></span>${original?control("undo","还原","flat"):""}${control("ai","AI 补全","","idea")}</div></div>
      <details class="setup-extra" data-references><summary>参考资料与全局偏好</summary>
        ${editing ? area("background","项目介绍",form.background,2,6000) : ""}
        ${facts ? `<p class="small">本地识别 · ${esc(facts)}</p>`:""}
        ${docs.length ? check("useDocs","让 AI 参考 "+esc(docs.join("、"))+" 的开头内容（各最多 2000 字）"):""}
        ${check("inherit","继承全局项目偏好")}
        <p class="small">${esc(env.defaults || "全局偏好可在调度设置中修改。")}</p>
      </details>
      ${advanced}
      ${editing?`<details class="setup-extra"><summary>保存为项目模板</summary>
          ${inputField("templateName","模板名称","仅复用偏好和工作流程",60)}
          <p class="small">请核对偏好文字。项目介绍、目录和服务连接不会复制。</p>
          ${control("saveTemplate","保存模板")}</details>
          ${project.git?`<div class="setup-line">${control("githubEdit",project.github?"GitHub 已关联":"连接 GitHub","flat","git")}</div>`:""}`:""}`;
  }
  function githubUI() {
    const clone = form.mode==="clone", connected = info.remote;
    if (connected || clone) return `<p>${connected==="other"?"保留当前 origin，不修改远端。":esc(connected||form.github)}</p>
      <p class="small">${clone?"确认后克隆到新目录。":"已识别 origin，不会覆盖或推送。"}</p>`;
    const retry = project?.githubPending && form.remote==="create" ? check("retry","我已核对 GitHub，重试创建同名私有仓库") : "";
    return setupSelect("remote","仓库连接",form.remote,[["skip","暂不连接"],["create","新建私有仓库"],["link","关联已有仓库"]]) +
      (form.remote!=="skip" ? inputField("github","仓库名称",form.remote==="link"?"owner/repository":"repository 或 owner/repository",220) +
        '<p class="small">使用本机 gh 登录。配置 origin，不上传代码。</p>' + retry : "");
  }
  function services() {
    const connected=form.notion!=="skip";
    const notionPanel = `${title("nodes","Notion 知识库")}
      <p class="small">长期项目可用独立知识库，在手机上派发需求、查看进度。</p>
      ${setupSelect("notion","项目知识库",form.notion,[["skip","暂不连接"],["auto","按模板自动创建"],["bind","关联已有项目页"]])}
      ${form.notion==="auto" ? inputField("parent","上级页面链接 · 选填","留空时尝试创建私人项目页",2048)+
        `<p class="small">${kinds[form.kind]}模板 · 项目背景、偏好、独立需求库、验收与交付、${form.kind==="dev"?"版本与发布":"资料与口径"}、项目决策。</p>` :
        form.notion==="bind" ? inputField("page","项目首页链接","须有独立的需求数据库",2048):""}
      ${connected ? check("auto","允许 Notion 派发后自动调用项目的 AI")+
        '<p class="small">关闭时只接收，在本机开始。请仅向可信人员开放编辑权限。</p>':""}`;
    return `<div class="service-block">${title("git","GitHub")}
      ${githubUI()}
      ${form.kind==="work" && !info.repo && form.mode!=="clone" && form.remote==="skip" ? check("git","同时初始化本地 Git 仓库"):""}
      <p class="small">${info.repo?"沿用现有 Git 仓库"+(info.branch?" · "+esc(info.branch):""):localGit()?"使用独立 Git 仓库管理项目。":"直接使用本地目录，Git 可选。"}</p></div>
      ${setupAdvanced(form.kind,form.options,false,{panel:notionPanel,enabled:connected})}
      ${state.demo?'<p class="small">演练模式 · 禁止创建远端资源。</p>':""}`;
  }
  function summary() {
    const notion = form.notion==="skip"?"暂不连接":form.notion==="auto"?"新建独立知识库 · "+(form.parent||"私人页面"):"关联 "+form.page;
    const gh = form.mode==="clone"?"克隆 "+info.remote:info.remote? "保留 "+info.remote:
      form.remote==="skip"?"暂不连接":(form.remote==="create"?"新建私有仓库 ":"关联仓库 ")+form.github;
    const review = `${changes.length ? `<section class="preview-update"><h3>清单已更新，请重新核对</h3>
        <pre>${esc(changes.join("\n"))}</pre>
        <p class="small">项目偏好和服务选项已保留，尚未创建项目。</p></section>` : ""}
      ${info.files.length?`<details class="setup-extra"><summary>首次本地提交 · ${info.files.length} 个候选文件</summary>
        <p class="small">已排除缓存、常见敏感文件和 Git 忽略的文件，请核对清单。</p>
        <pre>${esc(info.files.join("\n"))}</pre></details>`:""}
      ${form.mode==="existing" ? `<div class="setup-line preview-tools">
        <small>${info.skipped?`已筛除 ${info.skipped} 个文件`:info.head?"核对本地分支和提交":"核对本地目录"}</small>
        <span class="spacer"></span>${control("rescan","重新核对","flat")}</div>`:""}
      ${info.files.length ? check("confirmBase","确认将上述文件提交到本地 Git，不推送"):""}`;
    return `${changes.length?review:""}<div class="setup-review"><h3>${esc(form.name)}</h3>
      ${part("项目类型",kinds[form.kind])}${part("调度 AI",aiName(form.dispatchProvider || state.settings.dispatchProvider)+(form.dispatchModel.trim()?" · "+form.dispatchModel.trim():""))}${part("执行 AI",project?.executePool?.length ? project.executePool.map(x=>aiName(x.provider)).join("、") : "跟随全局执行池")}${part("本地目录",info.path)}
      ${part("Git",info.head?"沿用 "+info.branch+" · "+info.head.slice(0,8):form.mode==="clone"?"随仓库导入":localGit()?"建立本地首个提交":"不初始化")}
      ${form.notion!=="skip"?part("Notion",notion)+part("同步与派发",intervalCopy(form.options.interval)+(form.auto?" · 自动执行":" · 仅接收")):""}
      ${part("GitHub",gh)}${part("并行上限",form.options.parallel+" 个任务")}
      ${form.kind==="dev"?part("需求分支",({head:"当前 HEAD",main:"本地 main",github:"GitHub main"})[form.options.base]+(form.options.related?" · 支持关联开发":" · 独立开发")):""}
      ${form.kind==="dev"?part("验收方式",form.options.joint?"可联合验收":"单独验收")+part("自动构建",flowSummary(form.options)):""}
      ${part("验收后",(form.options.delivery==="github"?deliveryHelp("github",form.options.base):deliveryCopy(form.options.delivery))+(form.options.tag?" 自动创建版本标签。":""))}</div>
      <details class="setup-extra"><summary>查看项目偏好</summary><p>${esc([form.background,form.brief].filter(Boolean).join("\n"))}</p></details>
      ${info.dirty && form.kind==="dev"?'<p class="notice amber">已有未提交改动，任务副本只使用已提交的内容。</p>':""}
      ${changes.length?"":review}
      <p class="small">确认后才会创建目录或连接外部服务。已完成的步骤会保留。</p>`;
  }
  function resultPage() {
    return `${title("tick","本地项目已创建")}
      <p class="small">${esc(info.path)}</p>
      ${Object.entries(outcomes).map(([k,v])=>`<div class="outcome">${part(k,v.message)}
      ${v.error ? control(k==="GitHub"?"retryRepo":"retryNotion","处理"+k+"连接"):""}</div>`).join("")}`;
  }
  function show(keepScroll=false) {
    const top=d.querySelector(".setup-content")?.scrollTop || 0;
    const advanced=keepScroll && d.querySelector("#advanced")?.open;
    const build=keepScroll && d.querySelector(".build-options")?.open;
    const refs=keepScroll && d.querySelector("[data-references]")?.open;
    let body = [basics,preferences,services,summary,resultPage,githubUI][step]();
    const label = editing ? step===5?"保存连接":"保存配置" : ["下一步","下一步","核对配置","确认创建","进入项目"][step];
    // The edit form shares this dialog with project creation and GitHub setup.
    d.classList.toggle("config-dialog", editing && step===1);
    d.innerHTML = `<div class="setup-head row"><h2 id="setupTitle">${editing?esc(project.name)+" · 项目配置":step===4?"初始化结果":"新建项目"}</h2>
      <span class="spacer"></span><button class="iconbtn" type="button" data-setup="close" aria-label="关闭">${icon("close",19)}</button></div>
      ${!editing && step<4?`<ol class="setup-steps">${stepNames.map((text,i)=>`<li class="${step===i?"now":i<step?"passed":""}" ${step===i?'aria-current="step"':""}><i>${i<step?icon("tick",12):i+1}</i>${text}</li>`).join("")}</ol>`:""}
      <div class="setup-content dialog-body">${body}</div>
      <div class="setup-foot"><div id="setupStatus" role="status" hidden></div><div class="row">
      ${step!==4?control("back",step===0 || editing && step===1?"取消":"上一步","flat"):""}
      <span class="spacer"></span>${control("next",label,"primary",step===3?"check":"")}</div></div>`;
    if (!d.open) d.showModal();
    if(advanced && d.querySelector("#advanced")) d.querySelector("#advanced").open=true;
    if(build && d.querySelector(".build-options")) d.querySelector(".build-options").open=true;
    if(refs && d.querySelector("[data-references]")) d.querySelector("[data-references]").open=true;
    d.querySelectorAll("textarea").forEach(el=>{
      el.style.height=Math.min(195,Math.max(el.offsetHeight,el.scrollHeight+2))+"px";
    });
    d.querySelector(".setup-content").scrollTop=keepScroll?top:0;
  }
  function message(text,error=false) {
    const el=$("setupStatus");
    if (!el) return;
    el.hidden=!text;
    el.textContent=text;
    el.classList.toggle("setup-error",error);
  }
  function validateFlow() {
    if(form.kind!=="dev") return;
    const o=form.options;
    const fail=msg=>{d.querySelectorAll("#advanced,.build-options").forEach(u=>u.open=true); throw Error(msg)};
    if(o.related && !["main","github"].includes(o.delivery)) fail("关联开发需要先选择合并到 main 的方式");
    if(o.testOn&&!o.test?.trim()) fail("请填写测试命令，或关闭自动测试");
    if(o.packOn&&(!o.package?.trim()||!o.artifact?.trim())) fail("请填写打包命令与产物相对路径");
    if([o.base,o.delivery].includes("github") && (state.demo||(!(info?.remote&&info.remote!=="other") && form.remote==="skip")))
      fail(state.demo?"演练模式不连接 GitHub，请选择本地流程":"请先连接 GitHub 仓库");
    if(o.base==="github" && form.remote==="create") fail("新仓库还没有远端 main，请先使用本地 main");
  }
  function snapshot() {
    const payload = {dispatchProvider:form.dispatchProvider,dispatchModel:form.dispatchModel.trim(),
      ...(editing && form.poolChanged ? {executePool:form.executePool} : {}),
      project:projectId,useDocs:form.useDocs, name:form.name.trim(), mode:form.mode, directory:form.directory.trim(),
      kind:form.kind, remote:form.remote, folder:form.folder.trim(), github:form.github.trim(), background:form.background.trim(),
      prefs:{text:form.brief}, inherit:form.inherit, options:form.options};
    return payload;
  }
  async function request(action,params,progress) {
    message(progress);
    const res=await fetch("/api/change",{method:"POST",headers:{"Content-Type":"application/json","X-Nexus":state.csrf},
      body:JSON.stringify({action,...params})});
    const result=await res.json();
    if(!res.ok) {
      const error=Error(result.error || "请检查工作台连接");
      if(action==="createProject" && result.code==="previewChanged" && result.current?.preview) error.current=result.current;
      throw error;
    }
    message("");
    return result;
  }
  function validate() {
    validateFlow();
    if (!form.name.trim() || !form.directory.trim()) throw Error("请填写项目名称并选择本地目录");
    if ((form.mode==="clone" || form.remote!=="skip") && !form.github.trim()) throw Error("请填写 GitHub 仓库名称");
    if (form.notion==="bind" && !form.page.trim()) {
      if(d.querySelector("#advanced")) d.querySelector("#advanced").open=true;
      throw Error("请粘贴独立的 Notion 项目首页链接");
    }
    if (state.demo && (form.mode==="clone" || form.notion!=="skip" || form.remote!=="skip")) throw Error("演练环境不能连接外部服务，请选择暂不连接");
    const sec=form.options.interval;
    if (!(Number.isInteger(sec) && (sec===0 || sec>=30 && sec<=86400))) throw Error("同步间隔应为 30 至 86400 秒");
  }
  async function connect(kind) {
    if (kind==="GitHub") return request("setupGitHub",{project:projectId,github:form.github.trim(),create:form.remote==="create",retry:form.retry},"正在核对 GitHub 仓库…");
    return request(form.notion==="auto"?"provision":"bind",{project:projectId, auto:form.auto,
      parent:form.notion==="auto"?form.parent.trim():"", page:form.notion==="bind"?form.page.trim():""},"正在连接独立的 Notion 知识库…");
  }
  function updatePreview(result, reset=false) {
    const changed=info?.preview!==result.preview;
    if(reset) changes=[];
    if(changed) {
      if(!reset && info) changes=previewChanges(info,result);
      form.confirmBase=false;
      form.useDocs=false;
    }
    info=result;
    if(info.remote || form.mode==="clone") form.remote="skip";
    return changed;
  }
  async function recheck() {
    const result=await request("inspectProject",snapshot(),"正在核对最新清单…");
    return updatePreview(result);
  }
  async function create() {
    validate();
    if (info.files.length && !form.confirmBase) throw Error("请核对首次提交的文件，然后勾选确认");
    let saved;
    try {
      saved = await request("createProject",{...snapshot(),git:localGit(),nonce:form.nonce,
        confirmBase:form.confirmBase,preview:info.preview},"正在准备本地项目…");
    } catch(err) {
      if(!err.current) throw err;
      updatePreview(err.current);
      show();
      return message("请核对上方变动，再确认创建。");
    }
    projectId=saved.id;
    for (const k of ["GitHub","Notion"]) {
      if (k==="GitHub" ? form.remote==="skip" || info.remote : form.notion==="skip") continue;
      try {
        const result=await connect(k);
        outcomes[k]={message:result.github || "已连接独立知识库"};
        if (k==="Notion" && form.notion==="auto") localStorage.setItem("project-notion-parent",form.parent.trim());
      } catch (err) {
        outcomes[k]={message:err.message,error:true};
      }
    }
    await sync(true);
    step=4;
    show();
  }
  function enter() {
    d.close();
    if (projectId && projectFor(projectId)) changeProject(projectId);
  }
  async function perform(action) {
    if (action==="close" || action==="back" && (step===0 || editing && step===1)) return step===4?enter():d.close();
    if (action==="back") {
      step=step===5?1:step-1;
      show();
    } else if (action==="next") {
      if (step===4) return enter();
      if (editing) {
        if (step===5) {
          if(form.remote!=="skip" && !info.remote) {
            try { await connect("GitHub"); }
            catch(err) {
              await sync(true);
              project=projectFor(projectId);
              if(project.githubPending) { form.github=project.githubPending; form.remote="link"; show(); }
              throw err;
            }
          }
          await sync(true);
          info.remote=projectFor(projectId)?.github;
          step=1; show();
          return message("已核对 GitHub 连接");
        }
        validateFlow();
        await request("project",snapshot(),"保存项目设置…");
        await sync(true); d.close(); toast("项目配置已保存");
      } else if (step===3) await create();
      else {
        if(step===0) {
          if(!form.name.trim() || !form.directory.trim()) throw Error("请填写项目名称并选择本地目录");
          const result=await request("inspectProject",snapshot(),"正在核对目录和 Git 状态…");
          updatePreview(result,true);
        }
        if(step===2) {
          validate();
          if(form.mode==="existing") await recheck();
        }
        step++;
        show();
      }
    } else if (action==="rescan") {
      if(await recheck()) show();
      else message("已核对，目录和提交清单没有变化。");
    } else if (action==="dev" || action==="work") {
      if (form.kind!==action) {
        form.kind=action;form.options=opts(action);form.brief=builtin(action);form.template="";
        source="内置模板";original=null;form.git=false;
        show(true);
      }
    } else if (["existing","new","clone"].includes(action)) {
      if (form.mode!==action) {
        form.mode=action;form.remote="skip";form.github="";form.directory="";
        show(true);
      }
    } else if (action==="choose") {
      const result=await request("chooseDirectory",{},"请在 Mac 上选择文件夹…");
      if(result.path) { form.directory=result.path; show(true); }
    } else if (action.startsWith("quick")) {
      const sentence=quickChoices()[Number(action.slice(5))][1];
      const next=toggleRequest(form.brief,sentence);
      if(next.length>3000) throw Error("项目偏好最多 3000 字，请先精简。");
      form.brief=next;
      show(true);
    } else if (action==="ai") {
      const result=await request("projectAI",snapshot(),aiName(state.settings.provider || "codex")+" 正在补全项目偏好…");
      if(!result.prefs?.text) throw Error("服务已更新，请保留原文后重新打开向导。");
      original={brief:form.brief,source};
      form.brief=result.prefs.text;source="AI 建议";
      show(); message("可以直接修改，也可以还原。");
    } else if (action==="undo") {
      form.brief=original.brief;source=original.source;original=null;
      show();
    } else if(action==="saveTemplate") {
      validateFlow();
      await request("saveProjectTemplate",{name:form.templateName,kind:form.kind,prefs:{text:form.brief},options:form.options},"正在保存模板…");
      await sync(true); message("已保存。下次新建同类项目时可选择该模板。");
    } else if(action==="open") {
      await request("openProjectFolder",{project:projectId},"正在打开目录…");
    } else if(action==="notion" || action==="retryNotion") {
      enter();notionDialog();
    } else if(action==="githubEdit" || action==="retryRepo") {
      if(action==="retryRepo") {
        enter();startProjectWizard(projectFor(projectId),true);return;
      }
      step=5;
      if (project.githubPending) form.remote="link";
      show();
    }
  }
  d.oninput = e=>{
    const el=e.target, k=el.name;
    if(!k || busy) return;
    if (el.tagName==="TEXTAREA") el.style.height=Math.min(195,Math.max(el.offsetHeight,el.scrollHeight+2))+"px";
    const val=el.type==="checkbox"?el.checked:el.value;
    if (k==="brief") {
      form.brief=val;
      d.querySelectorAll(".brief-tags button").forEach((item,i)=>{
        const selected=val.includes(quickChoices()[i][1]);
        if((item.getAttribute("aria-pressed")==="true")!==selected) {
          item.setAttribute("aria-pressed",String(selected));
          item.innerHTML=icon(selected?"tick":"plus",13)+quickChoices()[i][0];
        }
      });
    } else if (k==="setupInterval" || k==="customSeconds") {
      const custom = val==="custom" || k==="customSeconds";
      d.querySelector("#customInterval").hidden=!custom;
      form.options.interval = val==="custom"?Number(d.querySelector('[name=customSeconds]').value):Number(val);
    } else if(k==="setupLimit") form.options.parallel=Number(val);
    else if (["test","package","artifact"].includes(k)) {
      form.options[k]=val;
      d.querySelector(".build-options summary small").textContent=flowSummary(form.options);
    } else if(["delivery","base","related","joint","tag","testOn","packOn","install"].includes(k)) {
      const o=form.options;
      o[k]=val;
      if(k==="testOn"&&!val) o.test="";
      if(k==="packOn"&&!val) {o.package="";o.install=false;o.artifact=""}
      if(k==="delivery"&&(val==="main"||val==="github"&&o.base==="head")) o.base="main";
      if(k==="base"&&(val==="head"&&["main","github"].includes(o.delivery)||val==="github"&&o.delivery==="main")) o.delivery="manual";
      if(!["main","github"].includes(o.delivery)) o.tag=false;
      show(true);
    } else if (Object.hasOwn(form,k)) {
      form[k]=val;
      if(k==="dispatchProvider") form.dispatchModel="";
      if(k==="git") show(true);
    }
  };
  d.onchange=e=>{
    if (e.target.matches("[data-project-model],[data-project-limit],[data-project-pool]")) {
      if (e.target.matches("[data-project-model],[data-project-limit]") && e.target.value && e.target.value !== "0")
        e.target.closest(".pool-item").querySelector("[data-project-pool]").checked = true;
      form.executePool=readProjectPool(d);
      form.poolChanged=true;
    }
    const k=e.target.name;
    if (k==="template") {
      const template=env.templates.find(t=>t.name===form.template && t.kind===form.kind);
      form.brief=template?preferenceText(template.prefs):builtin(form.kind);
      form.options=template?{...template.options}:opts(form.kind);
      source=template?"自定义模板":"内置模板";original=null;
      show(true);
    }
    if (k==="notion" || k==="remote") {
      if (k==="notion" && form.notion==="auto" && !form.parent) form.parent=localStorage.getItem("project-notion-parent")||"";
      show(true);
    }
  };
  d.onclose=()=>{ if (!d.open) d.replaceChildren(); };
  d.oncancel=e=>{if(busy)e.preventDefault();else if(step===4)enter();};
  d.onclick=async e=>{
    const button=e.target.closest("[data-setup]");
    if(!button || busy) return;
    busy=true;
    d.setAttribute("aria-busy","true");
    const controls=Array.from(d.querySelectorAll("button, input, select, textarea"));
    controls.forEach(el=>el.disabled=true);
    message("");
    try { await perform(button.dataset.setup); }
    catch(err) { message(err.message,true); }
    finally { controls.forEach(el=>el.disabled=false);d.removeAttribute("aria-busy");busy=false; }
  };
  if(openGitHub) { step=5; form.remote=project.githubPending?"link":"skip"; }
  show();
}
