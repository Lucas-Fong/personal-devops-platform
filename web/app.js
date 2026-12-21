"use strict";
const $ = (id) => document.getElementById(id);
const esc = (x) =>
  String(x ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
function aiName(key) {
  return state?.providers?.find(p=>p.id===(key||"codex"))?.name || key || "Codex";
}
function aiOptions(value, inherit="", skip="", images=false) {
  const rows = (state.providers||[]).filter(p=>p.id!==skip);
  const option = (v,label,disabled=false)=>'<option value="'+esc(v)+'"'+(v===value?' selected':'')+
    (disabled?' disabled':'')+'>'+esc(label)+'</option>';
  return (inherit ? option("",inherit) : "") + rows.map(p=>{
    const hint=!p.installed?"未安装":images&&!p.images?"不支持图片":"";
    return option(p.id,p.name+(hint?" · "+hint:""),!!hint);
  }).join("");
}
function modelOptions(providerId, value, noneLabel = "CLI 默认") {
  const rows = (state.providers || []).find(p => p.id === providerId)?.models || [];
  const current = String(value || "");
  const option = (v, label) => '<option value="' + esc(v) + '"' + (v === current ? " selected" : "") + ">" + esc(label) + "</option>";
  const seen = new Set();
  let html = option("", noneLabel);
  for (const item of rows) {
    const id = typeof item === "string" ? item : item.id;
    const name = typeof item === "string" ? item : item.name || id;
    if (!id || seen.has(id)) continue;
    seen.add(id);
    html += option(id, name === id ? id : name);
  }
  if (current && !seen.has(current)) html += option(current, current + "（当前配置）");
  return html;
}
function modelProbe(key, model) {
  const last = state.probes?.[key];
  return last && (last.model || "") === (model || "") ? last : null;
}
function modelStatus(p, model, testing) {
  if (!p?.installed) return "未检测到命令";
  if (testing) return "正在测试…";
  return modelProbe(p.id, model)?.message || (p.models?.length ? "此模型未测试" : "暂无模型清单，沿用 CLI 默认");
}
function updateProbeRow(row) {
  const key = row.dataset.poolRow, button = row.querySelector("[data-ai]");
  const field = row.querySelector("[data-pool-model]"), label = row.querySelector('[role="status"]');
  const p = state.providers.find(p=>p.id===key), testing = !!button.dataset.pending || state.testingAI?.includes(key);
  label.textContent = modelStatus(p, field.value, testing);
  label.classList.toggle("ai-failed", !testing && modelProbe(key,field.value)?.ok===false);
  label.classList.toggle("ai-connected", !testing && modelProbe(key,field.value)?.ok===true);
  button.disabled = !!testing || !p?.installed;
  field.disabled = !!testing;
}
function poolEntries(s) {
  if (Array.isArray(s?.executePool) && s.executePool.length)
    return s.executePool.map(e=>({provider:e.provider, model:e.model||"", limit:e.limit||1}));
  const key = s?.provider || "codex";
  return [{provider:key, model:s?.executeModel || "", limit:s?.providerLimits?.[key] || Math.min(4, s?.limit || 2)}];
}
function effectivePool(project) {
  const base = poolEntries(state.settings);
  if (!project) return base;
  if (Array.isArray(project.executePool) && project.executePool.length) {
    const map = new Map(project.executePool.map(e=>[e.provider,e]));
    const out = base.filter(e=>map.has(e.provider)).map(e=>{
      const o = map.get(e.provider);
      return {provider:e.provider, model:o.model || e.model, limit:o.limit || e.limit};
    });
    if (out.length) return out;
  } else if (project.provider) {
    const e = base.find(x=>x.provider===project.provider);
    return [{provider:project.provider, model:project.executeModel || e?.model || "", limit:e?.limit || 2}];
  }
  return base;
}
function projectPoolHTML(project) {
  const base = poolEntries(state.settings);
  const chosen = Array.isArray(project?.executePool) ? project.executePool : null;
  const map = new Map((chosen || []).map(e=>[e.provider, e]));
  const rows = base.map(e=>{
    const providerInfo = (state.providers||[]).find(x=>x.id===e.provider) || {id:e.provider, name:e.provider};
    const sel = map.get(e.provider);
    const checked = chosen ? !!sel : false;
    return '<div class="pool-item"><label class="pool-head"><input type="checkbox" data-project-pool="'+esc(e.provider)+'"'+(checked?' checked':'')+'> '+esc(providerInfo.name)+'</label>'+
      '<span class="pool-fields"><select class="field" data-project-model="'+esc(e.provider)+'" aria-label="'+esc(providerInfo.name)+' 本项目模型">'+
      modelOptions(e.provider, sel?.model || "", "跟随全局 · " + (e.model || "CLI 默认"))+'</select>'+
      '<select data-project-limit="'+esc(e.provider)+'" aria-label="'+esc(providerInfo.name)+' 本项目并行上限">'+
      [0,1,2,3,4].map(n=>'<option value="'+n+'"'+(n===(sel?.limit || 0)?' selected':'')+'>'+(n?'并行 '+n+' 项':'并行跟随全局 · '+e.limit+' 项')+'</option>').join('')+
      '</select></span></div>';
  }).join("");
  return '<div class="project-pool"><div class="small">本项目执行 AI（从全局执行池中勾选；都不勾选则跟随全局池）</div>'+rows+'</div>';
}
function projectAISelect(dispatchProvider = "", dispatchModel = "", project = null, globalOnly = false) {
  const dispatchKey = dispatchProvider || state.settings.dispatchProvider || "codex";
  const inheritModel = dispatchProvider ? "CLI 默认" : "跟随全局 · " + (state.settings.dispatchModel || "CLI 默认");
  return '<div class="ai-project" id="projectAI"><label class="stack">项目调度 AI<select name="dispatchProvider" id="projectDispatchAI">'+
    aiOptions(dispatchProvider || "", "跟随全局 · " + aiName(state.settings.dispatchProvider)) +
    '</select></label><label class="stack">调度模型<select class="field" name="dispatchModel" id="projectDispatchModel" aria-label="项目调度模型">'+
    modelOptions(dispatchKey, dispatchModel || "", inheritModel) + '</select></label></div>'+
    (globalOnly
      ? '<p class="small note-text">执行 AI 跟随全局执行池，创建后可在项目配置中限定本项目可用的执行 AI、模型与并行上限。</p>'
      : projectPoolHTML(project) + '<p class="small note-text">调度 AI 负责新需求分派，只能在执行池内选择。本项目勾选后只从勾选的 AI 中分派；模型与并行留空即跟随全局。已有任务沿用原 AI 和模型。</p>');
}
function readProjectPool(root) {
  const picked = [...root.querySelectorAll("[data-project-pool]")].filter(el=>el.checked).map(el=>{
    const key = el.dataset.projectPool;
    const row = el.closest(".pool-item");
    return {provider: key, model: row.querySelector("[data-project-model]").value.trim(),
      limit: Number(row.querySelector("[data-project-limit]").value) || 0};
  });
  return picked.length ? picked : null;
}
function providerSettings(s) {
  const entries = poolEntries(s);
  const map = new Map(entries.map(e=>[e.provider, e]));
  const row = (label, id, modelId, value, model, hint) =>
    '<div class="ai-role"><label class="stack">'+label+'<select id="'+id+'">'+aiOptions(value)+'</select></label>'+
    '<label class="stack">模型<select class="field" id="'+modelId+'" aria-label="调度模型">'+modelOptions(value || "codex", model, "CLI 默认")+'</select></label></div>'+
    '<p class="small">'+hint+'</p>';
  const rows = (state.providers||[]).map(p=>{
    const on = map.has(p.id);
    const e = map.get(p.id) || {model:s.providerModels?.[p.id] || "", limit:2};
    const status = modelProbe(p.id, e.model);
    const testing = state.testingAI?.includes(p.id);
    return '<div class="ai-pool-row'+(on?'':' off')+'" data-pool-row="'+esc(p.id)+'">'+
      '<label class="pool-head"><input type="checkbox" data-pool-on="'+esc(p.id)+'"'+(on?' checked':'')+'> <b>'+esc(p.name)+'</b></label>'+
      '<small id="ai-status-'+esc(p.id)+'" role="status"'+(status&&!testing?' class="'+(status.ok?'ai-connected':'ai-failed')+'"':'')+'>'+
      esc(modelStatus(p, e.model, testing))+'</small>'+
      '<label class="pool-field">默认模型<select class="field" data-pool-model="'+esc(p.id)+'" aria-label="'+esc(p.name)+' 模型"'+(testing?' disabled':'')+'>'+modelOptions(p.id, e.model, "CLI 默认")+'</select></label>'+
      '<label class="pool-field">并行<select data-pool-limit="'+esc(p.id)+'" data-limit="'+esc(p.id)+'" aria-label="'+esc(p.name)+' 并行上限">'+
      [1,2,3,4].map(n=>'<option value="'+n+'"'+(n===(e.limit||2)?' selected':'')+'>'+n+' 项</option>').join('')+'</select></label>'+
      '<button class="btn flat" data-do="testProvider" data-ai="'+esc(p.id)+'"'+(!p.installed||testing?' disabled':'')+'>测试连接</button></div>';
  }).join("");
  return '<section class="config-card" id="defaultAI"><h4>调度 AI</h4>'+
    row("调度 AI","dispatchAI","dispatchModel",s.dispatchProvider||"codex",s.dispatchModel,
      "提交时直接指定池内 AI 可跳过调度。未指定时由调度 AI 选择，调度失败时使用池内第一个 AI。")+
    '</section><section class="config-card ai-prefs config-wide"><h4>执行 AI 池</h4><p class="small">勾选后参与新任务分派。未勾选时也能保存默认模型。已有任务不受影响。</p>'+
    '<div class="ai-pool">'+rows+'</div>'+
    '<p class="small">测试连接会用所选模型发送一次固定测试文字。DeepSeek Harness 复用本机 API 配置，无需在工作台填写密钥。</p></section>';
}
function handoffPanel(j) {
  const old=j.provider||"codex";
  const options=aiOptions("","请选择接手的 AI",old,j.attachments?.some(a=>a.type?.startsWith("image/")));
  return '<section class="notice ai-transfer"><h3>更换执行 AI</h3><p>当前为 '+esc(aiName(old))+
    '。原会话会保留，新 AI 将从本条需求、反馈、计划、附件、代码和诊断记录继续，不会收到完整的原聊天。</p>'+
    '<label class="stack">交给<select id="handoffAI">'+options+'</select></label>'+
    '<p class="small">保持当前状态。暂停或报错的任务更换后，点「继续执行」或「重试当前环节」。待验收任务在打回后使用新 AI。</p>'+
    '<div class="actions">'+btn("switchProvider","确认更换","primary")+btn("cancelProvider","取消")+'</div></section>';
}
function providerOf(key) {
  return (state?.providers||[]).find(p=>p.id===(key||"codex")) || null;
}
function currentModelId(j) {
  const p=providerOf(j.provider||"codex");
  return j.model || p?.defaultModel || "";
}
function modelName(key, value) {
  const p=providerOf(key), id=value || p?.defaultModel || "default";
  const found=(p?.models||[]).find(m=>m.id===id);
  if (found) return found.name;
  return id===(p?.defaultModel||"default") ? "默认模型" : id;
}
function modelLabel(j) {
  const key=j.provider||"codex";
  if (j.model) return modelName(key,j.model);
  if (j.conversation?.model) return j.conversation.model;
  return modelName(key,currentModelId(j));
}
function modelHistory(j) {
  if (!j.modelHistory?.length) return "";
  return '<details class="model-history"><summary>模型切换记录 · '+j.modelHistory.length+' 次</summary>'+
    j.modelHistory.slice().reverse().map(x=>'<div class="small">'+time(x.at)+' · '+
      esc(x.fromName||x.fromModel||"默认模型")+' → '+esc(x.toName||x.toModel||"默认模型")+
      (x.stage?' · 原状态 '+esc(x.stage):'')+'</div>').join("")+'</details>';
}
function modelPanel(j) {
  const key=j.provider||"codex", current=currentModelId(j), rows=providerOf(key)?.models || [];
  const options=modelOptions(key,current);
  return '<section class="notice ai-transfer"><h3>切换模型</h3><p>当前为 '+esc(aiName(key))+' · '+esc(modelName(key,current))+
    '。只影响本条需求，原需求、反馈、计划、验收条件和代码保留；原会话保留，新模型会建立新会话继续。失败时不会自动切换到其他模型或 AI。</p>'+
    '<label class="stack">模型<select id="handoffModel">'+options+'</select></label>'+
    '<p class="small">运行中的需求请先暂停，等待当前环节结束后再切换。切换后点「继续执行」或「重试当前环节」。</p>'+
    '<div class="actions">'+btn("switchModel","确认切换","primary")+btn("cancelModel","取消")+'</div></section>';
}
const paths = {
  tick: "M4 12l5 5L20 6",
  clip: "M20.5 11.5 11 21a6 6 0 0 1-8.5-8.5l10-10a4 4 0 0 1 5.7 5.7L8.5 18a2 2 0 1 1-2.8-2.8l9-9",
  download: "M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4",
  pause: "M8 5v14M16 5v14",
  shelve: "M3 12v7h18v-7M12 3v11m-4-4 4 4 4-4",
  play: "M6 4l13 8-13 8Z",
  sliders: "M3 7h4m4 0h10M3 17h10m4 0h4M7 5h4v4H7zM13 15h4v4h-4z",
  git: "M6 4v12m0 0a3 3 0 1 0 .1 0M18 9a3 3 0 1 0-.1 0M6 16c1-6 12 0 12-7",
  flag: "M5 21V4c6-4 8 4 15 0v10c-7 4-9-4-15 0",
  idea: "M9 17c0-3-4-4-4-8a7 7 0 1 1 14 0c0 4-4 5-4 8zm1 4h4",
  up: "M5 18 18 5M6 5h12v12",
  right: "M4 12h16m-5-5 5 5-5 5",
  nodes: "M3 3h7v6H3zM14 15h7v6h-7zM14 3h7v6h-7zM6 9v9h8m-4-12h4",
  code: "m7 7-5 5 5 5m10-10 5 5-5 5M14 4l-4 16",
  test: "M8 3h8M10 3v6L4 19q-1 2 2 2h12q3 0 2-2L14 9V3M7 14h10",
  box: "M3 7l9-5 9 5v10l-9 5-9-5zM3 7l9 5 9-5M12 12v10M7.5 4.5l9 5",
  check:
    "M8 4H5a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6a2 2 0 0 0-2-2h-3M8 2v5h8V2ZM8 14l3 3 5-6",
  search: "M18 10.5a7.5 7.5 0 1 0-15 0 7.5 7.5 0 0 0 15 0Zm-2 5.5 5 5",
  archive: "M2 4h20v5H2zM4 9v11h16V9m-11 5h6",
  close: "M6 6l12 12M6 18 18 6",
  cpu: "M5 5h14v14H5zM9 9h6v6H9zM2 9h3m-3 6h3m14-6h3m-3 6h3M9 2v3m6-3v3M9 19v3m6-3v3",
  lock: "M4 10h16v11H4zM7 10V7a5 5 0 1 1 10 0v3m-5 5v2",
  chevron: "m9 6 6 6-6 6",
  plus: "M5 12h14m-7-7v14",
  list: "M9 6h12M9 12h12M9 18h12M3 6h1M3 12h1M3 18h1",
  folder: "M3 5h7l2 3h9v11H3z",
  refresh: "M4 12a8 8 0 1 0 2-5L3 10M3 4v6h6",
};
function icon(name, sz = 16) {
  return (
    '<svg aria-hidden="true" width="' +
    sz +
    '" height="' +
    sz +
    '" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.75" fill="none" stroke-linecap="round" stroke-linejoin="round"><path d="' +
    paths[name] +
    '"/></svg>'
  );
}
document
  .querySelectorAll("[data-icon]")
  .forEach(
    (el) =>
      (el.innerHTML = icon(
        el.dataset.icon,
        el.classList.contains("iconbtn") ? 18 : 16,
      )),
  );
function draw() {
  let layers = "";
  const curves = [
    [
      114, 114, 97, 96, 95, 73, 69, 71, 52, 51, 27, 22, 34, 49, 42, 54, 38, 27,
      34, 19, 17, 32, 34,
    ],
    [
      125, 117, 127, 99, 83, 94, 82, 86, 73, 69, 84, 72, 60, 50, 45, 32, 43, 48,
      61, 51, 64, 53, 39,
    ],
    [
      117, 138, 126, 134, 141, 114, 100, 91, 102, 90, 84, 89, 80, 82, 70, 68,
      59, 33, 41, 45, 32, 42, 46,
    ],
    [
      163, 155, 150, 135, 129, 137, 133, 120, 128, 117, 112, 100, 95, 86, 96,
      89, 75, 82, 61, 62, 50, 29, 30,
    ],
  ];
  curves.forEach((arr, i) => {
    let points = [];
    for (let x = 0; x < 840; x++) {
      const a = x / 40,
        t = a % 1,
        k = Math.floor(a);
      let y =
        arr[k] * (1 - t) +
        arr[k + 1] * t +
        Math.sin(x * 0.083) * 2 +
        Math.sin(x * 0.24 + i) * 1.2 +
        Math.sin(x * 0.65) * 0.6;
      points.push(x + "," + y.toFixed(1));
    }
    layers +=
      '<polygon points="0,204 ' +
      points.join(" ") +
      ' 840,204" fill="' +
      ["#bddfd4", "#8dc9b7", "#4ba28c", "#257e70"][i] +
      '"/>';
  });
  $("ridge").innerHTML =
    '<svg viewBox="0 0 840 206" preserveAspectRatio="none"><defs><linearGradient id="fade" x1="0" x2="0" y1="0" y2="1"><stop offset=".23" stop-color="white"/><stop offset=".84" stop-color="black"/></linearGradient><mask id="mist"><rect width="840" height="206" fill="url(#fade)"/></mask></defs><g mask="url(#mist)"><circle cx="499" cy="46" r="32" fill="#fff9dd"/>' +
    layers +
    '<path d="M326 90Q470 17 615 42T844 1" stroke="#fafefb" stroke-dasharray="4 5" stroke-width="1.4" fill="none"/><g fill="white" stroke="#529f8c" stroke-width="2"><circle cx="424" cy="52" r="4"/><circle cx="614" cy="42" r="4"/><circle cx="765" cy="35" r="4"/></g></g></svg>';
}
draw();
const info = {
  todo: ["待处理","pending",""],
  doing: ["跟进中","active","blue"],
  done: ["已完成","done","green"],
  inbox: ["待拆解", "pending", ""],
  planning: ["拆解中", "active", "blue"],
  ready: ["等待开发", "pending", ""],
  coding: ["开发中", "active", "blue"],
  verify: ["等待测试", "pending", ""],
  testing: ["测试中", "active", "blue"],
  packready: ["等待打包", "pending", ""],
  packaging: ["打包中", "active", "blue"],
  staged: ["待安装", "pending", ""],
  installing: ["安装中", "active", "blue"],
  rollback: ["等待回退", "pending", "amber"],
  rollingback: ["回退中", "active", "blue"],
  waiting: ["等你补充", "attention", "amber"],
  error: ["执行受阻", "attention", "red"],
  paused: ["已暂停", "attention", "amber"],
  shelved: ["已搁置", "shelved", ""],
  cancelled: ["已取消", "cancelled", ""],
  review: ["待验收", "review", "green"],
  accepted: ["待推送", "review", "green"],
  release: ["等待发布", "pending", ""],
  releasing: ["发布复核中", "active", "blue"],
  published: ["已推送", "done", "green"],
  archived: ["已归档", "archived", ""],
};
let state,
  latest = "",
  current = "",
  tab = "review",
  urgent = false,
  sending = false,
  online = false,
  timer,
  draftKey = "nexus-draft",
  lastDialog = "";
let hist = null,
  histSeq = 0;
const kinds = {nexus: "Nexus", dev: "软件开发", work: "AI 协作", manual: "手动跟进"};
const policies = {
  nexus: "开发和测试可并行。准备验收时会重启本机 Nexus。你确认通过后才会复测并合并 main。",
  dev: "每条需求在独立副本开发并检查差异。请在本机测试并验收。",
  work: "所选 AI 按项目资料起草 Markdown 文稿，保留每轮交付稿供你验收。",
  manual: "手动更新进度、提交交付说明和验收，不调用 AI。"
};
const projectFor = (id) => state?.projects.find(p => p.id === id);
const draftProviders = new Map();
function showTaskProvider(p) {
  const select=$("taskAI"), pool=effectivePool(p);
  const key=pool[0]?.provider || p.provider || state.settings.provider || "codex";
  const dispatch=p.dispatchProvider || state.settings.dispatchProvider || "codex";
  $("aiChoice").hidden=p.kind==="manual";
  if (p.kind==="manual") return;
  const value=pool.find(e=>e.provider===draftProviders.get(p.id))?.provider||"";
  const html='<option value="">由调度 AI 决定</option>'+pool.map(e=>{
    const a=state.providers?.find(x=>x.id===e.provider) || {name:e.provider};
    return '<option value="'+esc(e.provider)+'">'+esc(a.name)+'</option>';
  }).join("");
  if (select.dataset.options!==html) {
    select.innerHTML=html;
    select.dataset.options=html;
  }
  select.value=value;
  const target=state.providers?.find(a=>a.id===(value||key));
  const model=pool.find(e=>e.provider===(value||key))?.model;
  const result=modelProbe(value||key, model);
  $("taskAIHint").textContent=target&&!target.installed?"未安装":result?.ok===false?"连接失败，请检查调度设置":
    value?"指定 "+aiName(value)+" 执行 · "+(model || "CLI 默认"):
    aiName(dispatch)+" 调度 · 默认 "+aiName(key)+" · "+(model || "CLI 默认");
}
$("taskAI").addEventListener("change", e=>{
  draftProviders.set(selected,e.target.value);
  showTaskProvider(currentProject());
});
document.addEventListener("change", e=>{
  const box=e.target.closest("[data-pool-on]");
  if(box) box.closest("[data-pool-row]").classList.toggle("off", !box.checked);
  if(e.target.matches("[data-pool-model]")) updateProbeRow(e.target.closest("[data-pool-row]"));
  if(e.target.closest("#prefs") && e.target.matches("[data-project-model],[data-project-limit]") && e.target.value && e.target.value!=="0")
    e.target.closest(".pool-item").querySelector("[data-project-pool]").checked=true;
  if(e.target.id==="dispatchAI" && $("dispatchModel"))
    $("dispatchModel").innerHTML=modelOptions(e.target.value, "", "CLI 默认");
  if(e.target.id==="projectDispatchAI" && $("projectDispatchModel")) {
    const own=e.target.value;
    const inherit="跟随全局 · "+((state.settings&&state.settings.dispatchModel)||"CLI 默认");
    $("projectDispatchModel").innerHTML=modelOptions(own || (state.settings&&state.settings.dispatchProvider) || "codex",
      "", own ? "CLI 默认" : inherit);
  }
});
let selected = localStorage.getItem("current-project") || "nexus", allProjects = false;
const currentProject = () => projectFor(selected) || projectFor("nexus");
const notionURL = (id) => "https://www.notion.so/" + id.replaceAll("-", "");
const linkTo = (key, label) => '<a class="notion-link" href="' + esc(notionURL(key)) + '" target="_blank" rel="noopener noreferrer">' + label + " ↗</a>";
function showComposer(open) {
  const toggle = $("toggleComposer");
  if (!toggle) return;
  toggle.setAttribute("aria-expanded", String(open));
  toggle.innerHTML = open ? "收起输入框" : icon("plus", 15) + "提需求";
  $("projectHeader").classList.toggle("compact", !open);
  $("composer").hidden = !open;
  if (open) resize();
}
function projectHome() {
  tab = selected === "nexus" ? "review" : "all";
  showComposer(selected !== "nexus" || !!input.value || !!intake.batch("prompt").length);
}
function changeProject(id) {
  selected = id;
  localStorage.setItem("current-project", id);
  draftKey = id === "nexus" ? "nexus-draft" : "project-draft-" + id;
  nonce = localStorage.getItem(draftKey + "-nonce") || (id === "nexus" && localStorage.getItem("nexus-nonce")) || crypto.randomUUID();
  input.value = localStorage.getItem(draftKey) || "";
  intake.render("prompt");
  projectHome();
  if (urgent) $("flag").click();
  $("search").value = "";
  allProjects = false;
  render();
}
function renderProject() {
  const p = currentProject(), k = p.kind, online = p.binding?.enabled;
  const options = state.projects.map(v => '<option value="' + esc(v.id) + '">' + esc(v.name) + '</option>').join("");
  if ($("project").dataset.options !== options) {
    $("project").innerHTML = options;
    $("project").dataset.options = options;
  }
  $("project").value = p.id;
  showTaskProvider(p);
  $("base").hidden = k !== "nexus";
  $("localNote").textContent = state.demo && k === "nexus" ? "" : policies[k];
  if (p.rootId)
    $("localNote").textContent = k==="dev" ? (p.options?.related?"支持关联开发。":"每条需求独立开发。")+
      (p.options?.joint?"可联合验收。":"单独验收。")+deliveryCopy(p.options?.delivery) : policies[k]+" "+deliveryCopy(p.options?.delivery);
  $("prompt").placeholder = k === "manual" ? "记录要跟进的事，可添加附件…" : k === "work" ? "写下任务目标和交付要求，可拖入参考资料…" : "想加什么功能，或修复什么问题？可拖入文件或粘贴截图。";
  const status = state.notion?.[p.id] || {};
  if ($("historyButton")) $("historyButton").hidden = !p.repo;
  $("notion").hidden = !p.binding && !p.setup;
  $("notion").classList.toggle("warn", !!status.error);
  $("notion").textContent = !online ? (p.binding ? "Notion 已断开" : "连接 Notion") : "Notion · " +
    (status.busy ? "同步中" : status.error ? "需检查" : status.time ? time(status.time) : "等待同步");
  const steps = {
    nexus: [["nodes","AI 拆解"],["code","开发"],["test","自动测试"],["box","更新本机"]],
    dev: [["nodes","AI 拆解"],["code","独立开发"],["git","差异检查"]],
    work: [["nodes","AI 拆解"],["list","撰写文稿"],["folder","保存交付稿"]],
    manual: [["list","记录需求"],["flag","跟进进展"],["folder","提交说明"]]
  }[k];
  if (k==="dev" && p.options) {
    if (p.options.test) steps.push(["test","自动测试"]);
    if (p.options.package) steps.push(["box","打包"]);
    if (p.options.install) steps.push(["folder","安装"]);
  }
  $("flow").innerHTML = [...steps,["check","人工验收"]].map(([i,l]) => "<span>" + icon(i,15) + l + "</span>").join(icon("right",15));
}
function distributionHTML(s, pending = "") {
  const result = s.distribution || {}, a = result.artifact;
  const last = result.message ? '<div class="rule"><strong>' + esc(result.message) + '</strong>' +
    (result.tag ? '<p><code>' + esc(result.tag) + ' · ' + esc(result.sha.slice(0,8)) + '</code></p>' : "") +
    (a ? '<details><summary>' + esc(a.name) + '</summary><code>' + esc(a.size) + ' 字节 · ' +
       esc(a.passed) + ' 项测试通过<br>SHA-256 · ' + esc(a.sha256) + '</code></details>' : "") +
    (result.error ? '<pre class="notice error">' + esc(result.error) + '</pre>' : "") +
    (result.link ? '<p><a target="_blank" rel="noopener noreferrer" href="' + esc(result.link) + '">前往 GitHub 下载 ↗</a></p>' : "") +
    '</div>' : "";
  if (result.busy) return last + (result.locked ? '<p class="small">已进入推送阶段，请等待核验完成。</p>' :
    '<div class="actions">' + btn("stopDistribution","停止本次发布") + '</div>');
  const source = '<p>从已合入的 <code>main · v' + esc(s.version) + ' · ' + esc(s.main.slice(0,8)) +
    '</code> 发布，不含待验收需求。</p>' +
    '<p class="small">源码保留在私有仓库的 <code>release/beta</code> 分支。DMG 通过 <a href="https://github.com/Lucas-Fong/Nexus-Beta/releases" target="_blank" rel="noopener noreferrer">Nexus-Beta</a> 的 GitHub 预发布公开下载，内测版也能通过「更新」获取。</p><p class="small">本机架构 · 临时签名，未经 Apple 公证。旧内测版首次切换下载地址需手动安装。</p>';
  const conflict = s.settings.pause ? "请先恢复调度" :
    (!s.synced || s.warning || s.syncing || s.issue) ? "请先同步 GitHub main" :
    s.jobs.some(j => j.kind === "nexus" && has(j.state,"testing packaging installing rollingback release releasing")) ?
      "等待当前测试、安装或发布结束后再操作" : "";
  if (conflict) return last + source + '<div class="actions"><button type="button" class="btn" disabled>发布新内测版</button><small>' + conflict + '</small></div>';
  const retry = result.failed && a && result.sha === s.main;
  if (pending && (pending !== "retryDistribution" || retry)) {
    return last + source + '<div class="notice"><strong>确认向所有人公开安装包？</strong><p>' +
      (pending === "retryDistribution" ? "将复用同一份已校验的安装包，继续核对上传记录。" :
      "将全量复测、制作新的内测 DMG 并上传。不会更改 main 或替换本机应用。") +
      '</p><div class="actions">' + btn(pending, pending === "retryDistribution" ? "确认继续发布" : "确认打包并发布", "primary") +
      btn("cancelDistribution","取消") + '</div></div>';
  }
  return last + source + '<div class="actions">' +
    (retry ? btn("prepareRetry","继续发布原安装包","primary") : "") +
    btn("prepareDistribution",retry ? "另发新版本" : "发布新内测版","", "git") + '</div>';
}
function renderDistribution(pending) {
  const box = $("distribution");
  if (!box) return;
  const key = JSON.stringify([state.main,state.version,state.distribution?.run]);
  if (box.dataset.key !== key) pending = "";
  pending = pending ?? box.dataset.pending ?? "";
  const html = distributionHTML(state,pending);
  if (pending && !html.includes('data-do="' + pending + '"')) pending = "";
  if (box.dataset.html !== html) {
    box.innerHTML = html;
    box.dataset.html = html;
  }
  box.dataset.pending = pending;
  box.dataset.key = key;
}
function projectDialog(create) {
  const p = currentProject();
  if (create || p.rootId) return startProjectWizard(create ? null : p);
  const d = $("prefs");
  const field = (label,id,value,limit) => '<label class="stack config-wide">' + label + '<textarea class="field" id="' + id + '" maxlength="' + limit + '" rows="3">' + esc(value) + '</textarea></label>';
  d.innerHTML = '<div class="row dialog-head"><h2 id="pref-title">' + esc(p.name) + ' · 项目配置</h2><span class="spacer"></span>' + closeBtn + '</div><div class="dialog-body">' +
    '<div class="config-fields"><p class="small">' + esc(policies[p.kind]) + (p.repo ? '<br><code>' + esc(p.repo) + '</code>' : '') + '</p>' +
    (p.kind!=="manual"?projectAISelect(p.dispatchProvider,p.dispatchModel,p):"") +
    (p.id === "nexus" && !state.demo ? '<details class="config-wide" id="distributionPanel"><summary>内测发布</summary><div id="distribution"></div></details>' : "") +
    field("项目背景","background",p.background,6000) + field("项目配置 · 交付要求和限制","config",p.config,3000) + '</div>' +
    '<p class="small note-text">仅用于本项目后续任务。请勿填写密钥。</p>' +
    setupAdvanced(p.kind,p.options || {interval:60,parallel:4,delivery:"manual"},true,
      {panel:btn("notion",p.binding?.enabled?"管理 Notion 知识库":"连接 Notion 知识库"),enabled:!!p.binding?.enabled}) +
    (p.knowledge ? '<details><summary>Notion 项目资料</summary><p>' + esc(p.knowledge) + '</p></details>' : "") +
    '</div><div class="actions config-actions">' + btn("saveProfile", "保存配置", "primary") + "</div>";
  renderDistribution("");
  d.classList.add("config-dialog");
  if (!d.open) d.showModal();
}
function notionDialog() {
  const d = $("prefs"), p = currentProject(), b = p.binding, st = state.notion?.[p.id] || {};
  d.innerHTML = '<div class="row dialog-head"><h2 id="pref-title">Notion 知识库</h2><span class="spacer"></span>' +
    closeBtn + '</div><div class="dialog-body"><h3>' + esc(p.name) + '</h3>' +
    '<p class="small note-text">每个项目独立管理背景、配置和需求清单。使用本机 Notion CLI 的登录。能编辑清单的人都能派发任务，请限制编辑权限。</p>' +
    (!b && state.template ? '<div class="actions">' + linkTo(state.template, "打开 Notion 空白模板") + '</div><p class="small note-text">在 Notion 复制整页，再用副本链接绑定。母版不会接收任务。</p>' : "") +
    (state.demo ? '<div class="notice amber">演练环境不会连接或写入 Notion。</div>' :
    (b ? '<div class="actions">' + linkTo(b.page,"打开项目知识库") + linkTo(b.db,"需求清单") + '</div>' +
      '<p class="small note-text">' + (b.enabled ? st.busy ? "正在同步" : st.time ? "最近同步 " + time(st.time) : "等待同步" : "已断开，历史关联保留") + '</p>' +
      (st.error ? failureNotice(st.error) : "") : "") +
    '<section><p>手机填好「需求」和「需求说明」，将「操作」选为「派发」。Mac 醒着且服务在线时，' + intervalCopy(p.options?.interval) + '。</p>' +
    '<p class="small note-text">同步时写入新需求，旧任务可在详情中关联。请在本机验收。' +
      (p.kind==="nexus"?"Nexus 验收通过后自动合并 main。":"") + '</p></section>' +
    (b ? "" : '<label class="stack">独立项目页链接<input id="pageURL" type="url" class="field" value="' + esc(p.setup ? notionURL(p.setup) : "") + '" placeholder="粘贴模板副本或项目首页链接"></label>' +
    '<p class="small note-text">可绑定已有模板副本，或在空白项目页初始化。留空时自动新建项目知识库。</p>' +
    '<details class="setup-extra"><summary>新建位置 · 选填</summary><label class="stack">上级页面链接<input type="url" class="field" id="notionParent" placeholder="留空时尝试新建私人页"></label></details>') +
    (p.kind === "manual" ? "" : '<label class="row check-line"><input id="auto" type="checkbox" ' + (b?.auto ? "checked" : "") + '>允许 Notion 派发后自动调用项目的 AI' + (p.kind === "nexus" ? "并更新本机 Nexus" : "") + '。关闭时只接收，需在本机开始。</label>') +
    '<div class="actions">' +
    (b?.enabled ? btn("syncNotion","立即同步","primary","refresh") + btn("bind","保存设置") + btn("disconnect","断开同步","danger")
      : b ? btn("bind","重新连接","primary") : btn("bind","绑定已有项目页","primary") + btn("provision","初始化并绑定")) + '</div>' +
    '<p class="small note-text" role="status" id="notionResult"></p>') + '</div>';
  d.classList.remove("config-dialog");
  if (!d.open) d.showModal();
}
$("project").onchange = () => changeProject($("project").value);

const activeJob = () => state?.jobs.find((j) => j.id === current);
const batchLead = j => !j.batch || j.batch.ids[0] === j.id;
const batchLabel = j => j.batch ? " · " + j.batch.ids.join("、") : "";
const batchJobs = j => j.batch ? j.batch.ids.map(id => state.jobs.find(x => x.id === id && x.batch?.key === j.batch.key)).filter(Boolean) : [];
const stopping = (j) => ({ paused: "正在暂停", shelved: "正在搁置", cancelled: "正在取消" })[j.stopRequested];
const phase = (s, k) =>
  k === "work" && s === "coding" ? "撰写中" : k === "work" && s === "ready" ? "等待撰写" : info[s][0];
function taskPhase(j) {
  if (j.mergeQueue && j.mainCheck?.problem && has(j.state,"release inbox")) return "等待 main";
  if (j.mergePosition && j.state==="release") return "等待合并";
  if (j.mergeQueue && j.state==="releasing") return "合并复测中";
  if (j.needsRecheck && j.state==="review") return "待复核";
  if (j.mergeQueue && j.state==="done" && j.deliveredSHA) return "已合并";
  if (j.mergeQueue && j.conflicts?.length && j.state==="coding") return "解决冲突中";
  if (j.dispatchPending && has(j.state,"inbox ready"))
    return (state.dispatching||[]).includes(j.id) ? "分派中" : "待分派";
  if (j.kind==="dev" && j.dependsOn && j.state==="packready") return "等待合入";
  if (j.kind==="dev" && !j.workflow?.test && has(j.state,"verify testing")) return j.state==="verify"?"等待核对":"核对中";
  if (j.batch && j.state === "review") return "联合验收";
  if (j.waitingReview && !j.mainWait) return state.reviewPrep?.automatic ? "待自动安装" : "待准备验收";
  if (j.mainWait) return j.dependsOn === j.mainWait ? "等待合入" : "等待更新";
  if (j.dependsOn && j.state === "inbox") return "等待前置";
  if (j.dependsOn && j.state === "staged") return "等待合入";
  if (j.carry && j.state === "inbox") return "等待迁移";
  if ((j.carry || j.plannedDependent) && j.state === "planning") return "迁移中";
  if (j.conflicts?.length && has(j.state, "ready coding")) return j.state === "ready" ? "待合并" : "合并中";
  return phase(j.state, j.kind);
}
const badge = (j) =>
  '<span class="badge ' +
  (j.stopRequested ? "amber" : info[j.state][2]) +
  '"><span class="dot"></span>' +
  (stopping(j) || (j.state === "waiting" && j.buildReview ? "待授权" : taskPhase(j))) +
  "</span>";
const btn = (action, label, style = "", symbol = "") =>
  '<button type="button" class="btn ' +
  style +
  '" data-do="' +
  action +
  '">' +
  (symbol ? icon(symbol, 15) : "") +
  label +
  "</button>";
const closeBtn =
  '<button class="iconbtn" data-do="close" aria-label="关闭">' +
  icon("close", 19) +
  "</button>";
const active = (s) =>
  has(s, "planning coding testing packaging installing rollingback releasing");
function releaseEvents(j) {
  const start = j.events.findLastIndex((e, i) => e.state === "release" && j.events[i-1]?.state !== "release");
  return start < 0 ? [] : j.events.slice(start);
}
function since(j) {
  const shipping = has(j.state, "release releasing");
  if (!active(j.state) && !shipping) return time(j.updated);
  const start = shipping && releaseEvents(j)[0]?.at || j.events.at(-1).at;
  const label = shipping ? (j.state === "release" ? "排队" : "发布") : "本步";
  return '<span data-start="' + esc(start) + '" data-label="' + label + '"></span>';
}
function duration(ms) {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
}
function releaseSummary(j) {
  const events = releaseEvents(j);
  const start = Date.parse(events[0]?.at);
  const review = Date.parse(events.find(e => e.state === "releasing")?.at);
  const push = Date.parse(events.find(e => e.state === "releasing" && e.msg.startsWith("发布复测 "))?.at);
  const end = Date.parse(events.find(e => e.state === "published")?.at);
  if (!(start <= review && review <= push && push <= end)) return "";
  return "发布用时 " + duration(end-start) + " · 排队 " + duration(review-start) +
    " · 复核 " + duration(push-review) + " · 推送 " + duration(end-push);
}
function updateTimers() {
  document.querySelectorAll("[data-start]").forEach((el) => {
    el.textContent = el.dataset.label + " " + duration(Date.now() - Date.parse(el.dataset.start));
  });
}
const time = (t) =>
  new Date(t).toLocaleString("zh-CN", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
const has = (v, ss) => ss.split(" ").includes(v);
const toastElement = $("toast");
function toast(msg) {
  let node = toastElement;
  clearTimeout(timer);
  (document.querySelector("dialog[open]") || document.body).append(node);
  node.textContent = msg;
  node.hidden = false;
  timer = setTimeout(() => (node.hidden = true), 3500);
}
async function sync(force = false) {
  try {
    let res = await fetch("/api/state", {
      headers: { "X-Nexus": "board" },
      cache: "no-store",
      signal: AbortSignal.timeout(6000),
    });
    if (!res.ok) throw Error("无法连接本地工作台");
    let body = await res.text();
    if (body === latest && online && !force) return;
    state = JSON.parse(body);
    latest = body;
    online = true;
    render();
  } catch (e) {
    online = false;
    $("alert").hidden = false;
    $("alert").textContent = "本地服务连接中断，正在重连。未提交的文字已保留。";
    $("signal").textContent = "已离线";
    $("signal").className = "signal off";
    $("submit").disabled = true;
    console.error(e);
  }
}
async function post(action, extra = {}, job = null, batch = null) {
  if (sending || !online) return false;
  sending = true;
  try {
    if (batch?.length) {
      toast("正在读取 " + batch.length + " 个附件…");
      extra.attachments = await batch.encode();
    }
    let r = await fetch("/api/change", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Nexus": state.csrf },
      body: JSON.stringify({
        action,
        ...extra,
        ...(job ? { id: job.id, rev: job.rev, batchKey: job.batch?.key } : {}),
      }),
    });
    let result = await r.json();
    if (!r.ok) throw Error(result.error || "请刷新后重试");
    await sync(true);
    return result;
  } catch (e) {
    await sync();
    if (action === "partialAccept" && $("partial-error")) {
      $("partial-error").textContent = e.message;
      $("partial-error").hidden = false;
    } else if (action === "purge" || action === "previewDelete") {
      const message = $("detailMessage");
      if (activeJob()?.id === job?.id && message) {
        $("confirm").replaceChildren();
        message.hidden = false;
        message.textContent = e.message;
        message.scrollIntoView({ block: "nearest" });
      } else toast(e.message);
    } else if (action==="switchProvider"||action==="switchModel"||action==="add") toast(e.message);
    else toast(explainFailure(e.message).title);
    return false;
  } finally {
    sending = false;
  }
}
function render() {
  const { settings, jobs, main, version, issue, free } = state;
  if (!projectFor(selected)) {
    changeProject("nexus");
    return;
  }
  renderProject();
  if ($("prefs").open) {
    renderDistribution();
    for (const row of $("prefs").querySelectorAll("[data-pool-row]")) updateProbeRow(row);
  }
  const a = jobs.filter((j) => has(j.state, "coding planning"));
  const working = jobs.filter(j => batchLead(j) && active(j.state));
  const paused = settings.pause;
  const note = [
    state.demo ? "独立演练环境 · 已禁用远端推送" : "",
    issue && "Nexus · " + explainFailure(issue).title,
    state.warning && "Nexus · " + state.warning,
    paused ? "调度已暂停。正在执行的环节会继续，新需求仍可提交。" : "",
    free <= 1.5 && state.buildHold ? state.buildHold : "",
  ]
    .filter(Boolean)
    .join("  ");
  $("alert").hidden = !note;
  $("alert").textContent = note;
  $("signal").innerHTML =
    '<span class="dot"></span>' +
    (paused ? "调度暂停" : issue ? "需检查" : "调度中") +
    ' <span class="mono">' +
    (working.length ? working.length + " 项运行" : "空闲") +
    "</span>";
  $("signal").title = "AI " + (a.length + (state.dispatching?.length || 0)) + "/" + settings.limit +
    " · 测试 " + working.filter(x => x.state === "testing").length + "/" + settings.testLimit +
    " · 打包 " + working.filter(x => x.state === "packaging").length + "/" + settings.packLimit;
  $("signal").className = "signal" + (paused || issue ? " off" : "");
  $("pause").innerHTML = icon(paused ? "play" : "pause", 18);
  $("pause").title = paused ? "恢复调度" : "暂停调度";
  $("pause").setAttribute("aria-label", $("pause").title);
  $("base").innerHTML =
    icon("git", 14) +
    " main <span>·</span> " +
    (state.syncing ? "同步中" : version ? "v" + esc(version) : "未连接") +
    icon("refresh", 12);
  $("base").disabled = Boolean(state.syncing);
  $("base").title = state.synced
    ? "上次核对 GitHub " + time(state.synced) + " · 点击同步"
    : "同步 main";
  $("submit").disabled = false;
  let lanes = "";
  for (let i = 0; i < Math.max(settings.limit, a.length); i++)
    lanes += lane("code", a[i]?esc(aiName(a[i].provider)):"AI " + (i + 1), a[i]);
  lanes += state.distribution?.busy ? '<div class="rule small">内测发布 · ' + esc(state.distribution.message) + '</div>' :
    buildLanes("test", "项目测试", "testing", settings.testLimit) +
    buildLanes("box", "项目打包", "packaging", settings.packLimit) +
    lane("git", "安装 / 发布", jobs.find(j => has(j.state, "installing rollingback releasing")));
  $("resources").innerHTML =
    '<div class="card"><div class="row"><h3>本机调度</h3><span class="spacer"></span>' +
    btn("settings", "设置", "flat", "sliders") +
    "</div>" +
    lanes +
    '<div class="rule small"><div class="row">Nexus 基线<span class="spacer"></span><code>main · ' +
    esc(main.slice(0, 8)) +
    '</code></div><div class="row">磁盘可用<span class="spacer"></span><code>' +
    free +
    ' GB</code></div></div></div><div class="card"><div class="row">' +
    icon("lock") +
    '<h3>当前项目</h3></div><p class="small rule">' + esc(currentProject().name) + ' · ' + kinds[currentProject().kind] +
      '</p>' + (currentProject().binding || currentProject().setup ?
        '<div class="actions">' + btn("notion","Notion 知识库","","folder") + '</div>' : "") + '</div>';
  renderJobs();
  if ($("detail").open) renderDetail();
}
function buildLanes(symbol, label, stage, limit) {
  const rows = state.jobs.filter(j => batchLead(j) && j.state === stage);
  const idle = !state.buildHold ? "空闲" : state.buildHold.includes("磁盘") ? "等空间" : "总数已满";
  return Array.from({length: Math.max(limit, rows.length)}, (_, i) =>
    lane(symbol, label + " " + (i + 1), rows[i], idle)).join("");
}
function lane(i, label, j, idle = "空闲") {
  return (
    '<div class="lane"><span class="box ' +
    (j ? "on" : "") +
    '">' +
    icon(i, 16) +
    "</span>" +
    label +
    (j
      ? '<button class="link" data-job="' +
        j.id +
        '">' +
        (j.batch ? j.batch.ids.length + " 项联合" : j.id) +
        " · " +
        (stopping(j) || taskPhase(j)) +
        "</button>"
      : '<span class="label">' +
        (state.settings.pause ? "暂停" : idle) +
        "</span>") +
    "</div>"
  );
}
function explainFailure(raw, job = {}) {
  const text = String(raw || "").trim();
  const match = (title, help = "") => ({title, help});
  const active = job.state === "error";
  if (state.providers?.some(p=>p.id!=="codex" && text.startsWith(p.name+" ")))
    return match(text, "检查「调度设置」里的连接，或在任务详情更换 AI 后继续。");
  if (/thread\/resume.*already has an active writer/i.test(text))
    return match("原 Codex 对话被占用", "补充已保存。点击「接续处理」，工作台会先尝试原对话。若仍被占用且上一轮已结束，将沿用历史和原工作目录继续。");
  if (/^Codex 原对话/.test(text))
    return match("正在等待原对话结束", "请等当前对话处理完再点「接续处理」。已保存的内容无需重新提交。");
  if (/no space left on device|disk (?:is )?full|ENOSPC/i.test(text))
    return match("本机可用空间不足", "请先腾出磁盘空间，再重试。");
  if (/resource deadlock avoided/i.test(text) && /git|mmap|index/i.test(text))
    return match("Git 暂时读不到项目文件", "如果项目在 iCloud，请在访达中选择「保留下载」。等整个项目下载完成后再重试。");
  const space = text.match(/^(.+?):(\d+): (new blank line at EOF|trailing whitespace)/m);
  if (space) {
    const where = space[1].split("/").pop() + " 第 " + space[2] + " 行";
    const eof = space[3].startsWith("new");
    return match(eof ? "提交前检查发现文件末尾有多余空行" : "提交前检查发现行尾有多余空白",
      where + "。请只清理多余的空白，保留原有改动，再继续提交。");
  }
  if (/operation not permitted|permission denied|EACCES/i.test(text))
    return match("当前操作缺少访问权限", "请让当前 AI 核对被拒绝的文件或命令，再决定是否需要授权。");
  if (/compile command failed due to signal (?:4|6|10|11)\b|fatal error encountered during compilation|swift-frontend.*(?:crash|abort)/i.test(text)) {
    const issue = job.repairInfo || job.buildFailure;
    const packaging = issue ? issue.stage === "packaging" : job.kind === "nexus" && job.passed > 0 && job.resume === "verify";
    const progress = packaging && job.passed ? job.passed + " 项自动测试已通过，本轮未生成可安装的测试版。" : "编译意外中止，具体原因还需排查。";
    let next = "";
    if (active && job.repairInfo)
      next = "建议把编译日志交给当前 AI，沿用当前分支返修后再测试和打包。";
    else if (active && job.resume === "verify")
      next = "「重试当前环节」只会用原代码复测，建议先检查编译日志。";
    else if (job.state === "archived" && packaging)
      next = "如需继续，请先恢复需求，再选择返修或复测。";
    return match(packaging ? "打包时编译器崩溃" : "编译器崩溃", progress + next);
  }
  if (/FAIL:/.test(text)) {
    const overlay = /FAIL: [^\n]*NotchOverlayStateTests\.swift/.test(text);
    return match(overlay ? "浮层显示与收起的自动测试未通过" : "有自动测试未通过",
      "请保留当前分支，让当前 AI 根据失败记录修复并复测。");
  }
  const swift = text.match(/([^/\s:]+\.swift):(\d+)(?::\d+)?: (?:fatal )?error:/i);
  if (swift) return match("Swift 代码编译未通过", swift[1] + " 第 " + swift[2] + " 行附近有编译错误，请让当前 AI 修复后复测。");
  if (/could not resolve host|failed to connect|connection (?:refused|reset)|failed to fetch|load failed|networkerror|timed out/i.test(text))
    return match("服务暂时无法连接", "请检查连接并刷新状态，先确认上次操作是否生效。");
  if (/authentication failed|not authenticated|login required|not logged in/i.test(text))
    return match("登录验证未通过", "请核对对应服务的登录状态，不要在需求中粘贴密码或密钥。");
  if (/not a git repository/i.test(text))
    return match("无法识别 Git 仓库", "请核对项目目录，并确认隐藏的 .git 文件已完整下载。");
  if (/^git 退出码|^fatal:/im.test(text))
    return match("Git 操作未完成", "请让当前 AI 检查仓库和当前分支，保留未提交的改动。");
  if (/[\u4e00-\u9fff]/.test(text) && !/退出码|[a-z]{3,} [a-z]{3,}|error:|traceback/i.test(text) && !text.includes("\n"))
    return match(text);
  return match("当前操作未完成，原因待排查", "请让当前 AI 查看原始日志，确认失败原因后再继续。");
}

function repairing(j) {
  return !!j.diagnostic && j.fixes > 0 && (j.state === "ready" || j.state === "coding") && !j.stopRequested;
}

function repairStatus(j) {
  if (j.manualRepair) return j.state === "coding" ? aiName(j.provider)+" 正在返修" : "等待 "+aiName(j.provider)+" 返修";
  return j.state === "coding" ? "正在自动返修" : "等待自动返修";
}

function failureNotice(raw, j = {}) {
  const {title, help} = explainFailure(raw, j);
  const fixing = repairing(j);
  const count = j.repairInfo?.count || 0;
  const repeat = count > 1 ? "同一份代码已在" + (j.repairInfo.stage === "packaging" ? "打包" : "测试") +
    "环节" + (j.repairInfo.kind === "crash" ? "触发 " + count + " 次编译器崩溃。" : "失败 " + count + " 次。") : "";
  const advice = fixing ? repairStatus(j) + "，无需手动重试。" : repeat + help;
  const details = title === raw ? "" :
    "<details><summary>" + (j.repairInfo || fixing ? "查看诊断日志" : "查看原始日志") + "</summary><pre>" + esc(raw) + "</pre></details>";
  return '<div class="notice failure ' + (fixing ? "amber" : "error") + '"><strong>' +
    esc(title) + "</strong>" + (advice ? "<p>" + esc(advice) + "</p>" : "") + details + "</div>";
}

function eventText(event) {
  const prefix = "需要处理 · ";
  if (event.state === "error" && event.msg.startsWith(prefix))
    return prefix + explainFailure(event.msg.slice(prefix.length)).title;
  return event.msg;
}

function detailStatus(j) {
  if (j.state === "error") return "当前环节已停止";
  if (j.state === "archived" && j.error) return "需求已归档，以下是归档前的执行结果。";
  if (repairing(j)) return repairStatus(j);
  return reason(j).slice(0, 180);
}

function testStatus(j) {
  const p = j.testProgress;
  if (p.phase === "compile") {
    return "正在编译测试程序" + (p.total ? " · Swift " + p.current + "/" + p.total + " 步" : "");
  }
  const replay = j.state === "releasing";
  const count = p.current + (replay && j.passed && p.current <= j.passed ? "/" + j.passed : "");
  return (p.cached ? "已复用编译结果 · " : "") + (replay ? "全量复测" : "自动测试") +
    (p.current ? "已通过 " + count + " 项" : "运行中");
}
function devProgress(j) {
  if (j.kind!=="dev" || !j.workflow || j.stopRequested) return "";
  const o=j.workflow, s=j.state;
  if(j.mergeQueue) {
    const check=j.mainCheck;
    if(check?.problem && has(s,"inbox review release")) return (s==="release"?"已验收，":"")+check.problem;
    if(s==="release") return "已验收，等待合并本地 main"+(j.mergePosition?" · 队列第 "+j.mergePosition+" 位":"")+
      (state.settings.pause?" · 调度已暂停":"");
    if(s==="releasing") return j.committing?"正在合并本地 main":"正在复测工作台并核对本地 main";
    if(s==="review" && j.error) return "合并暂停 · "+j.error.slice(0,150);
    if(s==="review" && check?.stale) return "本地 main 已更新 · "+(check.files?.length?
       check.files.length+" 个文件有冲突":"可更新基线并复测");
    if(s==="review" && j.needsRecheck) return "新提交已复测，需重新验收";
    if(has(s,"verify testing") && j.carryApproval) return "原补丁未变，复测通过后继续排队合并";
    if(j.conflicts?.length && has(s,"ready coding")) return aiName(j.provider)+" 将处理 "+j.conflicts.length+" 个文件的冲突，完成后重新验收";
  }
  if(j.gathering) return "等并行需求一起验收，最多等 20 秒";
  if(s==="packready" && j.dependsOn) return "等待 "+j.dependsOn+" 合入 main，随后更新并复测";
  if(s==="verify") return o.test?"等待自动测试":"等待核对 Git 提交";
  if(s==="testing") return j.batch&&!j.sha?"正在合并各需求的独立改动":o.test?"正在运行项目测试":"正在核对验收提交";
  if(s==="packready" || s==="packaging") return s==="packready"?"等待打包":"正在独立副本中打包";
  if(s==="staged" || s==="installing") return s==="staged"?"等待安装":"正在复制到项目独立安装目录";
  if(s==="review") return j.error?"发布未完成，请查看原因": [
    j.batch?j.batch.ids.length+" 项联合验收":"",o.test&&j.passed?"自动测试通过":"",j.artifact?"已打包":"",
    j.installedPath?"已独立安装":"",j.number?"v"+j.number:"","等待你验收"].filter(Boolean).join(" · ");
  if(s==="release" || s==="releasing") return (s==="release"?"等待推送":"正在复核并推送")+" · "+j.destination+" / main";
  if(s==="done") return j.deliveryResult || "";
  return "";
}
function reason(j) {
  const flow=devProgress(j);
  if (flow) return flow;
  if (j.waitingReview && !j.mainWait) {
    const hold = state.reviewPrep?.hold;
    return j.passed + " 项测试通过 · " + (hold || (state.reviewPrep?.automatic ? "即将自动打包安装" :
      reviewGroup(j) ? "可以单独验收" : "正在核对测试记录"));
  }
  if (j.reviewPin && j.state === "packready" && state.warning) return "请先同步 main，再继续准备验收";
  if (j.kind === "nexus" && j.state === "review" && !state.demo && !reviewSource(j)) {
    if (j.stopRequested) return "正在停止当前环节";
    if (j.base !== state.main) return "main 已更新，需核对测试版本";
    return "请核对本机安装版和测试记录";
  }
  if (j.batch && j.state === "review") return j.passed + " 项测试通过 · " +
    (state.installed?.sha === j.sha ? "本机已安装，可一次验收 " + j.batch.ids.length + " 项需求" : "请核对安装版本");
  if (j.state === "waiting" && j.buildReview && !j.stopRequested)
    return j.buildReview.files.length + " 个构建文件需要在本机确认";
  if (repairing(j)) return repairStatus(j) + " · " + explainFailure(j.diagnostic, j).title;
  if (j.stopRequested) return "正在停止当前环节，收尾后释放执行位。";
  if (j.state === "cancelled") return "已退出调度，历史记录和已有产物保留。";
  if (j.canRecoverMerge) return "旧提交已保留，可继续合并并复测";
  if (j.mainWait && j.mainWait !== j.dependsOn)
    return "等 " + j.mainWait + " 处理完，再把本轮改动迁移到最新 main";
  if (j.dependsOn && has(j.state, "inbox packready staged")) {
    const parent = state.jobs.find(x => x.id === j.dependsOn);
    if (parent?.state === "published") return "前置需求已发布，正在准备迁移并复测";
    if (!parent) return "前置需求已移除，可改为独立处理";
    if (has(parent.state, "paused shelved cancelled archived error waiting"))
      return j.dependsOn + " " + phase(parent.state, parent.kind) + "，暂缓后续合并";
    if (j.state === "packready" && state.reviewPrep?.automatic)
      return j.passed + " 项测试通过 · 依赖 " + j.dependsOn + "，合入 main 后自动准备验收";
    if (j.state === "packready") return j.passed + " 项测试已通过，等 " + j.dependsOn + " 合入后再打包";
    return j.state === "staged" ? "已通过构建，等待 " + j.dependsOn + " 合入 main 后核对" :
      "依赖 " + j.dependsOn + "，将沿用其提交继续开发";
  }
  if (j.carry && has(j.state, "inbox planning")) return "保留原提交，正在准备三方合并";
  if (j.conflicts?.length && has(j.state, "ready coding"))
    return (j.state === "ready" ? "等待 "+aiName(j.provider)+" 合并" : aiName(j.provider)+" 正在合并") + " · " + j.conflicts.length + " 个冲突文件";
  if (has(j.state, "paused shelved") && info[j.resume]) {
    const next = j.kind === "nexus" && j.resume === "review" && !state.demo && state.installed?.sha !== j.sha
      ? "重新排队安装并验收" : phase(j.resume, j.kind);
    return (j.state === "shelved" ? "已移出当前队列" : "保留在「需处理」") + " · 恢复后进入「" + next + "」";
  }
  if (j.kind !== "nexus" && j.state === "review") return j.summary || j.events.at(-1).msg;
  if (state.settings.pause && has(j.state, "inbox ready verify packready staged rollback"))
    return "调度已暂停";
  if (j.dispatchPending && has(j.state,"inbox ready"))
    return (state.dispatching||[]).includes(j.id) ? "调度 AI 正在决定执行 AI" : "等待调度 AI 分派执行 AI";
  if (has(j.state,"inbox ready") && state.settings.providerLimits?.[j.provider||"codex"] &&
      state.jobs.filter(x=>(x.provider||"codex")===(j.provider||"codex") && has(x.state,"planning coding")).length>=state.settings.providerLimits[j.provider||"codex"])
    return aiName(j.provider)+" 已达并行上限，等待空位";
  if (j.kind === "nexus" && j.state === "inbox" && state.syncing) return "正在核对 GitHub main";
  if (
    j.state === "ready" && !j.dependsOn && !j.touches?.length &&
    state.jobs.some(
      (x) =>
        x.project === j.project && x.area === j.area && has(x.state, "coding verify testing packready packaging"),
    )
  )
    return "同一模块正在开发或验证，完成后继续";
  if (has(j.state, "testing releasing") && j.testProgress) return testStatus(j);
  if (has(j.state, "verify packready")) {
    if (state.distribution?.busy) return "等待内测发布完成";
    const pack = j.state === "packready";
    const busy = state.jobs.filter(x => batchLead(x) && x.state === (pack ? "packaging" : "testing"));
    const limit = (pack ? state.settings.packLimit : state.settings.testLimit) ?? 1;
    const step = pack ? "打包" : "测试";
    const prefix = pack ? j.passed + " 项测试通过 · " : "";
    if (busy.length >= limit) {
      if (busy.length === 1) return prefix + "等待 " + busy[0].id + " " + step + "完成";
      return prefix + step + "中 " + busy.length + "/" + limit + " · " +
        busy.map(x => x.id).join("、") + (busy.length === limit ? " 任一完成后继续" : "，等待空位");
    }
    return prefix + (state.buildHold || (state.syncing ? "正在核对 GitHub main" : "等待" + step));
  }
  if (j.state === "staged") {
    if (j.base !== state.main) return "main 已更新，等待核对最新版本";
    const shipping = state.jobs.find(x => has(x.state, "release releasing"));
    if (shipping) return "等待 " + shipping.id + " 发布完成后核对 main";
    const prior = state.jobs.find((x) => x.kind === "nexus" && x.state === "review");
    return (j.reused?.length ? "已复用" + j.reused.join("、") + " · " : "") +
      (prior ? "等待 " + prior.id + " 验收完成" : "已签名，正在等待安装");
  }
  if (j.state === "review")
    return (
      j.passed +
      " 项测试通过 · " +
      (state.demo ? "演练包已生成" : "本机 Nexus 已更新并启动")
    );
  if (j.state === "release") {
    if (j.mergePosition && j.kind==="nexus" && j.mergePosition>1)
      return "已验收，合并队列第 "+j.mergePosition+" 位 · 待复测 v"+j.number;
    if (state.settings.pause) return "恢复调度后复测并合并 main · v" + j.number;
    const busy = state.jobs.find(x => has(x.state, "releasing installing rollingback"));
    if (busy) return "等待 " + busy.id + " " + ({releasing:"发布", installing:"安装", rollingback:"回退"})[busy.state] + "完成";
    if (state.syncing) return "正在核对 GitHub main，随后复测";
    return "已验收，等待复测并合并 main · v" + j.number+(j.mergePosition?" · 队列第 "+j.mergePosition+" 位":"");
  }
  if (j.state === "accepted" && j.releaseSHA && j.releaseSHA === state.main)
    return "main 已指向发布提交，请复核版本标签";
  if (j.state === "accepted" && j.base !== state.main)
    return "main 已变更，需要基于最新版本重新验收";
  return j.error ? explainFailure(j.error, j).title : j.question || eventText(j.events.at(-1));
}
// Keep the scheduling queue independent of the acceptance view.
const queueGroups = [
  ["pending", "待处理"],
  ["active", "进行中"],
  ["attention", "需处理"],
  ["review", "功能验收"],
];
const jobTabs = [
  ...queueGroups.slice().reverse(), ["all", "队列"],
  ["done", "已完成"], ["shelved", "已搁置"], ["cancelled", "已取消"],
];
function reviewGroup(j) {
  return j.waitingReview && !state.reviewPrep?.automatic &&
    state.reviewPrep?.groups.find(group => group.some(pin => pin.id === j.id));
}
function jobGroup(j) {
  if (reviewGroup(j)) return "review";
  if (j.state === "accepted" && j.error) return "attention";
  const group = info[j.state][1];
  return group;
}
function orderJobs(a, b) {
  const group = jobGroup(a);
  const priority = Number(!!b.priority) - Number(!!a.priority);
  const age = group === "pending" ? Date.parse(a.created) - Date.parse(b.created)
    : Date.parse(b.updated) - Date.parse(a.updated);
  return (group === "review" && Number(b.state === "review") - Number(a.state === "review")) ||
    (group !== "done" && priority) || age || a.id.localeCompare(b.id);
}
function reviewSource(j) {
  if (j.kind !== "nexus" || state.demo || j.state !== "review" || !j.sha ||
      j.base !== state.main || j.sha !== state.installed?.sha || j.stopRequested || j.committing ||
      (j.checksum && j.checksum !== state.installed?.hash) || (j.testedSHA && j.testedSHA !== j.sha)) return null;
  if (!j.batch) return j;
  const rows = batchJobs(j);
  return rows.length === j.batch.ids.length &&
    rows.every(x => x.sha === j.sha && x.state === j.state && x.checksum === j.checksum &&
      !x.stopRequested && !x.committing && (!x.testedSHA || x.testedSHA === x.sha) &&
      (!x.base || x.base === state.main)) ? rows[0] : null;
}
function evidenceLine(j) {
  const tests = j.passed > 0 ? '<strong>' + icon("check", 17) + esc(j.passed) + ' 项测试通过</strong>'
    : '<small>暂无测试记录</small>';
  return '<div class="review-facts">' + tests + '<span>' + icon("tick", 14) + '签名已核验</span><span>' +
    icon("tick", 14) + '本机已安装</span></div>';
}
function reviewCard(j) {
  const shots = j.reviewShots || [];
  const title = j.batch ? batchJobs(j).map(x => '<span class="batch-line"><small>' +
    esc(x.id) + '</small>' + esc(x.title) + '</span>').join("") : esc(j.title);
  const photos = shots.slice(0,2).map((shot,i) => {
    const caption = esc(shot.name.replace(/\.(png|jpe?g)$/i, ""));
    const url = "/api/attachment/" + esc(j.id) + "/" + esc(shot.id);
    return '<button type="button" class="review-thumb" title="' + caption + '" data-preview="' + url +
      '" aria-label="放大验收截图 · ' + caption + '"><img src="' + url + '" alt="' + caption +
      '"><span>' + caption + (i === 1 && shots.length > 2 ? " · 共 " + shots.length + " 张" : "") +
      icon("search",13) + '</span></button>';
  }).join("");
  return '<article class="job acceptance-card"><div class="row"><span class="mono">' +
    (j.batch ? j.batch.ids.length + " 项需求" : esc(j.id)) + '</span>' + badge(j) +
    '<span class="small">' + esc(allProjects ? projectFor(j.project).name : j.area) +
    '</span><span class="spacer"></span><small>' + time(j.updated) + '</small></div>' +
    '<h3>' + title + '</h3>' + evidenceLine(j) + dependencyNotice(j.batch ? batchJobs(j) : [j]) +
    ((j.batch ? batchJobs(j) : [j]).some(x=>x.runtimeKind&&!x.runtimeVerified) ?
      '<p class="review-dependency">待核对真实数据</p>' : '') +
    (photos ? '<div class="review-thumbs" aria-label="本机验收截图">' + photos + '</div>' : '') +
    '<div class="review-foot"><span class="small">' +
    (shots.length ? shots.length + " 张验收截图 · 点击放大" : "本轮暂无验收截图，可打开本机应用查看") +
    '</span><button type="button" class="btn primary" data-job="' + esc(j.id) + '" aria-label="查看并验收 ' +
    esc(j.batch?.ids.join("、") || j.id) + '">查看并验收' + icon("right",15) + '</button></div></article>';
}
function dependencyNotice(rows) {
  const ids = new Set(rows.map(x => x.id));
  const waiting = state.jobs.filter(x => x.kind === "nexus" && ids.has(x.dependsOn) && !ids.has(x.id) &&
    !has(x.state, "published cancelled archived"));
  return waiting.map(x => {
    const source = rows.find(y => y.id === x.dependsOn);
    const pinned = source.sha && (x.dependencyBase || x.base) === source.sha;
    const next = state.reviewPrep?.automatic ? "合入 main 后自动准备验收。" : "合入 main 后再验收。";
    return '<p class="review-dependency" role="note">' + esc(x.id + " 依赖 " + x.dependsOn + "，" +
      (pinned ? "已基于该提交开发。" : "") + "等 " + x.dependsOn + " " + next) + '</p>';
  }).join("");
}
function partialDecision(snapshot, returns) {
  const {job, rows, main, number} = snapshot;
  const keep = rows.filter(x => !(x.id in returns)), back = rows.filter(x => x.id in returns);
  const ids = items => items.map(x => x.id).join("、");
  const blocked = keep.find(x => x.dependsOn && state.jobs.find(j => j.id === x.dependsOn)?.state !== "published");
  const overlap = keep.find(x => back.some(y => y.files?.some(f => x.files?.includes(f))));
  const shared = overlap && back.find(y => y.files?.some(f => overlap.files.includes(f)));
  const recheck = keep.some(x=>x.runtimeKind);
  const problem = blocked ? blocked.id + " 依赖 " + blocked.dependsOn + "，前置需求尚未合入，不能单独通过。" :
    !back.length ? "请选择需要打回的需求。" : !keep.length ? "至少保留一项通过的需求。" :
    back.some(x => !returns[x.id].trim()) ? "请填写每项打回原因。" : "";
  const caution = shared ? overlap.id + " 和 " + shared.id + " 改了同一文件，请确认可以分开使用。若有冲突会停止合并。" : "";
  const notice = recheck ? "移除打回项后，工作台会重新测试、打包并安装保留项。请在新版本上实测并再次验收，本次操作不会发布。" :
    "通过项一起复测，成功后合入 GitHub main 并创建 v" + number + "。不重新打包，本机仍保留含打回项的测试版。";
  const submit = recheck ? "保留 " + keep.length + " 项并重新安装" : "通过 " + keep.length + " 项并合并 main";
  return {keep, back, problem, caution, notice, submit, recheck, payload:{
    main, members:rows.map(x => [x.id, x.rev, x.batchSource.sha]), returns,
    confirm:(recheck ? "重新实测 " + job.sha + " · 保留 " : "合并 main " + job.sha + " v" + number + " · 通过 ") +
      ids(keep) + " · 打回 " + ids(back),
  }};
}
function partialMarkup(snapshot) {
  const {rows} = snapshot;
  return '<div class="partial-head"><h2 id="partial-title">部分验收</h2><span class="small">' +
    rows.length + ' 项需求</span></div><div class="partial-items">' +
    rows.map((x,i) => '<div class="partial-item"><div class="partial-row"><span class="mono">' + esc(x.id) +
      '</span><strong>' + esc(x.title) + '</strong><div class="partial-choice">' +
      ['保留','打回'].map((label,k) => '<label><input type="radio" name="pick-' + i + '" value="' + k +
        '" aria-label="' + esc(x.id + ' ' + label) + '"' + (k ? '' : ' checked') + '><span>' + label +
        '</span></label>').join('') + '</div></div><textarea rows="2" maxlength="8000" hidden aria-label="' +
      esc(x.id + ' 打回原因') + '" placeholder="写下需要修改的地方，仅反馈给这项需求"></textarea></div>').join("") +
    '</div><div class="partial-foot">' + dependencyNotice(rows) +
    '<p class="review-dependency" id="partial-hint" role="status" hidden></p>' +
    '<p id="partial-error" role="alert" hidden></p><div id="partial-summary" aria-live="polite"></div>' +
    '<p class="small" id="partial-notice">' + esc(partialDecision(snapshot,{}).notice) + '</p><div class="actions">' +
    '<button type="button" class="btn" id="partial-cancel">取消</button>' +
    '<button type="button" class="btn primary" id="partial-submit" disabled>确认选择</button></div></div>';
}
function openPartial(job) {
  const rows = batchJobs(job);
  if (!reviewSource(job) || rows.length < 2 || !state.nextVersion || rows.some(x => !x.batchSource?.sha))
    return toast("验收记录已变化，请刷新后核对");
  if ($("feedback")?.value.trim()) return toast("有未提交的反馈，请先保留或清空");
  // Keep the exact list shown on opening, even when a polling refresh replaces state.
  const snapshot = {job, rows, main:state.main, number:state.nextVersion};
  const panel = document.createElement("dialog");
  panel.id = "partial";
  panel.setAttribute("aria-labelledby", "partial-title");
  panel.innerHTML = partialMarkup(snapshot);
  document.body.append(panel);
  const items = [...panel.querySelectorAll(".partial-item")];
  const submit = $("partial-submit"), cancel = $("partial-cancel"), hint = $("partial-hint");
  let pending = false;
  function refresh() {
    const returns = {};
    items.forEach((item, i) => {
      const field = item.querySelector("textarea");
      field.hidden = item.querySelector(":checked").value === "0";
      if (!field.hidden) returns[rows[i].id] = field.value.trim();
    });
    const choice = partialDecision(snapshot, returns);
    const {keep, back, problem, caution} = choice;
    hint.textContent = problem || caution;
    hint.hidden = !hint.textContent;
    $("partial-notice").textContent = choice.notice;
    $("partial-summary").innerHTML = '<strong>保留 ' + keep.length + ' 项</strong><span>打回 ' + back.length +
      ' 项' + (back.length ? ' · ' + back.map(x=>esc(x.id)).join("、") : '') + '</span>';
    submit.disabled = pending || !!problem;
    submit.textContent = pending ? "正在核对提交…" : choice.submit;
    return choice;
  }
  panel.addEventListener("input", refresh);
  panel.addEventListener("cancel", e => { if (pending) e.preventDefault(); });
  panel.addEventListener("close", () => panel.remove(), {once:true});
  cancel.onclick = () => panel.close();
  submit.onclick = async () => {
    if (pending || sending) return;
    const {payload, problem} = refresh();
    if (problem) return;
    pending = true;
    $("partial-error").hidden = true;
    for (const field of panel.querySelectorAll("input,textarea,button")) field.disabled = true;
    submit.textContent = "正在核对提交…";
    const result = await post("partialAccept", payload, job);
    if (result) {
      panel.close();
      const kept = result.retained || result.approved;
      current = kept[0];
      renderDetail(true);
      $("detail").scrollTop = 0;
      toast(kept.length + (result.retained ? " 项将重新安装并等待实测，" : " 项已排队复测，") + result.rejected.length + " 项已打回");
    } else {
      pending = false;
      for (const field of panel.querySelectorAll("input,textarea,button")) field.disabled = false;
      refresh();
    }
  };
  refresh();
  panel.showModal();
}
function prepareCard(pins, detail=false) {
  const rows = pins.map(pin => state.jobs.find(x => x.id === pin.id));
  const hold = state.reviewPrep.hold;
  const pending = state.jobs.filter(x => x.kind === "nexus" && has(x.state, "coding verify testing") && batchLead(x));
  const multiple = rows.length > 1;
  const hint = multiple ? "基于最新 main 联合测试，只打包一次。" :
    rows[0].base === state.main ? "提交未变时沿用本轮测试结果。" : "先更新到最新 main，按变更复测。";
  const button = '<button type="button" class="btn' + (multiple ? '' : ' primary') + '" data-do="prepareReview" data-pins="' +
    esc(JSON.stringify({members:pins,main:state.main,single:!multiple})) + '">' + icon("box",16) +
    (multiple ? "一起打包并安装" : "单独验收 · 打包并安装") + '</button>';
  return '<section class="review-plan' + (detail ? ' inline' : ' card') + '">' +
    (detail ? "" : '<div class="row"><h3>' + rows.length + ' 项需求已通过测试</h3><span class="spacer"></span>' +
      '<span class="small">' + (hold ? '待准备验收' : '可单独验收') + '</span></div>') +
    '<div class="plan-members">' + rows.map((x,i) => '<div class="plan-entry">' +
      '<button type="button" class="plan-member" data-job="' + esc(x.id) + '">' +
      '<span class="mono">' + esc(x.id) + '</span><span>' + esc(x.title) + '</span>' +
      '<strong>' + icon("tick",14) + esc(x.passed) + ' 项测试通过</strong>' + icon("chevron",14) + '</button>' +
      (multiple && !hold ? '<button type="button" class="btn primary" data-do="prepareSingle" aria-label="单独验收 ' +
        esc(x.id) + '" data-pins="' + esc(JSON.stringify({members:[pins[i]],main:state.main,single:true})) +
        '">单独验收</button>' : "") + '</div>').join("") +
    '</div>' + dependencyNotice(rows) + (pending.length && !hold ? '<p class="small">' + pending.map(x=>esc(x.id)).join("、") +
       ' 还在开发或测试，本次不包含。</p>' : "") +
    '<div class="plan-actions"><span class="small">' +
      esc(hold || hint + " 安装时会重启 Nexus。") + '</span>' + (hold ? "" : button) + '</div></section>';
}
function reviewUpcoming(groups) {
  const next = [...groups.active, ...groups.pending].filter(j => j.kind === "nexus" &&
    has(j.state, "verify testing packready packaging staged installing release releasing") && !j.stopRequested);
  const status = "暂无待验收功能";
  if (!next.length) {
    const waiting = groups.attention.length;
    const target = waiting ? "attention" : groups.all.length ? "all" : groups.done.length ? "done" : "";
    return '<div class="empty review-empty">' + icon("check",30) + '<h3>' + status + '</h3>' +
      (target ? '<button class="btn flat" data-tab="' + target + '">' + (waiting ? "查看 " + waiting +
      " 条需处理的需求" : target === "all" ? "查看队列" : "查看已完成") + '</button>' :
      btn("focus","提需求","flat","plus")) + '</div>';
  }
  return '<div class="review-upcoming"><h3>' + status + '</h3>' +
    next.map(j => {
      const passed = has(j.state, "packready packaging staged installing") && j.passed && (!j.testedSHA || j.testedSHA === j.sha);
      const detail = j.state === "packaging" ? "正在构建本机测试版" : reason(j);
      const prefix = j.passed + " 项测试通过 · ";
      return '<button class="job preparing" data-job="' + esc(j.id) + '"><div class="row">' +
        '<span class="mono">' + esc(j.batch?.ids.join("、") || j.id) + '</span>' + badge(j) +
        '<span class="spacer"></span><small>' + since(j) + '</small></div><h3>' +
        esc(j.batch ? batchJobs(j).map(x=>x.title).join(" · ") : j.title) + '</h3>' +
        (passed ? '<strong class="passed-tests">' + icon("check",16) + esc(j.passed) + ' 项测试通过</strong>' : "") +
        '<small class="live-status">' + esc(passed && detail.startsWith(prefix) ? detail.slice(prefix.length) : detail) + '</small></button>';
    }).join("") + '</div>';
}
function renderJobs() {
  const q = $("search").value.trim().toLowerCase();
  $("scope").setAttribute("aria-pressed", allProjects);
  $("scope").textContent = allProjects ? "返回本项目" : "全部项目";
  const groups = {archived: []};
  for (const [key] of jobTabs) if (key !== "all") groups[key] = [];
  for (const j of state.jobs) {
    if (!allProjects && j.project !== selected) continue;
    if (!batchLead(j) && !has(j.state,"published done")) continue;
    if (q && ![j.id, j.title, projectFor(j.project).name, j.request, j.area, ...j.feedback,
      ...(has(j.state,"published done") ? [] : batchJobs(j).flatMap(x => [x.id, x.title, x.request, x.area, ...x.feedback,
        ...(x.attachments || []).map(file => file.name)])),
      ...(j.attachments || []).map(file => file.name)].join(" ").toLowerCase().includes(q)) continue;
    groups[jobGroup(j)].push(j);
  }
  const empty = !q && tab === "all" && !Object.values(groups).some(list => list.length);
  groups.all = queueGroups.flatMap(([key]) => tab === "all" ? groups[key].sort(orderJobs) : groups[key]);
  const [bucket, step] = tab.split("/");
  const steps = new Map();
  if (has(bucket, "all pending active")) {
    const source = bucket === "active" ? groups.active : groups.pending;
    for (const j of source) {
      const name = taskPhase(j);
      if (!steps.has(name)) steps.set(name, []);
      steps.get(name).push(j);
    }
    if (step && !steps.has(step)) steps.set(step, []);
  }
  const parent = bucket === "active" ? "active" : "pending";
  $("filters").innerHTML = jobTabs
    .map(([k, v]) => {
      const n = groups[k].length;
      return (
        '<button data-tab="' +
        k +
        '" class="' +
        (bucket === k ? "active" : "") +
        '" aria-pressed="' +
        (bucket === k) +
        '">' +
        (k === "review" && !allProjects && selected !== "nexus" ? "待验收" : v) +
        '<b class="' +
        (n ? "" : "zero") +
        '">' +
        n +
        "</b></button>"
      );
    })
    .join("") + (steps.size ? '<div class="phase-counts">' +
      [...steps].map(([name, list]) => '<button data-tab="' +
        parent + "/" + esc(name) +
        '" aria-pressed="' + (name === step) + '">' + esc(name) + '<b>' +
        list.length + '</b></button>').join("") + '</div>' : "");
  $("archives").classList.toggle("selected", tab === "archived");
  const visible = tab === "all" ? groups.all : (step ? steps.get(step) : groups[tab]).sort(orderJobs);
  // A search can match one member. Always disclose every member before starting a build.
  const plans = new Set();
  const cleared = tab === "all" && !empty && !q;
  const showDone = tab === "all" && groups.done.length > 0;
  if (tab === "review" && !q && !visible.length && (selected === "nexus" || allProjects)) {
    $("jobs").innerHTML = reviewUpcoming(groups);
    updateTimers();
    return;
  }
  $("jobs").innerHTML =
    (tab === "archived"
      ? '<div class="row"><h3>已归档</h3><span class="spacer"></span>' +
        btn("back", "返回队列", "flat") +
        "</div>"
      : "") +
    (visible.length
      ? visible
          .map(
            (j) => {
              const group = reviewGroup(j);
              if (group) {
                if (tab !== "review") return prepareCard(group.filter(pin => pin.id === j.id));
                if (plans.has(group)) return "";
                plans.add(group);
                return prepareCard(group);
              }
              return tab === "review" && reviewSource(j) ? reviewCard(j) :
              '<button class="job" data-job="' +
              j.id +
              '"><div class="row"><span class="mono">' +
              (j.batch && !has(j.state,"published done") ? j.batch.ids.length + " 项需求" : j.id) +
              "</span>" +
              badge(j) +
              (j.kind!=="manual" && !j.batch ? '<span class="ai-tag" title="执行 AI · '+esc(aiName(j.provider))+(j.model?" · "+esc(j.model):"")+'">'+
                (j.dispatchPending && has(j.state,"inbox ready") ? "待调度" : esc(aiName(j.provider)))+'</span>' : "") +
              (j.attachments?.length ? '<span class="attachment-count" title="附件">' + icon("clip",13) + j.attachments.length + '</span>' : "") +
              (j.priority
                ? '<span class="priority">' + icon("flag", 14) + "</span>"
                : "") +
              '<span class="small wide">' +
              esc(j.batch && !has(j.state,"published done") ? j.batch.partial ? "部分验收" : "同一测试版" : j.area) +
              '</span><span class="spacer"></span><span class="small">' +
              since(j) +
              "</span>" +
              icon("chevron", 15) +
              "</div>" + (allProjects ? '<div class="project-name">' + esc(projectFor(j.project).name) + '</div>' : "") + "<h3>" +
              (j.batch && !has(j.state,"published done") ? batchJobs(j).map(x => '<span class="batch-line"><small>' +
                esc(x.id) + '</small>' + esc(x.title) + '</span>').join("") : esc(j.title)) +
              "</h3><small" + (has(j.state, "release releasing testing") ? ' class="live-status"' : "") + ">" +
              esc(reason(j)) +
              "</small></button>";
            }
          )
          .join("")
      : '<div class="empty"><svg viewBox="0 0 70 56" width="70" height="56" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"><path d="M8 33 18 12h34l10 21v13H8z" fill="var(--mint)"/><path d="M20 34V6h30v28" fill="var(--paper)"/><path d="M26 14h18m-18 6h13M8 32h17l4 6h12l4-6h17v15H8z" fill="var(--mint)"/></svg><h3>' +
        (empty ? "还没有需求" : cleared ? "队列已清空" : q ? "没有匹配的需求" : "这里暂时没有任务") +
        "</h3><p>" +
        (empty
          ? "写下第一条需求，开始跟进当前项目。"
          : showDone ? (q ? "「已完成」中有匹配的需求。" : "已完成的需求保留在「已完成」中。")
          : cleared ? "当前没有需要跟进的需求。" : "换个筛选条件试试。") +
        "</p>" +
        (showDone ? '<button class="btn flat" data-tab="done">查看已完成</button>'
          : empty || cleared ? btn("focus", empty ? "写第一条需求" : "写新需求", "flat", "plus")
          : btn("back", q ? "清除搜索并返回队列" : "返回队列", "flat")) +
        "</div>");
  updateTimers();
}
function historyDiff(text) {
  const lines = String(text || "").split("\n");
  return '<pre class="history-diff">' + lines.map(line => {
    let cls = "";
    if (line.startsWith("+") && !line.startsWith("+++")) cls = "add";
    else if (line.startsWith("-") && !line.startsWith("---")) cls = "del";
    else if (line.startsWith("@@")) cls = "hunk";
    return cls ? '<span class="' + cls + '">' + esc(line) + "</span>" : esc(line);
  }).join("\n") + "</pre>";
}
function historyVersionButtons(item) {
  if (!item || !item.source || !item.sha) return "";
  const label = (item.short || item.sha.slice(0, 8)) + " · " + (item.subject || item.title || "");
  const attrs = ' data-source="' + esc(item.source) + '" data-sha="' + esc(item.sha) + '" data-label="' + esc(label) + '"';
  return '<button type="button" class="btn flat" data-hist="from"' + attrs + ">选为版本 A</button>" +
    '<button type="button" class="btn flat" data-hist="to"' + attrs + ">选为版本 B</button>";
}
function historyFileHTML(file) {
  if (!file) return "";
  if (file.loading) return '<section class="history-panel"><h3>历史文件</h3><p class="small">正在读取历史文件…</p></section>';
  if (file.error) return '<section class="history-panel"><h3>历史文件</h3><div class="notice error">' + esc(file.error) + "</div></section>";
  const d = file.data || {};
  const meta = '<div class="small history-meta"><code>' + esc(d.path || "") + "</code> · " + esc(d.source || "") +
    " @ " + esc((d.sha || "").slice(0, 8)) + (d.size ? " · " + esc(d.size) + " 字节" : "") + "</div>";
  const body = !d.exists ? '<p class="small">' + esc(d.message || "该提交中不存在此文件") + "</p>" :
    d.binary || d.truncated ? '<p class="small">' + esc(d.message || "") + "</p>" :
    d.content ? '<pre class="history-file-view">' + esc(d.content) + "</pre>" : '<p class="small">（空文件）</p>';
  return '<section class="history-panel"><h3>历史文件</h3>' + meta + body + "</section>";
}
function historyCompareHTML(h) {
  const c = h && h.compare;
  if (!c) return "";
  if (c.loading) return '<section class="history-panel"><h3>版本对比</h3><p class="small">正在对比历史版本…</p></section>';
  if (c.error) return '<section class="history-panel"><h3>版本对比</h3><div class="notice error">' + esc(c.error) + "</div></section>";
  const d = c.data || {};
  const meta = d.path ? '<div class="small history-meta"><code>' + esc(d.path) + "</code> · " + esc(d.message || "") +
    (d.added || d.removed ? " · +" + d.added + " -" + d.removed : "") + "</div>" : "";
  return '<section class="history-panel"><h3>版本对比</h3>' + meta +
    (d.binary || d.identical || !d.diff
      ? '<p class="small">' + esc(d.message || "没有可显示的文本差异") + "</p>"
      : historyDiff(d.diff)) +
    (d.truncated && d.diff ? '<p class="small">差异较长，仅显示截断后的内容。</p>' : "") + "</section>";
}
function historyResultsHTML(data, h) {
  const commits = data.commits || [], tasks = data.tasks || [];
  const fromLabel = h && h.from ? h.from.label : "未选择";
  const toLabel = h && h.to ? h.to.label : "未选择";
  const comparePath = (h && (h.comparePath || h.path)) || "";
  let html = "";
  if (data.message) html += '<div class="notice small">' + esc(data.message) + "</div>";
  html += '<div class="history-versions"><div class="small">版本 A：<b>' + esc(fromLabel) + "</b></div>" +
    '<div class="small">版本 B：<b>' + esc(toLabel) + "</b></div>" +
    '<div class="row history-compare-row"><input id="historyComparePath" class="field" maxlength="400" placeholder="要对比的文件路径，如 web/app.js" value="' +
    esc(comparePath) + '"><button type="button" class="btn primary" data-hist="compare">对比所选版本</button></div></div>';
  html += '<section class="history-section"><h3>历史提交 <small>' + esc(data.total ? data.total.commits : commits.length) + " 条</small></h3>";
  if (!commits.length) html += '<p class="small">没有匹配的历史提交。</p>';
  html += commits.map(c => {
    const refs = (c.refs || []).map(r => '<span class="tag">' + esc(r.name) + "</span>").join(" ");
    const task = c.task ? ' · 需求 ' + esc(c.task.id) + " " + esc(c.task.title || "") : "";
    const files = (c.files || []).slice(0, 30);
    return '<article class="history-card"><div class="row"><b class="mono">' + esc(c.short || (c.sha || "").slice(0, 8)) +
      "</b><strong>" + esc(c.subject || "") + '</strong></div><div class="small history-meta">' +
      esc(c.author || "") + (c.date ? " · " + esc(c.date) : "") + (refs ? " · " + refs : "") + task + "</div>" +
      (files.length
        ? '<div class="history-files">' + files.map(f => '<button type="button" class="history-file" data-hist="file" data-source="' +
            esc(c.source || "project") + '" data-sha="' + esc(c.sha || "") + '" data-path="' + esc(f) + '">' + esc(f) + "</button>").join("") +
          (c.filesTruncated || (c.files || []).length > 30 ? '<span class="small">仅显示前 30 个文件</span>' : "") + "</div>"
        : '<p class="small">未列出改动文件</p>') +
      '<div class="actions">' + historyVersionButtons(c) + "</div></article>";
  }).join("");
  html += "</section>";
  html += '<section class="history-section"><h3>历史需求 <small>' + esc(data.total ? data.total.tasks : tasks.length) + " 条</small></h3>";
  if (!tasks.length) html += '<p class="small">没有匹配的工作台历史需求。</p>';
  html += tasks.map(t => {
    const refs = t.branch ? '<span class="tag">' + esc(t.branch) + "</span>" : "";
    const item = t.available ? {source: t.source, sha: t.sha, short: t.short, title: t.title} : null;
    const files = (t.files || []).slice(0, 30);
    const fileList = files.length
      ? '<div class="history-files">' + (item
          ? files.map(f => '<button type="button" class="history-file" data-hist="file" data-source="' + esc(t.source) +
              '" data-sha="' + esc(t.sha) + '" data-path="' + esc(f) + '">' + esc(f) + "</button>").join("")
          : files.map(f => '<span class="mono">' + esc(f) + "</span>").join("")) + "</div>"
      : "";
    return '<article class="history-card"><div class="row"><b class="mono">' + esc(t.id || "") + "</b><strong>" +
      esc(t.title || "") + '</strong></div><div class="small history-meta">' + esc(t.state || "") +
      (refs ? " · " + refs : "") + (t.sha ? " · " + esc((t.short || t.sha).slice(0, 12)) : "") + "</div>" +
      (t.note ? '<div class="notice amber small">' + esc(t.note) + "</div>" : "") + fileList +
      (item ? '<div class="actions">' + historyVersionButtons(item) + "</div>" : "") + "</article>";
  }).join("");
  html += "</section>";
  return html;
}
function historyHTML(h) {
  const form = '<form id="historyForm" class="history-search">' +
    '<label class="stack">关键词<input id="historyQ" class="field" maxlength="240" placeholder="关键词、需求编号或提交号" value="' + esc(h.query || "") + '"></label>' +
    '<label class="stack">文件路径<input id="historyPath" class="field" maxlength="400" placeholder="如 web/app.js" value="' + esc(h.path || "") + '"></label>' +
    '<label class="stack">分支或标签<input id="historyRef" class="field" maxlength="120" placeholder="如 main 或 fix/..." value="' + esc(h.ref || "") + '"></label>' +
    '<div class="actions"><button type="submit" class="btn primary" data-hist="search">查询</button></div></form>';
  let body = "";
  if (h.loading) body = '<p class="small">正在读取历史代码…</p>';
  else if (h.error) body = '<div class="notice error">' + esc(h.error) + '</div><div class="actions"><button type="button" class="btn" data-hist="retry">重试</button></div>';
  else if (h.data) body = historyResultsHTML(h.data, h);
  return '<p class="small note-text">只读查询当前项目绑定的 Git 仓库与工作台历史需求，不会切换分支、修改仓库或影响运行中的任务。</p>' +
    form + '<div id="historyResults">' + body + "</div>" + historyFileHTML(h.file) + historyCompareHTML(h);
}
function renderHistory() {
  const d = $("history");
  if (!d || !hist) return;
  const body = d.querySelector("#history-body") || d.querySelector(".dialog-body");
  if (body) body.innerHTML = historyHTML(hist);
}
async function historyFetch(url) {
  const res = await fetch(url, {headers: {"X-Nexus": "board"}, cache: "no-store", signal: AbortSignal.timeout(20000)});
  let data = {};
  try { data = await res.json(); } catch {}
  if (!res.ok) throw Error(data.error || "历史代码读取未完成");
  return data;
}
async function historySearch() {
  if (!hist) return;
  const target = hist, seq = ++histSeq;
  target.loading = true; target.error = ""; target.data = null; target.file = null; target.compare = null;
  renderHistory();
  try {
    const qs = new URLSearchParams({project: target.project, q: target.query || "", path: target.path || "", ref: target.ref || "", limit: "30"});
    const data = await historyFetch("/api/history/search?" + qs.toString());
    if (hist !== target || seq !== histSeq) return;
    target.data = data; target.loading = false; renderHistory();
  } catch (e) {
    if (hist !== target || seq !== histSeq) return;
    target.loading = false; target.error = e.message || "历史代码查询未完成"; renderHistory();
  }
}
async function historyViewFile(source, sha, path) {
  if (!hist) return;
  const target = hist;
  target.file = {loading: true, source, sha, path};
  renderHistory();
  try {
    const qs = new URLSearchParams({project: target.project, source: source || "project", sha: sha || "", path: path || ""});
    const data = await historyFetch("/api/history/file?" + qs.toString());
    if (hist !== target) return;
    target.file = {loading: false, data}; renderHistory();
  } catch (e) {
    if (hist !== target) return;
    target.file = {loading: false, error: e.message || "历史文件读取未完成", source, sha, path}; renderHistory();
  }
}
async function historyCompare() {
  if (!hist) return;
  const target = hist;
  const input = $("historyComparePath");
  if (input) target.comparePath = input.value;
  const path = (target.comparePath || "").trim();
  if (!target.from || !target.to) { toast("请先选择版本 A 和版本 B"); return; }
  if (!path) { toast("请填写要对比的文件路径"); return; }
  target.compare = {loading: true}; renderHistory();
  try {
    const qs = new URLSearchParams({project: target.project, fromSource: target.from.source, from: target.from.sha,
      toSource: target.to.source, to: target.to.sha, path});
    const data = await historyFetch("/api/history/compare?" + qs.toString());
    if (hist !== target) return;
    target.compare = {loading: false, data}; renderHistory();
  } catch (e) {
    if (hist !== target) return;
    target.compare = {loading: false, error: e.message || "版本对比未完成"}; renderHistory();
  }
}
function historyOpen() {
  const p = currentProject();
  if (!p.repo) { toast("当前项目未绑定 Git 仓库"); return; }
  hist = {project: p.id, query: "", path: "", ref: "", data: null, loading: false, error: "",
    from: null, to: null, comparePath: "", file: null, compare: null};
  const d = $("history");
  if (!d) return;
  if (!d.open) d.showModal();
  historySearch();
}
function prefs() {
  let d = $("prefs"),
    s = state.settings;
  const limits = [["testLimit", "自动测试"], ["packLimit", "本机打包"]]
    .map(([key, label]) => '<label>' + label + '<select id="' + key + '">' +
      [1, 2, 3, 4].map(n => '<option value="' + n + '"' + (s[key] === n ? " selected" : "") +
        '>' + n + ' 项</option>').join("") + '</select></label>').join("");
  d.innerHTML =
    '<div class="row dialog-head"><h2 id="pref-title">调度设置</h2><span class="spacer"></span>' +
    closeBtn +
    '</div><div class="dialog-body"><div class="settings-grid">' +
    '<section class="config-card"><h4>同时运行上限</h4><div class="parallel-limits" id="limit">' + limits +
    '</div><p class="small">测试和打包合计最多 ' + state.buildLimit + ' 项。磁盘空间不足时自动等候。调低上限不会中断当前任务。</p></section>' +
    providerSettings(s) + (state.reviewPrep ? '<section class="config-card"><label class="stack">Nexus 验收方式<select id="autoReview">' +
      '<option value="auto"' + (state.reviewPrep.automatic ? ' selected' : '') + '>自动 · 先做完的单独打包安装</option>' +
      '<option value="manual"' + (!state.reviewPrep.automatic ? ' selected' : '') + '>手动 · 自选单项或联合验收</option>' +
      '</select></label><p class="small">自动安装会重启 Nexus。一次只装一个待验收版本，有依赖的需求等前置项合入后再准备。合入 main 仍需你验收。</p></section>' : '') +
    '<section class="config-card"><h4>停止单条需求</h4><p>打开任务卡，暂停后可在「需处理」继续，搁置后可在「已搁置」恢复。确认取消后仅保留记录和产物。</p>' +
    '<p class="small rule">各平台使用各自的本机登录和额度。关闭面板后，服务仍会继续运行。「暂停调度」只影响新的调度。</p></section>' +
    '<section class="config-card' + (state.reviewPrep ? ' config-wide' : '') + '"><h4>本机发布</h4><p>安装、回退和合并 main 每次只执行一项。安装前自动备份 ~/Applications/Nexus.app，更新后沿用你的账号和配置。上一项待验收时，后续安装会排队。</p>' +
    '<p class="small rule">main · ' + esc(state.main.slice(0, 8)) + '　可用空间 ' + state.free + ' GB</p></section></div>' +
    '<details class="setup-extra"><summary>全局项目偏好</summary><label class="stack">新项目默认继承，可在项目偏好中关闭<textarea id="defaultPrefs" class="field" rows="4" maxlength="1200">' + esc(state.onboarding?.defaults) + '</textarea></label></details>' +
    '</div><div class="actions config-actions">' +
    btn("save", "保存", "primary") +
    btn("pauseAll", s.pause ? "恢复调度" : "暂停调度") +
    "</div>";
  d.classList.add("config-dialog");
  d.showModal();
}
function example() {
  let d = $("prefs");
  const examples = {
    manual: ["跟进本周项目交付，记录客户反馈和剩余问题。"],
    work: ["根据下面的会议记录，整理关键决定、待办、负责人和时间。缺失信息标记为待确认。"],
    dev: ["在 README 增加本地启动、验证流程和常见问题，保留原有内容。"]
  }[currentProject().kind] || [
    "在设置的支持页增加「复制版本信息」按钮。复制完成后给出提示，保留现有的检查更新入口。",
    "修复快速添加输入框在中文输入法选词时按回车误提交的问题。选词完成后再次按回车才提交。",
    "网页收藏记录支持按标题搜索，找不到结果时可一键清空搜索条件。",
  ];
  d.innerHTML =
    '<div class="row dialog-head"><h2 id="pref-title">选择一个需求示例</h2><span class="spacer"></span>' +
    closeBtn +
    '</div><div class="dialog-body"><p class="small">示例会填入输入框，编辑后再提交。</p><section>' +
    examples
      .map(
        (t, i) =>
          '<button class="job" data-sample="' + i + '">' + esc(t) + "</button>",
      )
      .join("") +
    "</section></div>";
  d.classList.remove("config-dialog");
  d.showModal();
}
function previousConversations(j) {
  if (state.demo || (j.kind !== "nexus" && !j.sessions)) return "";
  const currentStage = state.running.includes(j.id) && has(j.state, "planning coding") &&
    j.events.at(-1)?.msg.startsWith("已关联 Codex");
  const rows = [...(j.sessions || [])].reverse().map((entry, index) =>
    '<div class="thread-row" data-thread="' + esc(entry.id) + '">' +
    '<div><b>' + esc(entry.phase) + '</b> · ' +
    (currentStage && index === 0 ? '<span class="accent">执行中</span>' : time(entry.at)) +
    '<br><code title="' + esc(entry.id) + '">' + esc(entry.id.slice(0, 8) + "…" + entry.id.slice(-6)) +
    '</code></div>' + btn("conversation", "在 Codex 打开", "", "up") +
    btn("copyThread", "复制 ID", "flat") + "</div>"
  );
  if (j.legacyRounds)
    rows.push('<p class="small">早期 ' + j.legacyRounds +
      ' 轮使用临时会话，原始需求、补充和执行记录已保留。</p>');
  else if (!rows.length && has(j.state, "planning coding inbox ready"))
    rows.push('<p class="small">会话启动后，这里会显示打开入口。</p>');
  if (!rows.length) return "";
  return rows.join("") + (j.sessions?.length
    ? '<p class="small">' + (currentStage ? "Codex 显示可能延迟，运行状态以本卡为准。" : "") +
      "请在本卡补充需求，调度器会接着处理。</p>" : "");
}
function conversations(j) {
  if ((j.provider && j.provider!=="codex") || j.handoff) {
    const entries = [j.conversation,...(j.priorConversations||[]).slice().reverse(),...(j.sessions||[]).slice().reverse()].filter(Boolean);
    const list = entries.map(row=>{
      const key=row.provider||"codex";
      return '<div class="thread-row" data-thread="'+esc(row.id)+'"><div><b>'+
        (row===j.conversation?"当前":"历史")+' · '+esc(aiName(key))+'</b> '+esc(row.model||"")+
        '<br><code>'+esc(row.id.slice(0,8)+"…"+row.id.slice(-6))+'</code></div>'+
        (key==="codex"?btn("conversation","在 Codex 打开","","up"):"")+btn("copyThread","复制 ID","flat")+'</div>';
    }).join("");
    return list+'<p class="small">需求进度以工作台记录为准。'+
      (j.conversation?"请在这里补充要求。":"下一轮将由 "+esc(aiName(j.provider))+" 建立新会话。")+'</p>';
  }
  if (j.sessions?.length && !j.conversation) return previousConversations(j);
  if (state.demo || j.kind === "manual") return "";
  const entry = j.conversation || j.sessions?.at(-1);
  if (!entry)
    return has(j.state, "planning coding inbox ready")
      ? '<p class="small">开始处理后，所有环节共用一个对话。</p>' : "";
  const active = state.running.includes(j.id) && has(j.state, "planning coding");
  const status = active ? (j.state === "planning" ? "拆解中" : "执行中") : info[j.state]?.[0];
  const note = has(j.state, "paused shelved cancelled archived") || j.stopRequested ? "" :
    j.chatError ? "记录暂未同步，将自动重试。" :
    j.chatPending?.length ? "正在同步进度。" : "";
  const previous = (j.priorConversations || []).slice().reverse().map(old =>
    '<div class="thread-row" data-thread="' + esc(old.id) + '"><div>原对话 · ' +
    esc(old.id.slice(0, 8) + "…" + old.id.slice(-6)) + '</div>' +
    btn("conversation", "打开原对话", "", "up") + btn("copyThread", "复制 ID", "flat") + '</div>').join("");
  return '<div class="thread-row" data-thread="' + esc(entry.id) + '">' +
    '<div><b>' + esc(j.id) + '</b> · <span class="accent">' + esc(status) + '</span>' +
    '<br><code title="' + esc(entry.id) + '">' + esc(entry.id.slice(0, 8) + "…" + entry.id.slice(-6)) +
    '</code></div>' + btn("conversation", "在 Codex 打开", "", "up") +
    btn("copyThread", "复制 ID", "flat") + "</div>" +
    '<p class="small">' + note + "补充、开发和验收都在这条对话中跟踪。请在本卡提交反馈和验收决定。" +
    (active ? "运行状态以本卡为准。" : "") + "</p>" + previous;
}
function stoppedStage(j) {
  if (j.repairInfo) return j.repairInfo.stage;
  if (j.resume === "verify") {
    // Testing and packaging share one retry point. Older records may lack the stage event.
    const last = [...j.events].reverse().find(e => active(e.state))?.state;
    if (last === "testing" || last === "packaging") return last;
    return j.passed && /打包|编译|compil/i.test(j.error) ? "packaging" : null;
  }
  return { inbox:"planning", ready:"coding", staged:"installing", rollback:"rollingback" }[j.resume];
}

// Stage labels describe the workflow, not a percentage or an estimate of work done.
function stageTrack(j) {
  if (has(j.state, "archived cancelled shelved paused") || j.stopRequested) return "";
  const nexus = j.kind === "nexus", manual = j.kind === "manual";
  let stage = j.state;
  if (stage === "error") stage = stoppedStage(j);
  if (stage === "waiting")
    stage = [...j.events].reverse().find(e => has(e.state, "planning coding"))?.state;
  const steps = manual
    ? [["待处理", "todo"], ["跟进", "doing"]]
    : [[j.carry || j.plannedDependent ? "迁移" : "拆解", "inbox planning"],
       [j.conflicts?.length ? "合并" : j.kind === "work" ? "撰写" : "开发", "ready coding"]];
  if (nexus) {
    steps.push(["测试", "verify testing"], [j.waitingReview ? "待准备" : "打包", "packready packaging"]);
    if (!state.demo) steps.push(["安装", "staged installing"]);
  }
  if(j.kind==="dev"&&j.workflow) {
    const o=j.workflow;
    if(o.test||o.package||o.joint||o.related||o.tag||o.delivery==="github"||o.base==="github")
      steps.push([o.test?"测试":"核对","verify testing"]);
    if(o.package||j.dependsOn) steps.push([j.dependsOn?"等待合入":"打包","packready packaging"]);
    if(o.install) steps.push(["安装","staged installing"]);
  }
  steps.push(["验收", "review done"]);
  if(j.kind==="dev"&&j.workflow?.delivery==="github") steps.push(["推送","release releasing"]);
  if (nexus && !state.demo && has(stage, "review accepted release releasing published"))
    steps.push(["合并", "accepted release releasing published"]);
  const at = steps.findIndex(([, states]) => has(stage, states));
  if (at < 0) return "";
  const complete = has(j.state, "done published");
  return '<ol class="stage-track" aria-label="处理阶段">' +
    steps.map(([label], i) => {
      const done = complete || i < at, here = !complete && i === at;
      return '<li' + (done ? ' class="passed"' : here ? ' aria-current="step"' : "") + '>' +
        (done ? icon("tick", 12) : "") + label + '</li>';
    }).join("") + '</ol>';
}

function progressLine(j, installed) {
  const flow=devProgress(j);
  if (flow) return flow;
  const s = j.state;
  if (j.stopRequested) return reason(j);
  if (j.committing) return (s === "releasing" ? "正在核对并推送正式版本" : "正在替换本机应用") + "，此时不能中断。";
  if (repairing(j)) return explainFailure(j.diagnostic, j).title + "，" + detailStatus(j) + "。";
  if (j.canRecoverMerge || j.carry && has(s, "inbox planning ready coding") || j.dependsOn && s === "inbox")
    return reason(j);
  if (s === "planning") return j.plannedDependent ? "正在准备关联需求的代码。" : "正在梳理需求，准备执行步骤和验收要点。";
  if (s === "coding") return (j.steps.length ? "已拆解为 " + j.steps.length + " 步，" : "") +
    (j.kind === "work" ? "正在撰写交付文稿。" : "正在开发并检查改动。");
  if (s === "releasing" || s === "testing" && j.testProgress) return reason(j);
  if (s === "testing" && j.batch && !j.sha) return "正在最新 main 的本地副本中合并各条需求。";
  if (s === "testing") return j.priorBuild ? "正在核对新提交的测试和构建输入。" : "本轮开发已提交到本地分支，正在运行自动测试。";
  if (s === "packaging") return j.passed + " 项自动测试通过，正在构建测试版。";
  if (s === "installing") return "测试包已通过签名校验，正在备份并更新本机应用。";
  if (s === "waiting") return j.buildReview ? "已完成修改，授权后继续自动测试与构建。" : "正在等待你的回复，补充后继续。";
  if (s === "review") {
    if (j.kind !== "nexus") return j.kind === "dev" ? "改动已保存，等待你测试和验收。尚未合并或推送。" : "已提交交付内容，等待验收。";
    return (j.reused?.length ? "已复用" + j.reused.join("、") + "。" : "") + j.passed + " 项自动测试通过，签名已核验。" +
      (state.demo ? "演练包已生成。" : installed ? "本机已安装并启动此版本。" : "当前安装的是其他版本。");
  }
  if (has(s, "release verify packready staged")) return reason(j);
  if (s === "accepted") return state.demo ? "演练验收通过，未推送 main。" :
    j.error ? "已验收，合并结果需要核对。" : "已通过人工验收，尚未推送 main。";
  if (s === "published") return "已核实远端 main 和版本标签 v" + j.number + "。";
  if (s === "doing") return "正在手动跟进，可随时记录进展。";
  if (s === "todo") return "已保存需求，等待开始跟进。";
  if (s === "done") return "已通过人工验收。";
  if (s === "archived") return j.error ? detailStatus(j) : "已归档，保留需求和执行记录。";
  if (s === "error") {
    const last = stoppedStage(j);
    return last ? phase(last, j.kind).replace(/中$/, "") + "环节已停止。" : detailStatus(j);
  }
  return detailStatus(j);
}

function fold(key, title, content, meta = "") {
  if (!content) return "";
  return '<details class="detail-fold" data-fold="' + key + '"><summary>' + title +
    (meta ? '<small>' + esc(meta) + '</small>' : "") + '</summary><div class="fold-body">' + content + '</div></details>';
}

// Older queues have no origin. Only recognize known transitions, never rewrite the log.
const oldCommands = new Set([
  "需求已保存", "已开始处理", "已重新排队", "已恢复", "已恢复。继续后将重新安装",
  "已补充要求，沿用当前任务", "已调整优先级", "已归档并停止调度", "已请求同步此需求到本项目 Notion",
  "已请求回退，撤销该候选的验收", "已请求重新安装，重新验收", "已人工验收，任务完成",
  "已人工验收。尚未推送 main", "已授权推送该提交，正在等待发布复核", "保留原工作目录，从最新 main 重新实现并验收",
]);
const oldSteps = [
  "Codex 正在", "Codex · ", "已关联 Codex ", "准备独立需求分支", "创建 main 源码副本",
  "已准备独立工作目录", "已拆解", "改动已提交到本地需求分支", "正在运行全部 Nexus 自动测试",
  "自动测试通过", "测试或编译失败。交给 Codex", "本机验收包已通过签名校验", "备份并更新本机",
  "备份签名已核验", "本机 Nexus 已更新并启动", "需要处理 · ", "有一项需要补充", "需要补充信息",
  "需要补充要求", "服务中断。", "文稿已保存", "已检查 Git 差异", "等待安装期间 main 更新",
  "基线变更与原改动冲突", "原改动已完整应用", "正在恢复上一安装版", "已回退并暂停调度",
  "正在核对验收记录", "正式版本已准备", "正式发布未完成", "发布复测", "已核实远端 main",
];
function historySource(j, i) {
  const {origin, msg, state} = j.events[i];
  if (origin) return ["local", "notion", "auto"].includes(origin) ? origin : "unknown";
  if (msg === "已从 Notion 接收") return "notion";
  if (j.kind === "manual" && has(state, "todo doing review")) return "manual";
  if (oldCommands.has(msg) || /^已请求(暂停|搁置|取消)，等待当前环节停止$/.test(msg)) return "manual";
  if (msg === "保留原版本，尝试将改动带到最新 main")
    return j.events[i + 1]?.msg === "等待安装期间 main 更新，已安排迁移并复测" ? "auto" : "unknown";
  if (/^(已暂停|已搁置，从当前队列移出|已取消需求，保留历史和已有产物)$/.test(msg)) {
    const previous = j.events[i - 1];
    if (previous?.msg.endsWith("，等待当前环节停止")) return "auto";
    return previous && !active(previous.state) ? "manual" : "unknown";
  }
  return oldSteps.some(prefix => msg.startsWith(prefix)) ? "auto" : "unknown";
}

function historyText(e, previous, source) {
  const from = e.fromState ?? previous?.state;
  let text = eventText(e);
  if (e.operation === "resume" || (!e.origin && ["已重新排队", "已恢复"].includes(text))) {
    const verb = {paused:"继续任务", shelved:"恢复搁置的任务", error:"重试当前环节", archived:"从归档恢复"}[from];
    if (verb) text = verb + (text === "已重新排队" ? "，已重新排队" : "");
  }
  if (e.operation === "note") text = "记录进展 · " + text;
  if (e.operation === "deliver") text = "提交验收 · " + text;
  if (source === "notion" && text !== "已从 Notion 接收") text = "Notion · " + text;
  return text;
}

function autoSummary(events) {
  const latest = events.at(-1);
  if (latest.msg.startsWith("本机 Nexus 已更新并启动")) {
    const tested = events.findLast(e => e.state === "packaging")?.msg.match(/^自动测试通过 (\d+) 项/);
    return (tested ? tested[1] + " 项测试通过，" : "") + "已安装并启动 Nexus";
  }
  if (latest.msg.startsWith("已关联 Codex ")) return "Codex 正在执行";
  if (latest.msg.startsWith("改动已提交到本地需求分支")) return "改动已提交到本地分支";
  return eventText(latest);
}

function historyBatch(batch) {
  const {events, rows, key} = batch;
  if (rows.length === 1) return rows[0];
  const latest = events.at(-1);
  return '<details class="history-batch" data-origin="auto" data-fold="auto-' + key + '">' +
    '<summary class="history-row" data-origin="auto"><time title="' + esc(latest.at) + '">' +
    esc(latest.at.slice(11, 19)) + '</time><span class="history-label">自动</span><span>' +
    esc(autoSummary(events)) + '</span><small>' + rows.length + ' 条</small></summary>' +
    '<div class="history-steps">' + rows.reverse().join("") + '</div></details>';
}

function historyFold(j, selected) {
  const labels = {all:"全部", manual:"手动", auto:"自动", unknown:"未知"};
  const counts = {all:j.events.length, manual:0, auto:0, unknown:0};
  const batches = [];
  j.events.forEach((e, i) => {
    const source = historySource(j, i);
    const group = source === "local" || source === "notion" ? "manual" : source;
    counts[group]++;
    // The first event's revision stays stable as the queue appends and trims history.
    if (group !== "auto" || batches.at(-1)?.group !== "auto") {
      const key = (j.rev ?? j.events.length) - j.events.length + i + 1;
      batches.push({group, key, events:[], rows:[]});
    }
    const batch = batches.at(-1);
    batch.events.push(e);
    const hint = {local:"本机指令", notion:"Notion 指令", manual:"手动操作", auto:"自动执行", unknown:"来源无法确认"}[source];
    batch.rows.push('<div class="history-row" data-origin="' + group + '"><time title="' + esc(e.at) + '">' +
      esc(e.at.slice(11, 19)) + '</time><span class="history-label" title="' + hint +
      (e.origin ? "" : "（根据旧记录判断）") + '">' + labels[group] + '</span><span>' +
      esc(historyText(e, j.events[i - 1], source)) + '</span></div>');
  });
  const groups = Object.keys(labels).filter(k => counts[k]);
  if (!groups.includes(selected)) selected = "all";
  const caption = k => labels[k] + " " + counts[k];
  const controls = groups.map(k => '<button type="button" data-history-filter="' + k +
    '" aria-pressed="' + (selected === k) + '">' + caption(k) + '</button>').join("");
  return fold("history", "执行记录",
    '<div class="history-filters" role="group" aria-label="按操作来源筛选">' + controls +
    '</div><div class="history" data-view="' + selected + '">' + batches.reverse().map(historyBatch).join("") + '</div>' +
    (j.events.some(e => !e.origin) ? "<small>旧记录按操作内容判断来源，无法判断的标为未知。</small>" : ""),
    groups.slice(1).map(caption).join(" · "));
}

function excerpt(key, text, label) {
  if (!text) return "";
  return '<div class="excerpt" data-excerpt="' + key + '"><p id="text-' + key + '">' + esc(text) +
    '</p><button type="button" hidden aria-controls="text-' + key + '" aria-expanded="false" data-more="' + label +
    '">展开' + label + '</button></div>';
}

function measureExcerpts() {
  for (const box of $("detail").querySelectorAll("[data-excerpt]")) {
    const text = box.querySelector("p");
    const button = box.querySelector("button");
    button.hidden = !box.classList.contains("expanded") && text.scrollHeight <= text.clientHeight + 1;
  }
}
new ResizeObserver(measureExcerpts).observe($("detail"));
$("detail").addEventListener("click", e => {
  const filter = e.target.closest("[data-history-filter]");
  if (filter) {
    const panel = filter.closest('[data-fold="history"]');
    panel.querySelector(".history").dataset.view = filter.dataset.historyFilter;
    for (const item of panel.querySelectorAll("[data-history-filter]"))
      item.setAttribute("aria-pressed", item === filter);
    return;
  }
  const button = e.target.closest("[data-more]");
  if (!button) return;
  const expanded = button.parentElement.classList.toggle("expanded");
  button.setAttribute("aria-expanded", expanded);
  button.textContent = (expanded ? "收起" : "展开") + button.dataset.more;
  if (!expanded && button.parentElement.dataset.excerpt === "request") $("detail").scrollTop = 0;
});

function reviewGallery(j) {
  const shots = j.reviewShots || [];
  if (!shots.length) return "";
  const captions = shots.map(shot => shot.name.replace(/\.(png|jpe?g)$/i, ""));
  const urls = shots.map(shot => "/api/attachment/" + j.id + "/" + shot.id);
  return '<div class="review-gallery"><div class="review-tabs" role="group" aria-label="切换验收截图">' +
    shots.map((shot,i) => '<button type="button" aria-pressed="' + (i === 0) + '" data-shot="' +
      esc(urls[i]) + '">' + esc(captions[i]) + '</button>').join("") +
    '</div><button type="button" class="review-photo" data-preview="' + esc(urls[0]) + '" title="' +
    esc(captions[0]) + '" aria-label="放大验收截图"><img alt="' + esc(captions[0]) +
    '" src="' + esc(urls[0]) + '"></button></div>';
}

function projectPeers(j) {
  if(!j.canJoin||j.state!=="review") return [];
  return state.jobs.filter(x=>x!==j && x.id!==j.id && x.canJoin && x.state==="review" &&
    x.project===j.project && x.base===j.base && x.destination===j.destination &&
    JSON.stringify(x.workflow)===JSON.stringify(j.workflow));
}
function deliveryNotice(j) {
  if (j.mergeQueue) return "验收后按顺序复测并合并本地 main，不推送。基线变化时自动迁移，补丁改变或 AI 处理冲突后需重新验收。";
  const o=j.workflow;
  const message=o.delivery==="github" ? deliveryHelp("github",o.base)+" 目标为 "+j.destination+"。" : deliveryCopy(o.delivery);
  return (j.batch?"本次包括 "+j.batch.ids.join("、")+"。":"")+message+(o.tag?"同时创建标签 v"+j.number+"。":"");
}
function deliveryConfirmation(j) {
  const o=j.workflow;
  return [o.delivery,j.sha||j.id,o.delivery==="github"?j.destination:"",o.tag?"v"+j.number:"",j.batch?.ids.join("、")].filter(Boolean).join(" ");
}
function runtimePanel(row, grouped) {
  if (!row.runtimeKind) return "";
  const heading = grouped ? esc(row.id) + " · " : "";
  if (row.runtimeVerified) {
    const label = {installed:"安装版已运行，人工比对一致",calendar:"安装版、同步快照与人工比对一致",
      manual:"项目版本已核对，人工比对一致",demo:"演练记录，未验证真实应用"};
    return '<p class="verified-source">' + heading + (state.demo && row.kind==="nexus" ? "已演练" : "已实测") +
      " · " + (label[row.runtimeProof?.mode] || "结果一致") + '</p>';
  }
  const calendar = row.runtimeKind==="caldav";
  const guide = calendar ? "在企微和 Nexus 选择相同日历，刷新后比较今天起 7 天未结束的日程数。滚动查看周会，逐场核对时间、未回复状态及重启后的结果。"
    : "使用真实来源和当前版本，按验收步骤重现同一场景。分别填写可比较的数量或状态，不要填账号、密钥或原文。";
  const action = state.demo && row.kind==="nexus" ? "演练比对" : "核对并记录实测";
  const input = calendar ? ' inputmode="numeric" placeholder="条数"' : ' placeholder="数量或状态"';
  return '<section class="runtime-check" data-evidence="'+esc(row.id)+'"><h4>'+heading+
    (calendar?"企微日历实测":"真实数据实测")+'</h4><p>'+guide+'</p>'+
    '<div class="runtime-fields">'+["真实来源",row.kind==="nexus"?"Nexus 安装版":"本次运行"].map((label,i)=>
      '<label>'+label+'<input class="field" autocomplete="off" maxlength="100" data-result="'+i+'"'+input+'></label>'
    ).join("")+'</div><label class="runtime-confirm"><input type="checkbox">已运行当前版本并核对关键场景</label>'+
    '<button class="btn" type="button" data-do="runtimeCheck">'+action+'</button>'+
    '<small>'+(state.demo && row.kind==="nexus"?"演练环境不读取安装版。":
       calendar?"只读本机同步快照的条数和时间，不保存日程正文。":"仅记录比对结果和版本，不保存输入。")+
    '</small><p class="runtime-error" role="alert" hidden></p></section>';
}
function renderDetail(force = false) {
  const j = activeJob();
  if (!j) return $("detail").close();
  const project = projectFor(j.project), nexus = j.kind === "nexus", manual = j.kind === "manual";
  const s = j.state, d = $("detail");
  const group = batchJobs(j), grouped = !!j.batch && !has(s,"published done");
  const canSplit = grouped && !j.accepted && !j.releaseSHA && has(s, "verify packready staged review paused error");
  const installed = state.installed?.sha === j.sha && !!j.sha && (!j.checksum || state.installed?.hash === j.checksum);
  const proof = reviewSource(j);
  const verifying = s === "accepted" && j.releaseSHA && j.releaseSHA === state.main;
  const dependency = j.dependsOn && (state.jobs.find(x => x.id === j.dependsOn) ||
    {id:j.dependsOn, state:"cancelled", removed:true});
  const stale = nexus && !dependency && j.base && state.main && j.base !== state.main && !verifying && !has(s, "published cancelled archived");
  const progress = progressLine(j, installed);
  const prior = nexus && s === "staged" && state.jobs.find(x => x.kind === "nexus" && x.state === "review");
  const join = j.canBatch && prior?.canBatch && prior.sha === state.installed?.sha;
  const included = !grouped && nexus && j.autoRebases && s === "review" ? state.jobs.filter(x =>
    x.kind === "nexus" && x.state === "published" && x.releaseSHA === j.base && x.updated >= j.created) : [];
  const reviewed = grouped ? group : [j];
  const waitingRuntime = reviewed.some(x=>x.runtimeKind && !x.runtimeVerified);
  const signature = [
    reviewed.map(x=>x.rev).join(","),
    projectPeers(j).map(x=>x.id+"@"+x.rev).join(","), j.waitingReview && JSON.stringify(state.reviewPrep),
    j.mergePosition, JSON.stringify(j.mainCheck), proof?.id, proof?.reviewShots?.map(shot=>shot.id).join(","), j.id, j.rev, j.committing, j.chatError, j.chatPending?.length, j.conversation?.id,
    j.taskDir, j.link?.page, j.export, project.binding?.enabled, state.main, state.nextVersion, state.issue, state.installed?.sha,
    state.running.includes(j.id), state.chatSync?.includes(j.id), state.settings.pause, progress, prior?.id, prior?.rev, join, dependency?.state,
  ].join(":");
  if (signature === lastDialog && !force) return;
  const scroll = force ? 0 : d.scrollTop;
  const field = force ? null : $("feedback");
  const selection = field && field === document.activeElement ? [field.selectionStart, field.selectionEnd] : null;
  const open = force ? [] : [...d.querySelectorAll("[data-fold][open]")].map(el => el.dataset.fold);
  const expanded = force ? [] : [...d.querySelectorAll(".excerpt.expanded")].map(el => el.dataset.excerpt);
  lastDialog = signature;
  const list = arr => arr?.length ? "<ol>" + arr.map(t => "<li>" + esc(t) + "</li>").join("") + "</ol>" : "";
  const section = (title, html) => html ? "<section><h4>" + title + "</h4>" + html + "</section>" : "";
  const actions = buttons => buttons ? '<div class="actions">' + buttons + "</div>" : "";
  const uploads = typeof intake === "undefined" ? null : intake;
  const inputEnabled = !j.stopRequested && (!grouped || canSplit) && has(s, "waiting review accepted paused error ready inbox todo doing");
  const tracking = manual && has(s, "todo doing");
  const feedback = has(s, "review accepted");
  const prompt = grouped ? "单独反馈 · " + j.id : tracking ? "进展与交付说明" : s === "waiting" ? "补充说明" : feedback ? "需要调整" : "补充需求";
  const composer = inputEnabled ? '<div class="reply-compose"><textarea maxlength="8000" rows="2" class="field" id="feedback" aria-label="' +
    prompt + '" placeholder="' + (tracking ? "写下最新进展或交付说明" : s === "waiting" ? "在这里回答上面的问题" : "写下补充说明或修改要求") +
    (uploads ? "，也可拖入文件或粘贴截图…" : "…") + '">' + esc(field?.value || "") +
    '</textarea><div id="feedback-files" aria-live="polite" hidden></div>' +
    actions((uploads?.choose("feedback") || "") +
      (j.reviewPolicy && s==="review" ? btn("supplement",grouped?"拆分并补充要求":"仅补充要求","flat") : "") + (tracking
      ? btn("note", "记录进展") + btn("deliver","提交验收","primary")
      : btn("feedback", grouped ? "拆分并退回 " + j.id : feedback ? "打回修改" : "补充并继续", s === "waiting" ? "primary" : ""))) + "</div>" : "";

  // Keep the decision, its context and its control together. Maintenance actions are secondary.
  let title = "", body = "", controls = "", reply = "", more = "", taskActions = "";
  const canReview = s === "review" && !stale && (!nexus || state.demo || !!proof);
  if (j.stopRequested || j.committing) {
    // No other action is safe until this worker finishes.
  } else if (nexus && s === "waiting" && j.buildReview) {
    title = "需要你授权构建改动";
    body = list(j.buildReview.files) +
      fold("buildDiff", "查看构建差异", "<pre>" + esc(j.buildReview.preview) + "</pre>") +
      '<p class="small">只授权列出的改动。构建安装后仍需你验收，通过后才自动合并 main。</p>';
    controls = btn("approveBuild", "授权并继续", "primary", "check") + btn("worktree", "查看工作树", "", "folder");
  } else if (j.canRecoverMerge) {
    title = "继续合并已有改动";
    body = "<p>从原提交恢复。Git 先合并可兼容的改动，剩余文本冲突交给当前 AI 处理，完成后重新测试。</p>";
    controls = btn("recoverMerge", "恢复改动并合并", "primary", "refresh");
  } else if (s === "waiting") {
    title = "需要你补充";
    body = '<p>' + esc(j.question || "请补充执行所需的信息。") + '</p>';
    if (nexus && /权限|允许修改|允许范围|构建环节处理|打包配置/.test(j.question)) {
      title = "可以按当前权限继续";
      body = "<p>保留原需求和记录。涉及构建脚本时，会先列出改动供你确认。</p>" +
        fold("oldQuestion", "查看上次提示", body);
      controls = btn("retryPolicy", "按新规则继续", "primary", "play");
    } else reply = composer;
  } else if (s === "error") {
    title = "需要你处理";
    body = failureNotice(j.error || "请检查当前任务后重试。", j);
  } else if (dependency && has(s, "inbox packready staged") && has(dependency.state, "paused shelved cancelled archived")) {
    title = "前置需求已暂停或退出";
    body = "<p>可继续等待，或只将本需求的改动迁移到 main。</p>";
    controls = btn(nexus?"detachDependency":"detachProject", "改为独立处理", "primary", "refresh");
  } else if (reviewGroup(j)) {
    title = "准备本机验收";
    body = prepareCard(reviewGroup(j).filter(pin => pin.id === j.id), true);
  } else if (j.mainWait) {
    if (s === "staged" && stale) more += btn("rebase", "立即更新并核对", "", "refresh");
  } else if (stale && has(s, "review accepted staged")) {
    title = "需要你确认更新";
    body = j.batch?.partial ? "<p>main 已变化，旧的合并授权不能沿用。可保留通过项的原分支，返回待准备验收。</p>" :
      "<p>保留原版本，迁移后核对构建输入，按需复测和打包。更新后需要重新验收。</p>";
    const conflicts = j.mainCheck?.head===state.main && j.mainCheck?.sha===j.sha ? j.mainCheck.files || [] : [];
    if (conflicts.length) body+=section("冲突文件",list(conflicts.slice(0,12)))+
      "<p>由原执行 AI 处理可合并的文本冲突，遇到互斥要求会停下等你确认。</p>";
    controls = btn("rebase", j.batch?.partial ? "返回待准备验收" : conflicts.length?"交给 AI 解决冲突并复测":"更新并复测", "primary", "refresh");
  } else if (prior && !dependency) {
    title = "需要你先处理上一条需求";
    body = "<p>" + esc(prior.id + " · " + prior.title) + "</p>";
    controls = '<button type="button" class="btn primary" data-job="' + esc(prior.id) + '">查看待验收需求</button>';
  } else if (s === "review" && !canReview) {
    title = installed ? "需要核对验收记录" : "需要你确认重新安装";
    body = installed ? "<p>测试记录或联合验收成员有变化，请重新核对版本。</p>" :
      "<p>本机已切换到其他版本。请重新安装这条需求的测试版，再进行验收。</p>";
    controls = installed ? btn("sync","同步 main","primary","refresh") : btn("reinstall", "重新安装并验收", "primary", "box");
  } else if (canReview) {
    title = "需要你验收";
    if (nexus) controls += btn("launch", state.demo ? "打开演练版" : "打开本机 Nexus", "", "play");
    if (j.document) body += fold("deliverable", "查看交付文稿", "<pre>" + esc(j.document) + "</pre>");
    if (!nexus && j.taskDir) controls += btn("worktree", grouped?"联合验收目录":"交付目录", "", "folder");
    if (j.kind==="dev" && j.artifact) controls += btn("projectProduct", j.installedPath?"查看安装版":"查看产物","","box");
    if (nexus) {
      if (proof) {
        title = grouped ? "联合验收 · " + group.length + " 项需求" : "功能验收";
        body += evidenceLine(proof) + dependencyNotice(grouped ? group : [j]);
        body += proof.reviewShots?.length ? reviewGallery(proof) :
          '<p class="no-proof">本轮暂无验收截图，可打开本机 Nexus 查看。</p>';
      }
      if (included.length) body += '<p class="small">基于 ' + esc(included.map(x=>x.id).join("、")) +
        ' 合入后的版本。本次只提交 ' + esc(j.id) + '。</p>';
      if (!proof) body += fold("reviewChecks", "验收说明", list(j.checks));
    } else if (grouped) {
      title="联合验收 · "+group.length+" 项需求";
      body+=group.map(x=>section(esc(x.id+" "+x.title),list(x.checks)||"<p>"+esc(x.summary)+"</p>")).join("");
    } else body += j.checks.length ? list(j.checks) : "<p>请检查交付内容，确认是否满足需求。</p>";
    if (j.regressionCount) body += '<p class="verified-source">含 '+esc(j.regressionCount)+' 项历史回归用例，均已通过</p>';
    body += reviewed.map(x=>runtimePanel(x,grouped)).join("");
    if (nexus && !state.demo) {
      const number = j.releaseSHA ? j.number : state.nextVersion;
      if (number && !state.issue) {
        body += '<p class="small">验收后' + (state.settings.pause ? "待调度恢复，" : "") +
          '复测，通过后推送至 GitHub main 并创建标签 <b>v' + esc(number) + '</b>。</p>';
        if (grouped && proof && group.length >= 2 && group.every(x => x.batchSource?.sha))
          controls += btn("partialReview", "部分验收");
        if (!waitingRuntime) controls += btn("accept", grouped ? "全部通过并合并 main" : "验收通过并合并 main", "primary", "check");
      } else {
        body += '<p>暂时无法确定正式版本号，请先同步 main。</p>';
        controls += btn("sync", "同步 main", "primary", "refresh");
      }
    } else {
      if(j.kind==="dev"&&j.error) body += failureNotice(j.error,j);
      if (j.mergeQueue && j.needsRecheck) title="请重新验收合并结果";
      if (j.mergeQueue && j.mainCheck?.stale) {
        const files=j.mainCheck.files || [];
        body+=section("本地 main 已更新", "<p>"+esc(j.base.slice(0,8))+" → "+esc(j.mainCheck.head.slice(0,8))+
          " · "+(files.length?"以下文件有冲突，原副本会保留。":"可以迁移到新基线。")+"</p>"+list(files.slice(0,12)));
        if(!j.mainCheck.problem && !j.batch)
          controls+=btn("updateProjectBase",files.length?"交给 AI 解决冲突并复测":"更新基线并复测","primary","refresh");
      }
      if (!nexus && j.workflow) body += '<p class="small">' + esc(deliveryNotice(j)) + '</p>';
      const peers=projectPeers(j);
      if(peers.length) more+=btn("joinProject","与 "+peers.map(x=>x.id).join("、")+" 联合验收","","box");
      const label=grouped?"全部验收通过":"验收通过";
      if (!waitingRuntime) controls += btn("accept", j.mergeQueue?label+"并排队合并":j.workflow?.delivery==="github"?label+"并推送 main":label,
        j.mergeQueue && j.mainCheck?.stale?"":"primary", "check");
    }
  } else if (s === "accepted") {
    if (!state.demo) {
      title = verifying ? "需要核对版本标签" : j.error ? "合并未完成" : "需要你确认合并";
      body = verifying ? "<p>远端 main 已指向此版本，复核时不会重复提交。</p>" :
        j.error ? failureNotice(j.error, j) : "<p>此验收记录尚未发布。确认后会复测并合并 main。</p>";
      controls = btn("prepare", verifying ? "复核发布" : j.error ? "重试合并" : "合并 main", "danger", "git");
    }
  } else if (has(s, "paused shelved")) {
    title = "由你决定何时继续";
    if (j.question) body += '<p>' + esc(j.question) + '</p>';
  } else if (tracking) {
    title = s === "todo" ? "开始跟进" : "记录进展或提交验收";
    if (s === "todo") controls = btn("begin", "开始跟进", "primary", "play");
    else reply = composer;
  } else if (s === "archived") {
    more += btn("restore", "恢复需求");
  }
  if (has(s, "error paused shelved") && !j.stopRequested && !j.committing) {
    const label = j.resume === "staged" ? "按现有安装版重试"
      : s === "error" ? (/thread\/resume.*already has an active writer|^Codex 原对话/i.test(j.error) ? "接续处理" : "重试当前环节")
      : s === "shelved" || has(j.resume, "waiting review accepted todo doing") ? "恢复需求" : "继续执行";
    if (nexus && s === "error" && j.repairInfo) {
      controls += btn("repair", "交给 "+esc(aiName(j.provider))+" 返修", "primary", "code") + btn("resume", "用原代码复测", "", "refresh");
    } else {
      controls += btn("resume", label, "primary", "play");
    }
  }
  if (j.kind==="dev" && !grouped && !dependency && has(s,"review error") && has(j.workflow?.base,"main github")) {
    if(j.sha && !j.mainCheck?.stale) more+=btn("updateProjectBase","更新基线并复测","","refresh");
    if(j.carry&&s==="error") more+=btn("redoProject","从 main 重新开发","","refresh");
  }
  if (nexus && !j.batch?.partial && has(s, "review accepted published staged")) {
    if (join) more += btn("joinReview", "与 " + prior.id + " 一起验收", "", "box");
    if (!canReview && (installed || state.demo))
      more += btn("launch", state.demo ? "打开演练版" : "打开本机 Nexus", "", "play");
    more += btn("reveal", "查看构建包", "", "folder");
    if (!state.demo && has(s, "review accepted")) {
      if (installed) more += btn("rollback", "回退上一版", "danger", "refresh");
      if (!stale && (installed || s !== "review")) more += btn("reinstall", "重新安装并验收", "", "box");
    }
  }
  if (project.binding?.enabled && !j.link?.page && !j.export)
    more += btn("requestLink", "同步到项目 Notion", "", "up");
  if (!grouped && has(s, "inbox ready verify packready todo doing"))
    more += btn("priority", j.priority ? "取消优先" : "优先处理", "", "flag");
  if (!grouped && nexus && j.base && has(s, "review accepted error paused ready verify packready waiting"))
    more += btn("refresh", "基于最新 main 重做", "", "refresh");
  if(j.batch && j.kind==="dev" && s==="done") more+=btn("archive","整批归档","flat","archive");
  if (!j.batch && has(s, "inbox ready verify packready staged paused waiting error review accepted todo doing done"))
    more += btn("archive", "归档", "flat", "archive");
  if (!j.stopRequested && !j.committing && !has(s, "done published archived cancelled")) {
    if (!has(s, "paused shelved")) taskActions += btn("pause", grouped ? "暂停整批" : "暂停任务", "", "pause");
    if (!manual && !grouped && !j.batch && !j.buildReview && !j.accepted && !j.releaseSHA &&
        has(s,"inbox ready paused shelved waiting error review") && !state.running.includes(j.id) && !state.chatSync?.includes(j.id)) {
      if (!j.dispatchPending) taskActions+=btn("prepareModel","切换模型","","cpu");
      taskActions+=btn("prepareProvider","更换 AI","","code");
    }
    if (canSplit) taskActions += btn("splitReview", "拆分验收", "", "git");
    if (!grouped && s !== "shelved") taskActions += btn("shelve", "搁置（挂起）", "", "shelve");
    if (!grouped) taskActions += btn("cancelTask", "取消需求", "danger");
  }
  if (s === "cancelled" && !j.stopRequested && !j.committing)
    taskActions = state.running.includes(j.id) ? "<small>正在清理，请稍候…</small>" :
      btn("previewDelete", "彻底删除", "danger");
  const files = uploads?.saved(j);
  const extra = [
    !canReview && j.document ? fold("deliverable", "交付文稿", "<pre>" + esc(j.document) + "</pre>") : "",
    files ? fold("files", "需求附件", files, j.attachments.length + " 个") : "",
    j.feedback.length > 1 ? fold("feedback", "更早的补充", list(j.feedback.slice(0, -1)), j.feedback.length - 1 + " 条") : "",
    fold("plan", manual ? "进展记录" : "执行计划与说明",
      section("执行步骤", list(j.steps)) + (!canReview ? section("验收步骤", list(j.checks)) : "") +
      section(manual ? "跟进记录" : "执行说明", list(j.notes)) +
      (j.error && !has(s, "error accepted cancelled") ? failureNotice(j.error, j) : "") +
      (repairing(j) ? failureNotice(j.diagnostic, j) : ""), j.steps.length ? j.steps.length + " 步" : ""),
    fold("threads", j.handoff?"AI 交接与对话":esc(aiName(j.provider))+" 对话", conversations(j)+modelHistory(j)),
    fold("technical", nexus ? "项目、分支与版本" : "项目与交付",
      '<div class="small">' + esc(project.name) + " · " + esc(j.area || kinds[j.kind]) + " · 创建于 " + time(j.created) + '</div>' +
      (!nexus ? (j.kind==="dev"&&j.base ? '<div class="mono">'+esc(j.branch)+" · "+esc(j.base.slice(0,8))+
        (j.sha?" → "+esc(j.sha.slice(0,8)):"")+'</div>'+(j.installedPath?'<code>'+esc(j.installedPath)+'</code>':""):"") + actions((project.repo ? btn("folder","项目目录","","folder") : "") +
        (j.taskDir && !canReview ? btn("worktree","交付目录","","folder") : "")) +
        (j.stat ? "<pre>" + esc(j.stat) + "</pre>" : list(j.files)) :
      section("项目与分支", '<div class="mono">' +
        esc(state.projectDir?.split("/").pop()) + (j.base ? " · " + esc(j.branch) : "") +
        '</div><div class="actions">' + btn("folder", "工作目录", "", "folder") +
        (j.taskDir ? btn("worktree", state.demo ? "演练目录" : "需求工作树", "", "git") : "") +
        '</div><details><summary>查看路径</summary><code>' + esc(state.projectDir) +
        (j.taskDir ? "<br><br>" + esc(j.taskDir) : "") + "</code></details>") +
      (j.base ? section("版本与验证",
        '<div class="mono">main ' + esc(j.base.slice(0, 8)) + " · v" + esc(j.version) +
        (j.batchSource ? "<br>独立提交 · " + esc(j.batchSource.sha.slice(0, 8)) : "") +
        (j.sha ? (j.batch ? "<br>联合提交 · " : "<br>需求提交 · ") + esc(j.sha.slice(0, 8)) : "") +
        (j.releaseSHA ? "<br>v" + esc(j.number) + " · " + esc(j.releaseSHA.slice(0, 8)) : "") + "</div>" +
        (j.stat ? "<pre>" + esc(j.stat) + "</pre>" : "") +
        (j.checksum && j.artifact ? "<details><summary>查看测试包信息</summary><code>" + esc(j.artifact) +
          (j.lastBackup ? "<br>本机备份 · " + esc(j.lastBackup) : "") +
          "<br>SHA-256 · " + esc(j.checksum) + "</code></details>" : "")) : ""))),
    historyFold(j, force ? "all" : d.querySelector(".history")?.dataset.view),
    !j.stopRequested && !j.committing ? fold("more", "其他操作", actions(more)) : "",
  ].join("");
  const request = j.request.trim() === j.title.trim() ? ""
    : j.request.startsWith(j.title + "\n") ? j.request.slice(j.title.length).trimStart() : j.request;
  const noInput = !title && !j.stopRequested && !j.committing && !has(s, "done published archived cancelled");
  const summary = !grouped && j.summary && j.summary !== progress ? excerpt("summary", j.summary, "进展") : "";
  const partial = j.batch?.partial;
  const groupNav = grouped ? '<div class="batch-list" aria-label="本次验收的需求">' +
    group.map(x => '<button type="button" class="batch-line" data-job="' + esc(x.id) +
      '" aria-current="' + (x.id === j.id) + '"><span class="mono">' + esc(x.id) + '</span><span>' +
      esc(x.title) + '</span></button>').join("") + '</div>' : "";
  const requestDetails = (grouped ? fold("memberRequest", j.id + " 需求详情", "<p>" + esc(j.request) + "</p>" +
    (j.summary ? "<p>" + esc(j.summary) + "</p>" : "")) : excerpt("request", request, "原始需求")) +
    (j.feedback.length ? '<div class="latest-feedback"><h4>最新补充</h4>' +
      excerpt("last", j.feedback.at(-1), "补充") + '</div>' : "");
  const reviewDetails = proof ? fold("reviewChecks", "验收说明", grouped ?
    group.map(x => section(esc(x.id + " " + x.title), list(x.checks) || "<p>" + esc(x.summary) + "</p>")).join("") :
    list(j.checks), grouped ? "" : j.checks.length ? j.checks.length + " 项" : "") +
    fold("implementation", "需求与处理记录", stageTrack(j) + '<p>' + esc(progress) + '</p>' +
      (summary || "") + requestDetails) : "";
  d.innerHTML =
    '<div class="row dialog-head"><span class="mono">' + esc(j.id) + '</span>' + badge(j) +
    '<span class="small project-label">' + esc(project.name) + (j.priority ? " · 优先" : "") +
    '</span><span class="spacer"></span>' +
    (j.link?.page ? linkTo(j.link.page, "Notion") : j.export ? '<small>等待同步 Notion</small>' : "") +
    closeBtn + '</div><div class="dialog-body task-detail">' +
    '<div class="request-block"><h2 id="task-title">' + (grouped ? (partial ? "部分验收 · 通过 " : "同一测试版 · ") + group.length + " 项需求" : esc(j.title)) + '</h2>' +
    (!manual && !grouped ? '<div class="ai-label">'+
      (j.dispatchPending && has(s,"inbox ready")
        ? "调度 AI · "+esc(aiName(state.settings.dispatchProvider))+" · 等待分派执行 AI"
        : "执行 AI · "+esc(aiName(j.provider))+
          " · 模型 · "+esc(modelLabel(j))+
          (j.dispatchBy?" · 由 "+esc(aiName(j.dispatchBy))+" 分派":"")+
          (j.dispatchReason?" · "+esc(j.dispatchReason):""))+
      '</div>' : "") +
    groupNav + (partial ? '<p class="small">已打回 ' + esc(partial.rejected.join("、")) +
      (state.installed?.sha === partial.reviewed ? '。本机仍是包含打回项的测试版。' : '。') + '</p>' : '') +
    (grouped && j.batch.recheck ? '<p class="small">已移除 ' + esc(j.batch.recheck.rejected.join("、")) +
      '。保留项需在新测试版上重新实测并验收。</p>' : "") +
    (proof ? "" : requestDetails) +
    (j.needsDiagnosis ? '<p class="review-dependency">连续打回 '+esc(j.returnCount)+' 次，先进行只读根因复查。证据不足时暂停修改。</p>' :
      j.diagnosis ? fold("diagnosis","根因复查",[
        ["涉及文件","file"],["代码证据","evidence"],["根因判断","cause"],["前次遗漏","priorGap"],["回归用例","regression"]
      ].map(([label,key])=>'<h4>'+label+'</h4><p>'+esc(j.diagnosis[key])+'</p>').join("")) : "") + '</div>' +
    (proof ? '' : '<section class="progress-block"><div class="row"><h3>当前进度</h3><span class="spacer"></span><small>' +
    (active(s) || s === "release" ? since(j) : time(j.updated) + " 更新") + '</small></div>' +
    stageTrack(j) + '<p class="progress-line">' + esc(progress) + '</p>' +
    (dependency && !dependency.removed ? '<button class="btn flat" data-job="' + esc(dependency.id) + '">前置需求 · ' +
      esc(dependency.id + " " + dependency.title) + '</button>' : "") +
    (j.conflicts?.length ? fold("mergeFiles","查看冲突文件",list(j.conflicts)) : "") +
    (s === "published" && releaseSummary(j) ? '<small>' + releaseSummary(j) + '</small>' : "") +
    (summary ? (has(s, "coding ready planning inbox") ? '<h4>上一轮进展</h4>' : "") + summary : "") +
    (noInput && !j.mainCheck?.problem ? '<div class="no-input">' + icon("tick", 15) +
      (state.settings.pause && has(s, "inbox ready staged verify packready release rollback") ? "恢复全局调度后才能继续" : "暂时无需你操作") + '</div>' : "") +
    '</section>') +
    (title ? '<section class="decision' + (s === "error" ? ' blocked' : canReview ? ' review' : '') + '"><h3>' +
      title + '</h3>' + body + actions(controls) + reply + '</section>' : "") +
    '<div id="confirm"></div><div id="detailMessage" role="alert" hidden></div>' +
    reviewDetails +
    (composer && !reply ? fold("reply", prompt, composer) : "") +
    (taskActions ? '<div class="actions task-actions">' + taskActions + '</div>' : "") +
    '<div class="secondary-info">' + extra + '</div></div>';
  if (inputEnabled) uploads?.render("feedback");
  for (const el of d.querySelectorAll("[data-fold]"))
    el.open = open.includes(el.dataset.fold) || (el.dataset.fold === "reply" && !!field?.value);
  for (const box of d.querySelectorAll("[data-excerpt]")) {
    if (!expanded.includes(box.dataset.excerpt)) continue;
    const button = box.querySelector("button");
    box.classList.add("expanded");
    button.setAttribute("aria-expanded", true);
    button.textContent = "收起" + button.dataset.more;
  }
  if (selection && $("feedback")) {
    $("feedback").focus({preventScroll:true});
    $("feedback").setSelectionRange(...selection);
  }
  updateTimers();
  if (d.open) measureExcerpts();
  d.scrollTop = scroll;
}
function diskSize(n) {
  if (!n) return "0 B";
  const unit = Math.min(3, Math.floor(Math.log(n) / Math.log(1024)));
  return Number((n / (1024 ** unit)).toFixed(1)) + " " + ["B", "KB", "MB", "GB"][unit];
}
function deletionPreview(j, plan) {
  const branches = plan.branches.map(b =>
    '<div class="purge-ref"><span>' + esc(b.name) + '</span><small>' + esc(b.title) +
    (b.dirty ? ' · <strong>' + b.dirty + ' 个未提交</strong>' : '') + '</small></div>').join("");
  const details = plan.branches.map(b =>
    '<p>' + esc(b.title + " · " + b.name + " · " + b.sha.slice(0,8)) + '</p>' +
    (b.path ? '<code>' + esc(b.path) + '</code>' : "") +
    (b.files.length ? '<pre>' + esc(b.files.join("\n")) +
      (b.dirty > b.files.length ? "\n仅列出前 30 个文件" : "") + '</pre>' : "")).join("") +
    plan.items.map(x => '<p>' + esc(x.title) + ' · ' + diskSize(x.bytes) + '</p><code>' + esc(x.path) + '</code>').join("");
  const kinds = [...new Set(plan.items.map(x => x.title).filter(t => !t.startsWith("附件 · ")))];
  if (plan.attachments) kinds.push(plan.attachments + " 个附件");
  const option = (id, text, enabled) => '<label class="purge-option"><input type="checkbox" id="' +
    id + '"' + (enabled ? "" : " disabled") + '><span>' + text + '</span></label>';
  return '<section class="decision blocked purge" aria-label="删除预览">' +
    '<h3>彻底删除 ' + esc(j.id) + '？</h3>' +
    '<p class="purge-size">文件占用约 ' + diskSize(plan.bytes) +
    (plan.dmgs ? ' · 含 ' + plan.dmgs + ' 个 DMG' : '') + '</p>' +
    '<p>将删除' + esc(["需求记录", ...kinds].join("、")) + '。</p>' +
    (plan.dirty ? '<p><strong>' + plan.dirty + ' 个文件尚未提交，删除后无法恢复。</strong></p>' :
      '<p>此操作无法撤销。' + (branches ? '未发现未提交文件。' : '') + '</p>') +
    branches + fold("purgeFiles", "查看文件和路径", details) +
    '<p class="small">保留项目源目录、main 和远端分支。' +
    (j.kind === "nexus" ? (plan.installed ? '当前安装的版本会保留，此需求的回退备份会删除。' :
      '已安装的应用不会回退。') : '') + '</p>' +
    (plan.notion || plan.chats || plan.shared ? '<div class="purge-options"><b>以下内容默认保留</b>' +
      (plan.notion ? option("trashNotion", "将此条 Notion 需求移至回收站" +
        (plan.canTrash ? "" : "（请核对项目连接）"), plan.canTrash) : "") +
      (plan.chats ? option("deleteChats", "删除 " + plan.chats + " 个关联的 Codex 对话" +
        (plan.canDeleteChats ? "" : "（当前不可删除）"), plan.canDeleteChats) : "") +
      (plan.canDeleteChats && plan.chats > 1 ? '<small>如有接续对话，先删接续对话，再删原对话。</small>' : "") +
      (plan.legacy?.length ? '<small>包含历史对话「' + esc(plan.legacy.join("」「")) + '」</small>' : "") +
      (plan.shared ? '<small>与其他需求共用的 ' + plan.shared + ' 个对话将保留。</small>' : "") + '</div>' : '') +
    '<label class="purge-confirm">输入 <b>' + esc(j.id) + '</b> 确认删除' +
    '<input class="field" id="purgeId" autocomplete="off" spellcheck="false" data-token="' +
    esc(plan.token) + '"></label><div class="actions">' + btn("cancel", "保留需求") +
    '<button type="button" class="btn danger" data-do="purge" disabled>确认彻底删除</button></div></section>';
}
function prepare(j) {
  const msg = j.sha.slice(0, 8);
  $("confirm").innerHTML =
    '<section class="notice amber"><h3>确认正式发布</h3><p>将修改正式版本号和构建号，复测后推送至 Lucas-Fong/Nexus 的 main，并创建版本标签。本次推送不再次重启应用。</p><label>正式版本号<input class="field" id="number" value="' +
    esc(j.releaseSHA || j.batch?.partial ? j.number : state.nextVersion) +
    '"' + (j.releaseSHA || j.batch?.partial ? " readonly" : "") + '></label><p>已验收提交 · ' +
    esc(msg) +
    '</p><div class="actions">' +
    btn("ship", "确认推送", "danger") +
    btn("cancel", "取消") +
    "</div></section>";
  $("number").focus();
}
function askFor(action, text) {
  const cancelling = action === "confirmCancel";
  $("confirm").innerHTML =
    '<section class="notice amber"><p>' +
    esc(text) +
    '</p><div class="actions">' +
    btn(action, cancelling ? "确认取消需求" : "确认", cancelling ? "danger" : "primary") +
    btn("cancel", cancelling ? "保留需求" : "取消") +
    "</div></section>";
  $("confirm").scrollIntoView({ block: "nearest" });
}
document.addEventListener("click", async (e) => {
  const el = e.target.closest("button");
  if (!el) return;
  if (!state) {
    if (el.dataset.do === "close") el.closest("dialog")?.close();
    return;
  }
  if (el.dataset.shot) {
    const panel = el.closest(".review-gallery");
    const preview = panel.querySelector(".review-photo"), image = preview.querySelector("img");
    for (const other of panel.querySelectorAll("[data-shot]"))
      other.setAttribute("aria-pressed", String(other === el));
    preview.dataset.preview = image.src = el.dataset.shot;
    preview.title = image.alt = el.textContent;
    return;
  }
  const { job, tab: t, do: op, sample } = el.dataset;
  if (job) {
    if (activeJob()?.batch && $("detail").open && $("feedback")?.value.trim()) {
      toast("当前有未提交的反馈，请先提交或清空");
      return;
    }
    current = job;
    renderDetail(true);
    $("detail").showModal();
    $("detail").scrollTop = 0;
    return;
  }
  if (t) {
    tab = tab === t && t.includes("/") ? t.split("/")[0] : t;
    renderJobs();
    return;
  }
  if (sample !== undefined) {
    showComposer(true);
    let f = $("prompt");
    f.value += (f.value.trim() ? "\n" : "") + el.textContent;
    $("prefs").close();
    f.dispatchEvent(new Event("input"));
    f.focus();
    return;
  }
  const j = activeJob();
  switch (op) {
    case "testProvider": {
      const key=el.dataset.ai, label=$("ai-status-"+key);
      const row = el.closest("[data-pool-row]");
      const model = row ? row.querySelector("[data-pool-model]").value.trim()
        : key===$("dispatchAI")?.value ? $("dispatchModel").value.trim() : undefined;
      el.disabled=true;
      el.dataset.pending="1";
      if (row) row.querySelector("[data-pool-model]").disabled=true;
      label.classList.remove("ai-failed","ai-connected");
      label.textContent="正在测试…";
      try {
        const result=await fetch("/api/change",{method:"POST",headers:{"Content-Type":"application/json","X-Nexus":state.csrf},
          body:JSON.stringify({action:"testProvider",provider:key,...(model!==undefined?{model}:{})})});
        const data=await result.json();
        label.textContent=data.message||data.error||"测试未完成";
        label.classList.toggle("ai-failed",!data.ok);
        label.classList.toggle("ai-connected",!!data.ok);
      } catch { label.textContent="无法连接工作台，请重试"; }
      finally {
        delete el.dataset.pending;
        el.disabled=false;
        if (row) row.querySelector("[data-pool-model]").disabled=false;
        await sync();
      }
      break;
    }
    case "prepareProvider":
      $("confirm").innerHTML=handoffPanel(j);
      $("confirm").scrollIntoView({block:"nearest"});
      $("handoffAI").focus();
      break;
    case "cancelProvider":
      $("confirm").replaceChildren();
      break;
    case "switchProvider": {
      const provider=$("handoffAI").value;
      if (!provider) { toast("请选择接手的 AI"); break; }
      if (await post("switchProvider",{provider,fromProvider:j.provider||"codex"},j))
        toast("已更换为 "+aiName(provider)+"，原任务进度已保留");
      break;
    }
    case "prepareModel":
      $("confirm").innerHTML=modelPanel(j);
      $("confirm").scrollIntoView({block:"nearest"});
      $("handoffModel")?.focus();
      break;
    case "cancelModel":
      $("confirm").replaceChildren();
      break;
    case "switchModel": {
      const model=$("handoffModel")?.value || "";
      if (!$("handoffModel")) break;
      if (await post("switchModel",{model,fromModel:currentModelId(j)},j))
        toast("已切换模型，原任务进度已保留");
      break;
    }
    case "prepareDistribution":
    case "prepareRetry":
    case "cancelDistribution":
      renderDistribution({prepareDistribution:"publishDistribution",prepareRetry:"retryDistribution"}[op] || "");
      break;
    case "publishDistribution":
    case "retryDistribution":
    case "stopDistribution": {
      const box = $("distribution");
      if (selected !== "nexus" || !box || (op !== "stopDistribution" && box.dataset.pending !== op)) break;
      const [sha,version,run] = JSON.parse(box.dataset.key);
      if (await post(op,{project:"nexus",sha,version,previous:run || "",confirm:"Lucas-Fong/Nexus-Beta@release/beta"}))
        renderDistribution("");
      break;
    }
    case "newProject":
    case "editProject":
      projectDialog(op === "newProject");
      break;
    case "scope":
      allProjects = !allProjects;
      renderJobs();
      break;
    case "notion":
      notionDialog();
      break;
    case "history":
      historyOpen();
      break;
    case "saveProfile": {
      const result = await post("project", {project:selected,
        dispatchProvider:$("projectDispatchAI")?.value || "",
        dispatchModel:$("projectDispatchModel")?.value.trim() || "",
        ...($("prefs").querySelector("[data-project-pool]") ? {executePool: readProjectPool($("prefs"))} : {}),
        background:$("background").value.trim(),
        config:$("config").value.trim(),options:{interval:Number($('prefs').querySelector('[name="setupInterval"]')?.value ?? currentProject().options?.interval ?? 60),parallel:Number($('prefs').querySelector('[name="setupLimit"]').value),
          related:$('prefs').querySelector('[name="related"]')?.checked,joint:$('prefs').querySelector('[name="joint"]')?.checked,delivery:"manual"}});
      if (result) {
        $("prefs").close();
        toast("项目配置已保存");
      }
      break;
    }
    case "provision":
    case "bind":
    case "syncNotion":
    case "disconnect": {
      const p = currentProject();
      const page = p.binding?.page || $("pageURL")?.value.trim();
      if (op === "bind" && !page) { toast("请填写已有项目页链接"); break; }
      const status = $("notionResult");
      status.textContent = "正在处理，请勿重复提交…";
      el.disabled = true;
      const parent = op==="provision" ? $("notionParent")?.value.trim() || "" : "";
      const result = await post(op,{project:p.id,page,parent,auto:$("auto")?.checked || false});
      el.disabled = false;
      status.textContent = "";
      if (result && $("prefs").open) {
        notionDialog();
        toast(op === "syncNotion" ? "已请求同步" : op === "disconnect" ? "已断开同步" : "已绑定独立知识库");
      }
      break;
    }
    case "requestLink":
      askFor("linkJob","把这条原始需求和当前进展写入「" + projectFor(j.project).name + "」的 Notion 需求清单？");
      break;
    case "linkJob":
      if (await post("linkJob", {project:j.project}, j)) toast("已请求同步此需求");
      break;
    case "begin":
      await post("begin",{},j);
      break;
    case "conversation":
    case "copyThread": {
      const thread = el.closest("[data-thread]").dataset.thread;
      if (op === "conversation") {
        await post(op, { thread }, j);
      } else {
        try {
          await navigator.clipboard.writeText(thread);
          el.textContent = "已复制";
          setTimeout(() => (el.textContent = "复制 ID"), 1800);
        } catch {
          el.closest("[data-thread]").querySelector("code").textContent = thread;
        }
      }
      break;
    }
    case "settings":
      prefs();
      break;
    case "sync":
      if (await post("sync")) toast("正在同步 main");
      break;
    case "close":
      el.closest("dialog").close();
      break;
    case "save":
      if ($("defaultPrefs") && $("defaultPrefs").value !== state.onboarding?.defaults &&
          !await post("globalPreference",{text:$("defaultPrefs").value})) break;
      const pool = [...$("prefs").querySelectorAll("[data-pool-row]")].filter(row=>
        row.querySelector("[data-pool-on]").checked).map(row=>({
          provider: row.dataset.poolRow,
          model: row.querySelector("[data-pool-model]").value.trim(),
          limit: Number(row.querySelector("[data-pool-limit]").value)}));
      if (!pool.length) { toast("执行 AI 池至少保留 1 个 AI"); break; }
      if (await post("settings", {executePool: pool,
          providerModels:Object.fromEntries([...$("prefs").querySelectorAll("[data-pool-model]")].map(field=>[field.dataset.poolModel,field.value])),
          dispatchProvider:$("dispatchAI").value,
          dispatchModel:$("dispatchModel").value.trim(),
          testLimit: Number($("testLimit").value), packLimit: Number($("packLimit").value),
          ...($("autoReview") ? {autoReview:$("autoReview").value === "auto"} : {}) })) {
        $("prefs").close();
        toast("调度设置已保存");
      }
      break;
    case "pauseAll":
      if (await post("settings", { pause: !state.settings.pause }))
        $("prefs").close();
      break;
    case "archives":
      tab = tab === "archived" ? "all" : "archived";
      renderJobs();
      break;
    case "back":
      tab = "all";
      $("search").value = "";
      renderJobs();
      break;
    case "example":
      example();
      break;
    case "urgent":
      urgent = !urgent;
      $("flag").setAttribute("aria-pressed", urgent);
      $("flag").querySelector("span").textContent = urgent
        ? "优先处理"
        : "普通优先级";
      break;
    case "focus":
      showComposer(true);
      $("prompt").focus();
      break;
    case "toggleComposer":
      showComposer($("composer").hidden);
      if (!$("composer").hidden) input.focus();
      break;
    case "prepare":
      prepare(j);
      break;
    case "runtimeCheck": {
      const section = el.closest("[data-evidence]");
      const item = state.jobs.find(x=>x.id===section.dataset.evidence);
      const [expected,observed] = [...section.querySelectorAll("[data-result]")].map(x=>x.value.trim());
      const checked = section.querySelector('input[type="checkbox"]').checked;
      const error = section.querySelector(".runtime-error");
      error.textContent = !expected || !observed ? "请填写两侧结果。" :
        expected!==observed ? "两侧结果不一致，请核对或打回修改。" : !checked ? "请先实际运行并核对关键场景。" : "";
      error.hidden = !error.textContent;
      if (error.hidden && item && await post("runtimeCheck",{sha:item.sha,expected,observed,checked},item))
        toast(state.demo && item.kind==="nexus"?"演练完成，未验证安装版":"实测记录已保存，仍需确认验收");
      break;
    }
    case "partialReview":
      openPartial(j);
      break;
    case "accept":
      if (j.kind === "nexus" && !state.demo) {
        const number = j.releaseSHA ? j.number : state.nextVersion;
        if (await post("accept", {confirm:"合并 main " + j.sha + " v" + number + batchLabel(j)}, j))
          toast("验收通过，已排队复测并合并 main · v" + number);
        break;
      }
      askFor(
        "approve",
        j.kind !== "nexus" ? (j.workflow ? deliveryNotice(j) : "验收通过后会记录为已完成。") : "确认演练验收通过？演练环境不会推送 main。",
      );
      break;
    case "prepareSingle":
    case "prepareReview": {
      const offer = JSON.parse(el.dataset.pins);
      const head = state.jobs.find(x => x.id === offer.members[0].id);
      if (!head || !head.waitingReview) return toast("验收列表已更新，请重新核对");
      if (await post("prepareReview", offer, head)) toast("正在核对最新 main，准备本机验收");
      break;
    }
    case "joinProject":
    case "confirmProjectJoin": {
      const peers=projectPeers(j);
      if(!peers.length) return toast("可联合验收的需求已变化，请刷新");
      if(op==="joinProject") askFor("confirmProjectJoin","合并 "+[j,...peers].map(x=>x.id).join("、")+" 的改动并重新验证。保留各自的分支。");
      else if(await post("joinProject",{members:[j,...peers].map(x=>({id:x.id,rev:x.rev}))},j)) toast("已排队联合验证");
      break;
    }
    case "updateProjectBase":
    case "redoProject":
    case "projectProduct":
    case "detachProject":
      if (await post(op,{parent:j.dependsOn},j) && op==="updateProjectBase") toast("已保留副本，正在排队迁移和复测");
      break;
    case "joinReview":
    case "confirmJoin": {
      const prior = state.jobs.find(x => x.kind === "nexus" && x.state === "review" && x.canBatch && x.sha === state.installed?.sha);
      if (!j.canBatch || !prior || j.state !== "staged") return toast("验收版本已变化，请刷新");
      if (op === "joinReview") {
        askFor("confirmJoin", "将 " + prior.id + " 和 " + j.id + " 一起测试并重新安装。原测试版的验收入口将失效。");
      } else {
        const members = [prior,j].map(x => ({id:x.id,rev:x.rev}));
        if (await post("batchReview", {members,main:state.main}, prior)) toast("已安排联合测试");
      }
      break;
    }
    case "splitReview":
      askFor("confirmSplit", "保留各自分支和仍有效的测试结果，改为单独验收。当前联合版将无法继续提交。");
      break;
    case "confirmSplit":
      if (await post("splitReview", {}, j)) toast("已拆分，可分别准备验收");
      break;
    case "rollback":
      askFor(
        "undoInstall",
        "将正常退出 Nexus、恢复备份并重新启动。只回退应用程序，保留当前数据。撤销本次验收。",
      );
      break;
    case "reinstall":
      askFor("again", "备份并替换当前 Nexus，重新启动并验收该版本。");
      break;
    case "undoInstall":
    case "again":
      if (await post(op === "undoInstall" ? "rollback" : "reinstall", {}, j))
        toast("已加入本机更新队列");
      break;
    case "recoverMerge":
      if (await post(op, {}, j)) toast("已恢复原提交，等待合并");
      break;
    case "detachDependency":
      if (await post(op, {parent:j.dependsOn}, j)) toast("已改为独立处理");
      break;
    case "rebase":
      if (await post("rebase", {}, j)) toast(j.batch?.partial ? "已返回待准备验收" : "已安排更新并复测");
      break;
    case "refresh":
      askFor(
        "renew",
        "保留旧工作目录，使用最新 main 和历次反馈重新开发、测试并验收。",
      );
      break;
    case "previewDelete": {
      if (sending || !j || j.state !== "cancelled") break;
      $("detailMessage").hidden = true;
      el.disabled = true;
      el.textContent = "正在核对文件和分支…";
      const plan = await post("previewDelete", {}, j);
      el.disabled = false;
      el.textContent = "彻底删除";
      if (!plan || !$("detail").open || activeJob()?.id !== j.id || activeJob()?.rev !== j.rev) break;
      $("confirm").innerHTML = deletionPreview(j, plan);
      const field = $("purgeId"), submit = $("confirm").querySelector('[data-do="purge"]');
      field.addEventListener("input", () => { submit.disabled = field.value !== j.id; });
      $("confirm").scrollIntoView({ block: "start" });
      field.focus({preventScroll:true});
      break;
    }
    case "purge": {
      const field = $("purgeId");
      if (sending || !j || !field || field.value !== j.id || j.state !== "cancelled") break;
      const options = { token:field.dataset.token, confirm:field.value,
        notion:!!$("trashNotion")?.checked, chats:!!$("deleteChats")?.checked };
      for (const input of $("confirm").querySelectorAll("input,button")) input.disabled = true;
      el.textContent = "正在删除…";
      const result = await post("purge", options, j);
      if (result) {
        if (current === j.id) $("detail").close();
        toast("已彻底删除 " + j.id + (result.notion ? " · Notion 已移至回收站" : "") +
          (result.chats ? " · 已删除 " + result.chats + " 个对话" : ""));
      }
      break;
    }
    case "cancel":
      $("confirm").replaceChildren();
      break;
    case "cancelTask":
      askFor("confirmCancel", "确认取消 " + j.id + "？将停止处理并移至「已取消」，保留历史记录和已有产物。取消后无法继续此需求。" +
        (j.kind === "nexus" ? "已安装的版本不会自动回退。" : ""));
      break;
    case "confirmCancel":
      if (await post("cancel", { confirm: j.id }, j)) {
        $("detail").close();
        toast(activeJob()?.stopRequested ? "正在取消，收尾后移至「已取消」" : "已取消 " + j.id + "，可在「已取消」查看");
      }
      break;
    case "ship":
      if (
        await post(
          "release",
          { text: $("number").value, confirm: "推送 main " + j.sha + batchLabel(j) },
          j,
        )
      )
        toast("已加入正式发布队列");
      break;
    case "deliver":
    case "note":
    case "supplement":
    case "feedback": {
      const text = $("feedback").value.trim();
      const files = intake.batch("feedback");
      if (!text && !files.length) {
        $("feedback").focus();
        return;
      }
      const extra = op==="supplement" ? {text,supplement:true} : {text};
      if (await post(op==="supplement"?"feedback":op, extra, j, files)) {
        files.clear();
        if (current === j.id && $("feedback")?.value.trim() === text) $("feedback").value = "";
        toast(op === "deliver" ? "已提交验收" : op === "note" ? "进展已保存" : "反馈已追加到原需求");
      }
      break;
    }
    case "approveBuild":
      if (j.buildReview && await post("approveBuild", {key:j.buildReview.key}, j))
        toast(activeJob()?.buildReview ? "构建改动已变化，请重新核对" : "已授权，进入测试队列");
      break;
    case "approve":
    case "retryPolicy":
    case "renew":
    case "pause":
    case "shelve":
    case "archive":
    case "restore":
    case "resume":
    case "repair":
    case "priority":
    case "reveal":
    case "folder":
    case "worktree":
    case "launch": {
      let action = { approve: "accept", renew: "refresh" }[op] || op;
      const extra = action === "accept" && j.kind!=="nexus" && j.workflow ? {confirm:deliveryConfirmation(j)} : {};
      if (await post(action, extra, j)) {
        if (has(action, "archive restore shelve")) $("detail").close();
        if (action === "shelve") toast(activeJob()?.stopRequested ? "正在搁置，收尾后移至「已搁置」" : "已移至「已搁置」，可随时恢复");
        if (action === "repair") toast("已带上诊断日志，在原需求排队返修");
        if (action === "retryPolicy") toast("已按当前权限继续原需求");
        if (action === "resume" && tab === "shelved") {
          tab = "all";
          renderJobs();
        }
        if (action === "accept") toast(j.kind === "nexus" ? "演练验收通过" : j.mergeQueue?"已验收，已加入本地合并队列":j.workflow?.delivery==="github"?"已排队复核并推送":"已完成");
        if (action === "launch") toast("已请求打开 Nexus");
      }
    }
  }
});
$("search").addEventListener("input", renderJobs);
$("history").addEventListener("submit", (e) => {
  e.preventDefault();
  if (!hist) return;
  hist.query = $("historyQ")?.value || "";
  hist.path = $("historyPath")?.value || "";
  hist.ref = $("historyRef")?.value || "";
  historySearch();
});
$("history").addEventListener("input", (e) => {
  if (!hist) return;
  if (e.target.id === "historyQ") hist.query = e.target.value;
  else if (e.target.id === "historyPath") hist.path = e.target.value;
  else if (e.target.id === "historyRef") hist.ref = e.target.value;
  else if (e.target.id === "historyComparePath") hist.comparePath = e.target.value;
});
$("history").addEventListener("click", (e) => {
  const el = e.target.closest("button[data-hist]");
  if (!el || !hist) return;
  const op = el.dataset.hist;
  if (op === "search") return;
  if (op === "from" || op === "to") {
    hist[op] = {source: el.dataset.source || "project", sha: el.dataset.sha || "", label: el.dataset.label || ""};
    if (!hist.comparePath && hist.path) hist.comparePath = hist.path;
    renderHistory();
  } else if (op === "file") {
    historyViewFile(el.dataset.source || "project", el.dataset.sha || "", el.dataset.path || "");
  } else if (op === "compare") {
    historyCompare();
  } else if (op === "retry") {
    historySearch();
  }
});
$("history").addEventListener("close", () => { hist = null; });
$("detail").addEventListener("close", () => {
  current = "";
  lastDialog = "";
});
for (const d of document.querySelectorAll("dialog"))
  d.addEventListener("click", (e) => {
    if (e.target === d) {
      let r = d.getBoundingClientRect();
      if (
        e.clientX < r.left ||
        e.clientY < r.top ||
        e.clientX > r.right ||
        e.clientY > r.bottom
      )
        d.close();
    }
  });
draftKey = selected === "nexus" ? "nexus-draft" : "project-draft-" + selected;
let nonce = localStorage.getItem(draftKey + "-nonce") || (selected === "nexus" && localStorage.getItem("nexus-nonce")) || crypto.randomUUID();
const input = $("prompt");
$("picker").innerHTML = intake.choose("prompt");
function resize() {
  input.style.height = "auto";
  input.style.height = Math.min(240, input.scrollHeight) + "px";
  input.style.overflowY = input.scrollHeight > 240 ? "auto" : "hidden";
}
input.value = localStorage.getItem(draftKey) || "";
input.addEventListener("input", () => {
  resize();
  localStorage.setItem(draftKey, input.value);
  nonce = crypto.randomUUID();
  localStorage.setItem(draftKey + "-nonce", nonce);
});
input.addEventListener("keydown", (e) => {
  if (!e.isComposing && e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
    e.preventDefault();
    $("composer").requestSubmit();
  }
});
$("composer").addEventListener("submit", async (e) => {
  e.preventDefault();
  let text = input.value.trim();
  const files = intake.batch("prompt");
  if (!text && !files.length) {
    input.focus();
    toast("请先写下需求或添加附件");
    return;
  }
  let n = nonce;
  const project = currentProject(), provider = $("taskAI").value;
  const ai = project.kind==="manual" ? {} : {provider, expectedProvider:provider||project.provider||state.settings.provider||"codex"};
  const result = await post("add", { project: selected, text, urgent, nonce: n, ...ai }, null, files);
  if (result) {
    files.clear();
    if (n === nonce) {
      draftProviders.delete(project.id);
      showTaskProvider(currentProject());
      input.value = "";
      input.dispatchEvent(new Event("input"));
      if (urgent) $("flag").click();
    }
    tab = "all";
    $("search").value = "";
    renderJobs();
    input.focus();
    toast(result.id + " 已加入队列");
  }
});
projectHome();
sync();
setInterval(updateTimers, 1000);
setInterval(() => {
  if (!document.hidden && !sending) sync();
}, 2200);
window.addEventListener("resize", resize);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) sync();
});
