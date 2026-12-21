// Exercise the same detail renderer in the source tree and the running UI snapshot.
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const code = fs.readFileSync(process.env.TEST_UI || path.join(__dirname, "../web/app.js"), "utf8");
function slice(start, end) {
  const from = code.indexOf(start), to = code.indexOf(end, from);
  assert.ok(from >= 0 && to > from);
  return code.slice(from, to);
}
const detail = {addEventListener(){}, querySelectorAll:()=>[]};
const state = {jobs:[], running:[], nextVersion:"1.4.1", projects:[{id:"p", name:"测试项目"}], main:"base", settings:{pause:false}};
const scope = {
  state, current:"N-003", lastDialog:"", projectFor:()=>state.projects[0], kinds:{nexus:"Nexus"},
  document:{getElementById:id=>id==="detail"?detail:null,querySelectorAll:()=>[]},
  ResizeObserver:class {observe(){}}
};
vm.runInNewContext([
  slice('"use strict";', 'document\n  .querySelectorAll'),
  slice('const info =', 'let state,'),
  slice('const activeJob =', 'const toastElement'),
  slice('function explainFailure(', 'function renderJobs('),
  slice('function previousConversations(', 'function prepare('),
].join("\n"),scope);

function render(fields={}, others=[]) {
  const at="2026-12-18T15:00:00+08:00";
  state.jobs=[{
    id:"N-003",kind:"nexus",project:"p",title:"任务标题",request:"需求原文<示例>",
    created:at,updated:at,feedback:[],events:[{state:"planning",at,msg:"内部记录"}],
    state:"coding",steps:["按计划执行"],checks:["实际验收条件"],notes:[],files:[],
    base:"base",sha:"", ...fields
  }, ...others];
  scope.renderDetail(true);
  return detail.innerHTML;
}
function ordered(html, ...terms) {
  let at=-1;
  for(const term of terms) {
    const idx=html.indexOf(term,at+1);
    assert.ok(idx>at,"缺失或顺序不对 "+term);
    at=idx;
  }
}
test("原文和最近补充先于进度，技术信息默认收起",()=>{
  const html=render({feedback:["旧要求","新要求"]});
  ordered(html,"任务标题","需求原文&lt;示例&gt;","新要求","当前进度",'aria-current="step">开发',"暂时无需你操作",
    "暂停任务","旧要求","执行计划与说明","项目、分支与版本","执行记录","内部记录");
  assert.doesNotMatch(html,/<details[^>]*\bopen\b|<示例>|需要你验收/);
  assert.match(html,/data-fold="plan"[^]*实际验收条件/);
  assert.equal(render({title:"完全相同",request:"完全相同"}).split("完全相同").length,2);
});
test("等待补充时只呈现一次问题，输入框直接可用",()=>{
  const html=render({state:"waiting",question:"请确认具体时间？"});
  ordered(html,"当前进度","需要你补充","请确认具体时间？",'id="feedback"',"补充并继续","暂停任务");
  assert.equal(html.split("请确认具体时间？").length,2);
  assert.doesNotMatch(html,/暂时无需你操作|data-fold="reply"/);
});
test("验收优先显示测试与安装结果，旧版本不能直接通过",()=>{
  state.installed={sha:"current"};
  const html=render({state:"review",passed:12,sha:"current"});
  ordered(html,"功能验收","12 项测试通过","签名已核验","本机已安装","本轮暂无验收截图","验收通过",
    'data-fold="reviewChecks"',"实际验收条件",'data-fold="implementation"','data-fold="reply"');
  for(const changes of [{base:"old"},{sha:"other"},{checksum:"different"},{testedSHA:"previous"}])
    assert.doesNotMatch(render({state:"review",passed:12,sha:"current",...changes}),/data-do="accept"/);
});
test("打包失败与历史拆解分开，实际失败环节优先",()=>{
  const failure={state:"error",passed:12,error:"compile command failed due to signal 6",resume:"verify"};
  ordered(render(failure),'aria-current="step">打包',"打包环节已停止","需要你处理","打包时编译器崩溃","重试当前环节");
  assert.match(render({...failure,events:[{state:"testing",at:"2026-12-18T15:01:00+08:00",msg:"正在测试"}]}),/aria-current="step">测试/);
  assert.doesNotMatch(render({...failure,passed:0,error:"未知错误"}),/aria-current="step"|拆解环节已停止/);
});
test("等待上一项安装验收时直接指向对应需求",()=>{
  const html=render({state:"staged"},[{kind:"nexus",id:"N-002",state:"review",title:"前一条"}]);
  ordered(html,"需要你先处理上一条需求","前一条",'data-job="N-002"',"查看待验收需求");
  assert.doesNotMatch(html,/暂时无需你操作/);
});
test("工作文稿与手动项目按自己的流程提示，已取消不显示决策",()=>{
  assert.match(render({kind:"work"}),/aria-current="step">撰写/);
  const manual=render({kind:"manual",state:"doing"});
  ordered(manual,"当前进度","记录进展或提交验收","提交验收");
  assert.doesNotMatch(manual,/aria-current="step">开发|自动测试/);
  assert.doesNotMatch(render({state:"cancelled",question:"旧问题"}),/需要你补充|旧问题|data-do="resume"|data-do="accept"/);
});

test("旧记录区分提交、自动返修、自动迁移和手动重试，不改写原始记录",()=>{
  const events = [
    ["inbox","需求已保存"], ["planning","Codex 正在拆解需求"], ["coding","Codex · 开发 · 第 2 轮"],
    ["testing","正在运行全部 Nexus 自动测试"], ["ready","测试或编译失败。交给 Codex 修复一次"],
    ["coding","Codex · 返修 · 第 3 轮"], ["verify","改动已提交到本地需求分支 · 2ff40bf8"],
    ["packaging","自动测试通过 589 项，正在构建本机测试版"],
    ["inbox","保留原版本，尝试将改动带到最新 main"], ["inbox","等待安装期间 main 更新，已安排迁移并复测"],
    ["error","需要处理 · 未找到文件"], ["verify","已重新排队"], ["coding","已请求暂停，等待当前环节停止"],
    ["paused","已暂停"], ["ready","已重新排队"], ["ready","无法识别的旧记录"]
  ].map(([state,msg])=>({at:"2026-12-18T15:51:44+08:00",state,msg}));
  const original=JSON.stringify(events);
  const html=render({events});
  ordered(html,"执行记录","手动 4 · 自动 11 · 未知 1",'data-history-filter="all" aria-pressed="true"',
    'data-origin="unknown"',"无法识别的旧记录",'data-origin="manual"',"继续任务，已重新排队",
    'data-origin="auto"',"已暂停",'data-origin="manual"',"已请求暂停","重试当前环节，已重新排队",
    "自动测试通过 589 项",'data-origin="auto"',"返修 · 第 3 轮",'data-origin="manual"',"需求已保存");
  assert.equal(JSON.stringify(events),original);
});

test("新记录优先使用实际来源，Notion 指令与后续自动执行分开",()=>{
  const events=[
    {origin:"notion",operation:"resume",fromState:"paused",msg:"已重新排队"},
    {origin:"auto",msg:"已恢复"},
    {origin:"local",operation:"note",msg:"Codex 正在拆解需求 <手写记录>"}
  ].map(e=>({...e,state:"ready",at:"2026-12-18T15:00:00+08:00"}));
  const html=render({events});
  ordered(html,"手动 2 · 自动 1",'data-origin="manual"',"记录进展 · Codex 正在拆解需求 &lt;手写记录&gt;",
    'data-origin="auto"',"已恢复",'data-origin="manual"',"Notion · 继续任务，已重新排队");
  assert.doesNotMatch(html,/旧记录按操作内容|<手写记录>/);
  assert.match(scope.historyFold({events},"manual"), /data-history-filter="manual" aria-pressed="true"[^]*data-view="manual"/);
  assert.match(scope.historyFold({events},"unknown"), /data-view="all"/);
});

test("连续的自动记录按手动操作分组，摘要显示结果，详情保留原文与倒序",()=>{
  const events = [
    ["local","inbox","需求已保存"],
    ["auto","testing","开始测试"],
    ["auto","packaging","自动测试通过 589 项，正在构建本机测试版"],
    ["auto","review","本机 Nexus 已更新并启动 · PID 61705"],
    ["local","accepted","已人工验收"],
    ["notion","ready","已补充要求，沿用当前任务"],
    ["auto","coding","开始返修"],
    ["auto","waiting","需要补充要求"]
  ].map(([origin,state,msg])=>({origin,state,msg,at:"2026-12-18T16:02:57+08:00"}));
  const html=scope.historyFold({events,rev:8},"all");
  assert.equal(html.match(/class="history-batch"/g).length,2);
  assert.doesNotMatch(html,/<details[^>]*\bopen\b/);
  ordered(html,"手动 3 · 自动 5",'data-fold="auto-7"',"需要补充要求","2 条","</summary>",
    "需要补充要求","开始返修","</details>","Notion · 已补充要求","已人工验收",
    'data-fold="auto-2"',"589 项测试通过，已安装并启动 Nexus","3 条","</summary>",
    "PID 61705","自动测试通过 589 项","开始测试","</details>","需求已保存");
  const next = {origin:"auto",state:"error",msg:"需要处理 · compile command failed due to signal 6",at:events[0].at};
  const updated=scope.historyFold({events:[...events.slice(1),next],rev:9},"auto");
  ordered(updated,'data-view="auto"','data-fold="auto-7"',"需要处理 · 编译器崩溃","3 条","</summary>");
});

test("单个自动步骤不重复，未知来源不被折进自动记录",()=>{
  const at="2026-12-18T15:00:00+08:00";
  const events=[{origin:"auto",msg:"执行 A"},{msg:"旧记录"},{origin:"auto",msg:"执行 B"}].map(e=>({...e,at}));
  const html=scope.historyFold({events},"all");
  assert.doesNotMatch(html,/history-batch/);
  ordered(html,"执行 B",'data-origin="unknown"',"旧记录","执行 A");
});

test("同一提交重复崩溃时优先返修，原代码复测为次选",()=>{
  const error="error: compile command failed due to signal 6\n<unsafe>";
  const fault={stage:"packaging",kind:"crash",count:2,sha:"aaaa"};
  const job={state:"error",passed:584,sha:"aaaa",error,resume:"verify",repairInfo:fault};
  const html=render(job);
  ordered(html,"打包环节已停止","打包时编译器崩溃","2 次","584 项","查看诊断日志",
          'data-do="repair"',"交给 Codex 返修",'data-do="resume"',"用原代码复测");
  assert.doesNotMatch(html,/重试当前环节|<unsafe>|data-do="accept"/);
  assert.match(html,/&lt;unsafe&gt;/);
  assert.doesNotMatch(render({...job,repairInfo:null,error:"Permission denied"}),/data-do="repair"/);
  const queued={state:"ready",diagnostic:error,fixes:2,buildFailure:fault};
  assert.match(render(queued),/打包时编译器崩溃，等待自动返修/);
  assert.match(render({...queued,manualRepair:true}),/等待 Codex 返修/);
  assert.doesNotMatch(render({...queued,manualRepair:true}),/自动返修/);
});

test("验收与内测发布分离，旧安装包记录不会重新出现按钮",()=>{
  const job={state:"review",sha:"2ea5eead00",passed:589,canBeta:true,betaError:"old"};
  state.installed={sha:job.sha};
  const html=render(job);
  ordered(html,"功能验收","签名已核验",'data-do="accept"');
  for(const status of ["review","accepted","published"])
    assert.doesNotMatch(render({...job,state:status,beta:{sha:job.sha,name:"old.dmg"}}),/内测|data-do="(beta|publishDistribution|revealBeta)"|old.dmg/);
});
test("内测需要单独确认，推送时不可取消，失败可复用安装包",()=>{
  vm.runInNewContext(slice("function distributionHTML(", "function projectDialog("),scope);
  const s={synced:"now",version:"1.13.4",main:"12345678abcd",jobs:[],settings:{}};
  const render=(d,op)=>scope.distributionHTML({...s,distribution:d},op);
  ordered(render({}),"main · v1.13.4 · 12345678","release/beta","GitHub 预发布","发布新内测版");
  assert.doesNotMatch(render({}),/data-do="publishDistribution"/);
  ordered(render({},"publishDistribution"),"确认向所有人公开安装包","确认打包并发布","取消");
  assert.match(render({busy:true}),/stopDistribution/);
  assert.doesNotMatch(render({busy:true,locked:true}),/stopDistribution|publishDistribution/);
  const d={failed:true,sha:s.main,tag:"v1.13.4-beta.1",artifact:{name:"test",sha256:"ab",size:100,passed:1},message:"失败",error:"<err>"};
  ordered(render(d),"&lt;err&gt;","继续发布原安装包","另发新版本");
  assert.doesNotMatch(render({...d,sha:"old"}),/继续发布原安装包/);
  assert.match(render({...d,failed:false,link:"https://github.com/test"}),/前往 GitHub 下载/);
  s.jobs=[{kind:"nexus",state:"packaging"}];
  assert.doesNotMatch(render({},"publishDistribution"),/data-do="publishDistribution"/);
});

test("写入占用展示接续操作，继续保留原对话入口",()=>{
  const error="thread/resume · thread 01a28815-f8e1-7e10-a5e6-f8ac99be3b70 already has an active writer";
  const html=render({state:"error",error,resume:"ready"});
  ordered(html,"原 Codex 对话被占用","补充已保存","查看原始日志",'data-do="resume"',"接续处理");
  const active=render({conversation:{id:"new-0123456789"},priorConversations:[{id:"old-9876543210"}]});
  ordered(active,'data-thread="new-0123456789"',"在 Codex 打开",'data-thread="old-9876543210"',"打开原对话");
});

test("构建授权展示实际差异，普通补充与旧权限提示分开",()=>{
  const fields={state:"waiting",question:"需要本机权限"};
  const html=render({...fields,buildReview:{files:["Scripts/build-app.sh"],preview:"+echo <risk>"}});
  ordered(html,"待授权","需要你授权构建改动","Scripts/build-app.sh","查看构建差异","&lt;risk&gt;","授权并继续");
  assert.doesNotMatch(html,/data-do="retryPolicy"|<risk>|data-do="accept"|data-do="ship"/);
  assert.match(render(fields),/data-do="retryPolicy"/);
  assert.doesNotMatch(render({...fields,kind:"dev"}),/data-do="retryPolicy"/);
  assert.doesNotMatch(render({...fields,state:"cancelled",buildReview:{}}),/data-do="approveBuild"/);
});

test("只有已取消并完成收尾的详情允许预览删除", () => {
  for (const kind of ["manual","work","dev","nexus"]) {
    const html = render({state:"cancelled",kind});
    assert.match(html, /data-do="previewDelete">彻底删除/);
    assert.doesNotMatch(html, /data-do="purge"/);
  }
  for (const state of ["shelved","published","coding","archived","accepted","paused"]) {
    assert.doesNotMatch(render({state}), /data-do="previewDelete"/);
  }
  assert.doesNotMatch(render({state:"cancelled",stopRequested:"cancelled"}), /data-do="previewDelete"/);
});

test("预览明确未提交风险，折叠路径，关联项默认保留，确认按钮默认禁用", () => {
  const text = scope.deletionPreview({id:"N-001",kind:"nexus"}, {
    attachments:2, dmgs:1, dirty:3, bytes:2097152, notion:true, canTrash:true, chats:2, canDeleteChats:true,
    token:"abc", items:[{title:"安装备份",path:"/tmp/<test>",bytes:2048}],
    branches:[{name:"codex/nexus-n-001-r2",title:"本地分支",dirty:3,files:["<script>"],sha:"abc"}]
  });
  for (const word of ["2 MB","3 个文件尚未提交","codex/nexus-n-001-r2","2 个附件","安装备份",
                     "输入 <b>N-001","默认保留","trashNotion","deleteChats","先删接续对话，再删原对话","&lt;script&gt;"])
    assert.ok(text.includes(word), word);
  assert.doesNotMatch(text, / checked|<script>|<details[^>]* open/);
  assert.match(text, /data-do="purge" disabled/);
});

test("Nexus 本机验收直接合并，标明即将创建的标签，演练与其他项目不发布", () => {
  const j = {state:"review", passed:12, sha:"current"};
  state.installed = {sha:"current"};
  const html = render(j);
  ordered(html, "功能验收", "GitHub main", "v1.4.1", "验收通过并合并 main");
  assert.doesNotMatch(html, /单独确认推送|data-do="prepare"/);
  for (const kind of ["manual","work","dev"])
    assert.doesNotMatch(render({...j,kind}), /验收通过并合并|GitHub main/);
  state.demo = true;
  try {
    assert.doesNotMatch(render(j), /验收通过并合并|GitHub main/);
    assert.doesNotMatch(render({...j,state:"accepted"}), /data-do="prepare"/);
  } finally { state.demo = false; }
  assert.match(render({...j,state:"release",number:"1.4.1"}), /等待复测并合并 main · v1.4.1/);
  assert.match(render({...j,state:"accepted",error:"复测失败"}), /重试合并/);
  assert.match(render({...j,state:"accepted",base:"old",releaseSHA:"base"}), /复核发布/);
});
test("发布完成按最近一轮记录还原实际排队、复核和推送耗时",()=>{
  const events=[
    ["release","20:00:00","上次尝试"],["accepted","20:02:01","失败"],
    ["release","22:06:33","授权"],["releasing","22:10:02","开始"],
    ["releasing","22:10:04","复测"],["releasing","22:12:42","发布复测 599 项通过"],
    ["published","22:12:55","已发布"],["published","22:14:05","后续记录"]
  ].map(([state,at,msg])=>({at:"2026-12-18T"+at+"+08:00",state,msg,origin:"auto"}));
  assert.match(render({state:"published",number:"1.13.3",events}),/发布用时 6:22 · 排队 3:29 · 复核 2:40 · 推送 0:13/);
  assert.doesNotMatch(render({state:"published",number:"1.13.3",events:events.slice(3)}),/发布用时|NaN/);
  const live=render({state:"releasing",events:events.slice(0,5),passed:599,
    testProgress:{phase:"test",current:123,cached:true}});
  assert.match(live,/已复用编译结果 · 全量复测已通过 123\/599 项/);
  assert.match(live,/data-start="2026-12-18T22:06:33\+08:00"/);
});
test("依赖分支只显示前置入口，不误提示重做或允许提前验收",()=>{
  const parent={kind:"nexus",id:"N-002",state:"review",title:"前置任务"};
  const j={state:"staged",dependsOn:parent.id,base:"parent",sha:"child",passed:601};
  const html=render(j,[parent]);
  ordered(html,"等待合入","已通过构建，等待 N-002 合入 main 后核对",'data-job="N-002"',"前置需求");
  assert.doesNotMatch(html,/data-do="(accept|rebase|refresh)"|更新并复测/);
  assert.match(render({...j,state:"inbox",carry:{}},[parent]),/等待前置/);
  assert.match(render(j,[{...parent,state:"cancelled"}]),/data-do="detachDependency"/);
  assert.match(render(j,[]),/前置需求已移除/);
});
test("迁移时展示冲突文件，旧失败记录保留恢复入口",()=>{
  const html=render({state:"coding",carry:{},conflicts:["Sources/Settings.swift","README.md"]});
  ordered(html,"合并中","Codex 正在合并 · 2 个冲突文件","查看冲突文件","Sources/Settings.swift","README.md");
  assert.match(render({state:"waiting",canRecoverMerge:true}),/data-do="recoverMerge"/);
});

test("本机验收先展示实拍，原文和检查步骤分开，默认收起长说明",()=>{
  state.installed={sha:"current"};
  const j={sha:"current",state:"review",summary:"合并细节和测试说明",passed:616,
    reviewShots:[{name:"笔记和会议纪要.jpg",id:"a".repeat(32)},{name:"<速记>.png",id:"b".repeat(32)}]};
  const html=render(j);
  ordered(html,"功能验收","616 项测试通过","本机已安装","笔记和会议纪要","&lt;速记&gt;",'data-preview="/api/attachment/N-003/',
    "验收通过并合并 main",'data-fold="reviewChecks"',"验收说明","实际验收条件",
    'data-fold="implementation"',"合并细节和测试说明","需求原文");
  assert.doesNotMatch(html,/<速记>|<details[^>]*\bopen\b/);
  assert.equal(html.split("合并细节和测试说明").length,2);
  for(const changes of [{base:"old"},{sha:"other"},{state:"testing"},{state:"accepted"}])
    assert.doesNotMatch(render({...j,...changes}),/review-gallery|本机实拍/);
  const plain=render({...j,reviewShots:undefined,attachments:[{name:"需求参考图.png"}]});
  assert.doesNotMatch(plain,/review-gallery|本机实拍/);
  ordered(plain,"功能验收","本轮暂无验收截图","验收通过并合并 main",'data-fold="reviewChecks"',"验收说明","实际验收条件");
});

test("已排队的更新说明原因，复用结果仍要人工验收",()=>{
  const parent={kind:"nexus",id:"N-002",state:"review",title:"前置任务"};
  const child={state:"packready",dependsOn:parent.id,base:"old",mainWait:parent.id,passed:601};
  assert.match(render(child,[parent]),/601 项测试已通过，等 N-002 合入后再打包/);
  assert.match(render(child,[{...parent,state:"paused"}]),/data-do="detachDependency"/);
  const waiting=render({state:"staged",mainWait:"N-002",base:"old",passed:620});
  assert.match(waiting,/等待更新/);
  assert.match(waiting,/等 N-002/);
  assert.doesNotMatch(waiting,/需要你确认更新|data-do="accept"/);
  state.installed={sha:"new"};
  const review=render({state:"review",sha:"new",reused:["测试结果","签名包"],passed:620});
  assert.match(review,/已复用测试结果、签名包/);
  assert.match(review,/data-do="accept"/);
});

test("联合验收完整显示成员，只能整批确认，可单独反馈，失效成员阻止提交",()=>{
  state.installed={sha:"two"};
  const batch={ids:["N-003","N-009"],key:"batch"};
  const second={id:"N-009",title:"精简名称<示例>",checks:["核对名称"],state:"review",batch,sha:"two"};
  const fields={state:"review",passed:12,sha:"two",batch};
  const html=render(fields,[second]);
  ordered(html,"同一测试版","任务标题","精简名称&lt;示例&gt;","联合验收","全部通过并合并 main","实际验收条件","核对名称","单独反馈","拆分并退回 N-003","拆分验收");
  assert.equal(html.match(/data-do="accept"/g).length,1);
  assert.doesNotMatch(html,/data-do="(archive|cancelTask|refresh|shelve)"/);
  assert.doesNotMatch(render(fields,[{...second,sha:"one"}]),/data-do="accept"/);
  assert.doesNotMatch(render(fields),/data-do="accept"/);
  assert.doesNotMatch(render({...fields,base:"old"},[second]),/data-do="accept"/);
  assert.doesNotMatch(render({...fields,state:"release",accepted:"two"},[second]),/data-do="splitReview"/);
});

test("已合入的并行需求只显示来源，不再要求联合发布",()=>{
  state.installed={sha:"local"};
  const prior={id:"N-001",kind:"nexus",state:"published",releaseSHA:"base",updated:"2026-12-18T15:20:00+08:00"};
  const html=render({state:"review",passed:20,sha:"local",autoRebases:1}, [prior]);
  assert.match(html,/基于 N-001 合入后的版本。本次只提交 N-003/);
  assert.doesNotMatch(html,/全部通过并合并 main/);
  const live={...prior,state:"review",sha:"local",canBatch:true};
  assert.match(render({state:"staged",canBatch:true},[live]),/与 N-001 一起验收/);
  assert.doesNotMatch(render({state:"staged",canBatch:false},[live]),/一起验收/);
});

test("独立测试完成后详情只允许准备本机版本，未安装不能验收通过",()=>{
  const job={state:"packready",passed:630,waitingReview:true,sha:"candidate",rev:9};
  state.reviewPrep={groups:[[{id:"N-003",sha:job.sha,rev:job.rev}]],hold:""};
  try {
    const html=render(job);
    ordered(html,"待准备验收","630 项测试通过","准备本机验收","沿用本轮测试结果",'data-do="prepareReview"',"打包并安装");
    assert.doesNotMatch(html,/data-do="accept"|签名已核验/);
    state.reviewPrep.hold="调度已暂停";
    assert.doesNotMatch(render(job),/data-do="prepareReview"/);
    state.reviewPrep.hold="";
    assert.match(render({...job,base:"old"}),/先更新到最新 main/);
  } finally { delete state.reviewPrep; }
});

test("通用发布确认锁定仓库、版本和每个成员，未开启测试不显示通过",()=>{
  const j={kind:"dev",project:"p",state:"review",sha:"abc",destination:"sample/repo",number:"0.1.2",
    workflow:{base:"github",delivery:"github",tag:true,joint:true},batch:{ids:["D-001","D-002"]}};
  assert.equal(scope.deliveryConfirmation(j),"github abc sample/repo v0.1.2 D-001、D-002");
  assert.doesNotMatch(scope.progressLine(j,false),/测试通过|已安装/);
  assert.match(scope.progressLine({...j,state:"releasing"},false),/sample\/repo/);
  assert.equal(scope.deliveryConfirmation({...j,batch:null,workflow:{delivery:"main"}}),"main abc");
});

test("联合验收允许逐条打回，确认绑定精确成员、版本和提交",()=>{
  state.installed={sha:"reviewed",hash:"hash"};
  const common={state:"review",kind:"nexus",sha:"reviewed",testedSHA:"reviewed",passed:123,checksum:"hash",
    batch:{key:"batch",ids:["N-003","N-004"]},rev:1,files:["Common.swift"]};
  const html=render({...common,batchSource:{sha:"a"}},[{...common,id:"N-004",title:"项目<一>",batchSource:{sha:"b"}}]);
  ordered(html,"部分验收","全部通过并合并 main");
  const snap={rows:state.jobs,job:state.jobs[0],number:state.nextVersion,main:"base"};
  const panel=scope.partialMarkup(snap);
  ordered(panel,"部分验收","N-003 打回","N-003 打回原因","项目&lt;一&gt;","不重新打包","仍保留含打回项");
  for(const invalid of [{},{"N-003":" "},{"N-003":"a","N-004":"b"}])
    assert.ok(scope.partialDecision(snap,invalid).problem);
  const picked=scope.partialDecision(snap,{"N-003":"有问题"});
  assert.equal(picked.problem,"");
  assert.match(picked.caution,/同一文件/);
  assert.deepEqual(JSON.parse(JSON.stringify(picked.payload)),{
    main:"base", members:[["N-003",1,"a"],["N-004",1,"b"]],returns:{"N-003":"有问题"},
    confirm:"合并 main reviewed v1.4.1 · 通过 N-004 · 打回 N-003"
  });
  state.jobs[1].dependsOn="N-003";
  assert.match(scope.partialDecision(snap,{"N-003":"有问题"}).problem,/N-004 依赖 N-003/);
  assert.match(scope.dependencyNotice([state.jobs[0]]),/N-004 依赖 N-003/);
  state.jobs[1].state="cancelled";
  assert.equal(scope.dependencyNotice([state.jobs[0]]),"");
});
test("部分保留含实测项时只确认重新安装，打回实测项则保留原合并路径",()=>{
  const rows=[{id:"N-003",rev:1,runtimeKind:"external",batchSource:{sha:"a"}},
    {id:"N-004",rev:2,batchSource:{sha:"b"}}];
  const snap={rows,job:{sha:"mixed"},main:"base",number:"1.4.1"};
  for (const verified of [false,true]) {
    rows[0].runtimeVerified=verified;
    const choice=scope.partialDecision(snap,{"N-004":"错误"});
    assert.equal(choice.problem,"");
    assert.equal(choice.payload.confirm,"重新实测 mixed · 保留 N-003 · 打回 N-004");
    assert.match(choice.notice,/重新.*安装/);
    assert.doesNotMatch(choice.submit,/合并/);
    assert.doesNotMatch(scope.partialMarkup(snap),/不重新打包/);
    const direct=scope.partialDecision(snap,{"N-003":"错误"});
    assert.match(direct.payload.confirm,/合并 main mixed v1.4.1/);
    assert.match(direct.submit,/合并 main/);
  }
});

test("部分验收后不提供原混合包的安装和回退操作",()=>{
  state.installed={sha:"reviewed"};
  const html=render({state:"accepted",sha:"subset",accepted:"subset",number:"1.0.1",
    batch:{key:"sub",ids:["N-003"],partial:{reviewed:"reviewed",rejected:["N-001"]}}});
  ordered(html,"部分验收 · 通过 1 项","已打回 N-001","本机仍是包含打回项的测试版");
  assert.doesNotMatch(html,/data-do="(reinstall|rollback|reveal|launch|partialReview|accept)"/);
});

test("交接保留原对话，仅给 Codex 记录提供打开入口，执行和同步中禁止更换",()=>{
  state.providers=[{id:"codex",name:"Codex",installed:true,images:true},
    {id:"codebuddy",name:"CodeBuddy",installed:true,images:false}];
  const task={state:"paused",resume:"ready",provider:"codebuddy",handoff:{source:"Codex"},
    conversation:{provider:"codebuddy",id:"new-session",model:"demo-model"},
    priorConversations:[{id:"old-session"}]};
  try {
    const html=render(task);
    assert.match(html,/执行 AI · CodeBuddy/);
    assert.match(html,/data-do="prepareProvider"/);
    ordered(html,"AI 交接与对话","当前 · CodeBuddy","demo-model","历史 · Codex","在 Codex 打开");
    assert.equal(html.split("在 Codex 打开").length,2);
    assert.doesNotMatch(render({...task,state:"coding"}),/data-do="prepareProvider"/);
    assert.doesNotMatch(render({...task,accepted:"sha"}),/data-do="prepareProvider"/);
    state.chatSync=["N-003"];
    assert.doesNotMatch(render(task),/data-do="prepareProvider"/);
  } finally {
    delete state.chatSync;
    delete state.providers;
  }
});

test("单条需求展示当前模型并可切换，受限状态不提供入口",()=>{
  state.providers=[{id:"codex",name:"Codex",installed:true,images:true,defaultModel:"default",
      models:[{id:"default",name:"默认模型"},{id:"gpt-5.1-codex",name:"GPT-5.1 Codex"}]},
    {id:"codebuddy",name:"CodeBuddy",installed:true,images:false,defaultModel:"default",
      models:[{id:"default",name:"默认模型"},{id:"gpt-5",name:"GPT-5"}]}];
  try {
    const task={state:"paused",resume:"ready",provider:"codebuddy",model:"gpt-5",
      conversation:{provider:"codebuddy",id:"new-session",model:"gpt-5"},
      modelHistory:[{at:"2026-12-18T15:00:00+08:00",fromName:"默认模型",toName:"GPT-5",stage:"paused"}]};
    const html=render(task);
    assert.match(html,/执行 AI · CodeBuddy · 模型 · GPT-5/);
    assert.match(html,/data-do="prepareModel"/);
    assert.match(html,/模型切换记录 · 1 次/);
    assert.doesNotMatch(render({...task,state:"coding"}),/data-do="prepareModel"/);
    assert.doesNotMatch(render({...task,accepted:"sha"}),/data-do="prepareModel"/);
    state.chatSync=["N-003"];
    assert.doesNotMatch(render(task),/data-do="prepareModel"/);
    const panel=scope.modelPanel(task);
    assert.match(panel,/value="default"/);
    assert.match(panel,/value="gpt-5" selected/);
    assert.match(panel,/data-do="switchModel"/);
    assert.match(panel,/不会自动切换到其他模型或 AI/);
    const prefs=scope.providerSettings({provider:"codebuddy",providerLimits:{}});
    assert.match(prefs,/data-pool-model="codebuddy"/);
  } finally {
    delete state.chatSync;
    delete state.providers;
  }
});
test("AI 下拉框从接入模块生成，未安装或不支持已有图片时禁止选择",()=>{
  state.providers=[{id:"codex",name:"Codex",installed:true,images:true},
    {id:"example",name:"Other <AI>",installed:true,images:false},
    {id:"missing",name:"Missing",installed:false}];
  try {
    const html=scope.handoffPanel({attachments:[{type:"image/png"}]});
    assert.match(html,/value="example" disabled>Other &lt;AI&gt; · 不支持图片/);
    assert.match(html,/value="missing" disabled>Missing · 未安装/);
    assert.doesNotMatch(html,/value="codex"/);
    const prefs=scope.providerSettings({provider:"example",providerLimits:{example:1}});
    assert.match(prefs,/data-pool-on="example" checked/);
    assert.match(prefs,/data-pool-limit="example"[^]*?value="1" selected/);
    assert.match(prefs,/data-ai="missing" disabled/);
  } finally { delete state.providers; }
});

test("调度设置包含调度 AI 与执行 AI 池，池内每个 AI 可配模型和并行数",()=>{
  state.providers=[{id:"codex",name:"Codex",installed:true,images:true,
      models:[{id:"gpt-6.3-astra",name:"GPT-6.3-Astra"},{id:"gpt-6.2-sol",name:"GPT-6.2-Sol"}]},
    {id:"codebuddy",name:"CodeBuddy",installed:true,images:false,
      models:[{id:"hy4std",name:"hy4std"},{id:"exec-m",name:"exec-m"}]},
    {id:"dsh",name:"DeepSeek Harness",installed:true,images:false,
      models:[{id:"deepseek-flash",name:"deepseek-flash"},{id:"deepseek-v4-pro",name:"deepseek-v4-pro"}]}];
  try {
    const html=scope.providerSettings({provider:"codebuddy",executeModel:"exec-m",
      dispatchProvider:"dsh",dispatchModel:"route-m",providerLimits:{codebuddy:1}});
    ordered(html,"调度 AI",'id="dispatchAI"','id="dispatchModel"','value="route-m"',
      "执行 AI 池",'data-pool-row="codex"','data-pool-row="codebuddy"','data-pool-row="dsh"');
    assert.match(html,/id="dispatchAI"[^]*?value="dsh" selected/);
    assert.match(html,/id="dispatchModel"[^]*?<option value=""[^>]*>CLI 默认<\/option>/);
    assert.match(html,/id="dispatchModel"[^]*?<option value="deepseek-flash"/);
    assert.match(html,/id="dispatchModel"[^]*?<option value="deepseek-v4-pro"/);
    assert.match(html,/id="dispatchModel"[^]*?<option value="route-m" selected>route-m（当前配置）<\/option>/);
    assert.match(html,/data-pool-row="codebuddy"[^]*?data-pool-on="codebuddy" checked/);
    assert.match(html,/data-pool-model="codebuddy"[^]*?<option value="hy4std"/);
    assert.match(html,/data-pool-model="codebuddy"[^]*?<option value="exec-m" selected>exec-m<\/option>/);
    assert.match(html,/data-pool-limit="codebuddy"[^]*?value="1" selected/);
    assert.doesNotMatch(html,/data-pool-row="codex"[^]*?data-pool-on="codex" checked/);
    assert.match(html,/直接指定池内 AI/);
    const full=scope.providerSettings({executePool:[
      {provider:"codex",model:"codex-m",limit:2},{provider:"codebuddy",model:"",limit:3}],
      dispatchProvider:"codebuddy"});
    assert.match(full,/data-pool-row="codex"[^]*?data-pool-on="codex" checked[^]*?<option value="codex-m" selected>codex-m（当前配置）<\/option>[^]*?data-pool-limit="codex"[^]*?value="2" selected/);
    assert.match(full,/data-pool-row="codebuddy"[^]*?data-pool-on="codebuddy" checked[^]*?<option value="" selected>CLI 默认<\/option>[^]*?data-pool-limit="codebuddy"[^]*?value="3" selected/);
    assert.match(scope.modelOptions("codex","gpt-6.2-sol"),/<option value=""[^>]*>CLI 默认<\/option>[^]*?<option value="gpt-6.3-astra">GPT-6.3-Astra<\/option>[^]*?<option value="gpt-6.2-sol" selected>GPT-6.2-Sol<\/option>/);
  } finally { delete state.providers; }
});

test("项目配置可覆盖调度 AI，并从全局执行池限定本项目子集与覆盖模型并行",()=>{
  state.providers=[{id:"codex",name:"Codex",installed:true,images:true,
      models:[{id:"gpt-6.3-astra",name:"GPT-6.3-Astra"}]},
    {id:"codebuddy",name:"CodeBuddy",installed:true,images:false,
      models:[{id:"hy4std",name:"hy4std"}]},
    {id:"dsh",name:"DeepSeek Harness",installed:true,images:false,
      models:[{id:"deepseek-flash",name:"deepseek-flash"}]}];
  state.settings={pause:false,executePool:[{provider:"codex",model:"exec-m",limit:1},
    {provider:"codebuddy",model:"",limit:2}],dispatchProvider:"codebuddy",dispatchModel:"route-global"};
  try {
    const html=scope.projectAISelect("dsh","p-route",{executePool:[
      {provider:"codebuddy",model:"proj-model",limit:2}]});
    assert.match(html,/id="projectDispatchAI"[^]*?value="dsh" selected/);
    assert.match(html,/id="projectDispatchModel"[^]*?<option value=""[^>]*>CLI 默认<\/option>/);
    assert.match(html,/id="projectDispatchModel"[^]*?<option value="deepseek-flash"/);
    assert.match(html,/id="projectDispatchModel"[^]*?<option value="p-route" selected>p-route（当前配置）<\/option>/);
    assert.match(html,/data-project-pool="codex"(?![^>]*checked)/);
    assert.match(html,/data-project-pool="codebuddy" checked/);
    assert.match(html,/data-project-model="codebuddy"[^]*?<option value="proj-model" selected>proj-model（当前配置）<\/option>/);
    assert.match(html,/data-project-limit="codebuddy"[^]*?value="2" selected/);
    assert.match(html,/data-project-model="codex"[^]*?<option value="" selected>跟随全局 · exec-m<\/option>/);
    const inherited=scope.projectAISelect("","",null);
    assert.match(inherited,/id="projectDispatchAI"[^]*?value="" selected>跟随全局 · CodeBuddy/);
    assert.match(inherited,/id="projectDispatchModel"[^]*?<option value="" selected>跟随全局 · route-global<\/option>/);
    assert.match(inherited,/data-project-pool="codex"(?![^>]*checked)/);
    assert.match(inherited,/data-project-pool="codebuddy"(?![^>]*checked)/);
    const globalOnly=scope.projectAISelect("dsh","route-m",null,true);
    assert.match(globalOnly,/执行 AI 跟随全局执行池/);
    assert.doesNotMatch(globalOnly,/data-project-pool/);
  } finally { delete state.providers; state.settings={pause:false}; }
});

test("待分派任务说明调度与执行分工，已分派展示调度来源",()=>{
  state.providers=[{id:"codex",name:"Codex",installed:true,images:true},
    {id:"codebuddy",name:"CodeBuddy",installed:true,images:false}];
  state.settings={pause:false,provider:"codex",dispatchProvider:"codebuddy"};
  try {
    const pending=render({state:"inbox",dispatchPending:true,provider:"codex"});
    assert.match(pending,/调度 AI · CodeBuddy · 等待分派执行 AI/);
    assert.match(pending,/待分派/);
    assert.match(pending,/等待调度 AI 分派执行 AI/);
    state.dispatching=["N-003"];
    const routing=render({state:"inbox",dispatchPending:true,provider:"codex"});
    assert.match(routing,/分派中/);
    assert.match(routing,/调度 AI 正在决定执行 AI/);
    state.dispatching=[];
    const routed=render({state:"inbox",provider:"codex",model:"exec-m",
      dispatchBy:"codebuddy",dispatchReason:"适合代码修改"});
    assert.match(routed,/执行 AI · Codex · 模型 · exec-m · 由 CodeBuddy 分派 · 适合代码修改/);
  } finally { delete state.dispatching; delete state.providers; state.settings={pause:false}; }
});

test("默认模型可单独保留，切换后不会误用上一模型的连接测试结果",()=>{
  state.providers=[{id:"codebuddy",name:"CodeBuddy",installed:true,models:[{id:"a"},{id:"b"}]},
    {id:"dsh",name:"DeepSeek Harness",installed:true,models:[{id:"flash"},{id:"pro"}]}];
  state.probes={dsh:{model:"flash",ok:true,message:"连接测试通过"}};
  try {
    const settings={executePool:[{provider:"codebuddy",model:"b",limit:1}],providerModels:{dsh:"pro"}};
    const html=scope.providerSettings(settings);
    assert.match(html,/data-pool-model="dsh"[^]*?value="pro" selected/);
    assert.doesNotMatch(html,/data-pool-on="dsh" checked|连接测试通过/);
    assert.equal(scope.modelStatus(state.providers[1],"flash",false),"连接测试通过");
    assert.equal(scope.modelStatus(state.providers[1],"pro",false),"此模型未测试");
    assert.equal(scope.modelStatus(state.providers[1],"pro",true),"正在测试…");
  } finally {delete state.providers; delete state.probes;}
});

test("本地合并排队、预检及冲突复测在任务卡可见",()=>{
  const task={kind:"dev",state:"review",sha:"abc",mergeQueue:true,workflow:{delivery:"main",base:"main"}};
  const review=render({...task,mainCheck:{stale:true,head:"1234567890",files:["web/app.js","<x>"]}});
  assert.match(review,/交给 AI 解决冲突并复测/);
  assert.match(review,/&lt;x&gt;/);
  assert.match(review,/验收通过并排队合并/);
  const queued=render({...task,state:"release",mergePosition:2});
  assert.match(queued,/队列第 2 位/);
  assert.doesNotMatch(queued,/undefined \/ main/);
  const blocked=render({...task,state:"release",mainCheck:{problem:"本地 main 有改动"}});
  assert.match(blocked,/本地 main 有改动/);
  assert.doesNotMatch(blocked,/暂时无需你操作/);
  assert.match(render({...task,needsRecheck:true}),/请重新验收合并结果/);
});

test("Nexus 基线改变显示冲突范围，保留重新验收要求",()=>{
  const html=render({state:"review",base:"previous",sha:"tested",mainCheck:{head:"base",sha:"tested",files:["Sources/Widget.swift"]}});
  assert.match(html,/交给 AI 解决冲突并复测/);
  assert.match(html,/Sources\/Widget.swift/);
  assert.match(html,/重新验收/);
  assert.doesNotMatch(html,/data-do="accept"/);
});

test("外部数据未核对时先实测，原需求仍能退回",()=>{
  state.installed={sha:"installed"};
  const job={state:"review",sha:"installed",passed:670,reviewPolicy:1,runtimeKind:"caldav",runtimeVerified:false};
  const pending=render(job);
  assert.match(pending,/data-do="runtimeCheck"/);
  assert.match(pending,/data-do="feedback"/);
  assert.doesNotMatch(pending,/data-do="accept"/);
  const confirmed=render({...job,runtimeVerified:true});
  assert.match(confirmed,/已实测/);
  assert.match(confirmed,/data-do="accept"/);
  const diagnosis=render({state:"ready",needsDiagnosis:true,returnCount:2,reviewPolicy:1});
  assert.match(diagnosis,/根因复查/);
});
