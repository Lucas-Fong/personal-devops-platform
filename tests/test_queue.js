// Render the real queue and its counters against shuffled, cross-project records.
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const js = fs.readFileSync(process.env.TEST_UI || path.join(__dirname,"../web/app.js"), "utf8");
const slice = (a,b) => js.slice(js.indexOf(a),js.indexOf(b,js.indexOf(a)));
const fields = {scope:{setAttribute(){}}, filters:{}, jobs:{}, archives:{classList:{toggle(){}}}, search:{}};
const state = {projects:[{id:"p",name:"项目甲"},{id:"q",name:"项目乙"}],settings:{},running:[]};
const ui = {state, selected:"p", projectFor:id=>state.projects.find(p=>p.id===id),
  document:{getElementById:id=>fields[id],querySelectorAll:()=>[]}};
vm.runInNewContext([
  slice('"use strict";','document\n  .querySelectorAll'),
  slice('const info =','let state,'),
  slice('const activeJob =','const toastElement'),
  slice('function buildLanes(', 'function explainFailure('),
  slice('function explainFailure(', 'function prefs('),
].join("\n"),ui);
function job(id,status,extra={}) {
  const at = "2026-12-18T10:10:00+08:00";
  return {id, state:status, created:at, updated:at, kind:"nexus", project:"p", title:id,
    request:"需求", feedback:[], events:[{at,msg:"已记录"}], ...extra};
}
function render(jobs,tab="all",q="",allProjects=false){
  Object.assign(ui,{tab,allProjects});
  state.jobs=jobs;
  fields.search.value=q;
  ui.renderJobs();
  const tabs=fields.filters.innerHTML, html=fields.jobs.innerHTML;
  const counts=Object.fromEntries([...tabs.matchAll(/data-tab="(\w+)"[^>]*>[^<]+<b[^>]*>(\d+)/g)].map(m=>[m[1],+m[2]]));
  const ids=[...html.matchAll(/data-job="([^"]+)"/g)].map(m=>m[1]);
  return {counts,ids,html};
}
test("队列状态分组优先于置顶，所有状态的筛选数和列表一致",()=>{
  const groups = {
    pending:"todo inbox ready verify packready staged rollback release",
    active:"planning coding testing packaging installing rollingback releasing doing",
    attention:"waiting paused error", review:"review accepted", done:"done published",
    shelved:"shelved",cancelled:"cancelled",archived:"archived"
  };
  const jobs=Object.values(groups).join(" ").split(" ").reverse().map(s=>job(s,s,{priority:s==="accepted"}));
  const before=JSON.stringify(jobs);
  const {counts,ids}=render(jobs);
  assert.deepEqual(Object.keys(counts),["review","attention","active","pending","all","done","shelved","cancelled"]);
  const queue=[];
  for (const [group,members] of Object.entries(groups)) {
    const items=render(jobs,group).ids;
    assert.deepEqual(items.slice().sort(),members.split(" ").sort());
    if (group!=="archived") assert.equal(counts[group],items.length);
    if (["pending","active","attention","review"].includes(group)) queue.push(...items);
  }
  assert.deepEqual(ids,queue);
  assert.equal(counts.all,queue.length);
  assert.equal(JSON.stringify(jobs),before);
});
test("同阶段优先任务靠前，待处理按创建时间排，已完成按最近完成时间排",()=>{
  const early="2026-12-18T09:00:00+08:00";
  const jobs=[job("new","todo"),job("priority","ready",{priority:true}),job("old","inbox",{created:early}),
    job("recent","done"),job("older","published",{priority:true,updated:early})];
  assert.deepEqual(render(jobs).ids,["priority","old","new"]);
  assert.deepEqual(render(jobs,"done").ids,["recent","older"]);
});
test("推送完成即时移出，保留完成记录，清空队列后提供有效入口",()=>{
  const jobs=[job("N-003","published"),job("N-005","releasing")];
  assert.deepEqual(render(jobs).ids,["N-005"]);
  jobs[1].state="published";
  const {ids,counts,html}=render(jobs);
  assert.deepEqual(ids,[]);
  assert.equal(counts.all,0);
  assert.equal(counts.done,2);
  assert.match(html,/队列已清空/);
  assert.match(html,/data-tab="done"/);
  assert.match(render([]).html,/还没有需求/);
});
test("项目切换和搜索共用队列规则，项目发布不改变验收状态",()=>{
  const jobs=[job("A","review",{betaBuilding:true,sha:"abcdef01"}),job("B","done",{project:"q"}),
    job("C","waiting",{project:"q",attachments:[{name:"对照表.png"}]})];
  assert.deepEqual(render(jobs,"active").ids,[]);
  state.distribution = {busy:true};
  assert.deepEqual(render(jobs,"review").ids,["A"]);
  delete state.distribution;
  assert.equal(render(jobs).counts.done,0);
  assert.deepEqual(render(jobs,"all","",true).ids,["C","A"]);
  assert.deepEqual(render(jobs,"all","对照表",true).ids,["C"]);
  assert.deepEqual(render(jobs,"all","项目乙",true).ids,["C"]);
  assert.deepEqual(render(jobs,"done","项目乙",true).ids,["B"]);
});

test("自动合并失败进入需处理，历史待推送保留人工入口",()=>{
  const failed=job("N-020","accepted",{error:"复测失败"});
  const legacy=job("N-021","accepted");
  assert.deepEqual(render([failed,legacy],"attention").ids,["N-020"]);
  assert.deepEqual(render([failed,legacy],"review").ids,["N-021"]);
});
test("发布总计时跨事件连续，普通打包不会挡住发布，显示真实计数",()=>{
  const events = [
    {state:"release", at:"2026-12-18T22:06:33+08:00", msg:"已授权"},
    {state:"releasing", at:"2026-12-18T22:10:02+08:00", msg:"准备"},
    {state:"releasing", at:"2026-12-18T22:10:04+08:00", msg:"复测"},
  ];
  const j = job("N-008","releasing",{events, number:"1.13.3", passed:599,
    testProgress:{phase:"compile", current:26, total:87}});
  const busy = job("N-007","packaging");
  const html = render([busy,j]).html;
  assert.match(html,/Swift 26\/87 步/);
  assert.ok(html.includes('data-start="'+events[0].at+'" data-label="发布"'));
  j.testProgress={phase:"test",current:321,cached:true};
  assert.match(render([busy,j]).html,/已复用编译结果 · 全量复测已通过 321\/599 项/);
  const next=job("N-010","release",{number:"1.13.4"});
  assert.match(render([j,next]).html,/等待 N-008 发布完成/);
  assert.match(render([busy,next]).html,/已验收，等待复测并合并 main/);
  assert.doesNotMatch(render([busy,job("N-011","verify")]).html,/等待 N-007 打包完成/);
});

test("测试与打包各自排队，前置合入和安装分别计数",()=>{
  const jobs=[job("N-001","packaging"),job("N-002","testing"),job("N-003","verify"),
    job("N-004","packready",{passed:612}),job("N-005","staged"),job("N-006","staged",{dependsOn:"N-005"})];
  assert.equal(render(jobs).counts.pending,4);
  for (const name of ["等待测试","等待打包","待安装","等待合入"])
    assert.ok(fields.filters.innerHTML.includes('data-tab="pending/'+name+'"'));
  const tests=render(jobs,"pending/等待测试"), packs=render(jobs,"pending/等待打包");
  assert.deepEqual(tests.ids,["N-003"]);
  assert.match(tests.html,/等待 N-002 测试完成/);
  assert.deepEqual(packs.ids,["N-004"]);
  assert.match(packs.html,/612 项测试通过 · 等待 N-001 打包完成/);
  assert.deepEqual(render(jobs,"active/打包中").ids,["N-001"]);
  assert.deepEqual(render(jobs,"pending/待安装").ids,["N-005"]);
  assert.deepEqual(render(jobs,"pending/等待合入").ids,["N-006"]);
  assert.deepEqual(render(jobs,"pending/待安装","N-006").ids,[]);
});

test("测试与打包可分别占用两个位置，等待原因只指向已满的阶段",()=>{
  const jobs=[job("N-010","testing"),job("N-012","verify"),job("N-013","packaging"),job("N-014","packready",{passed:300})];
  state.settings={testLimit:2,packLimit:2};
  try {
    assert.doesNotMatch(render(jobs,"pending").html,/等待 N-01/);
    jobs.push(job("N-015","testing"),job("N-016","packaging"));
    const {html,counts}=render(jobs,"pending");
    assert.equal(counts.active,4);
    assert.match(html,/测试中 2\/2 · N-010、N-015 任一完成后继续/);
    assert.match(html,/打包中 2\/2 · N-013、N-016 任一完成后继续/);
    for(const [stage,ids] of [["testing",["N-010","N-015"]],["packaging",["N-013","N-016"]]]) {
      const lanes=ui.buildLanes("box","构建",stage,1);
      assert.deepEqual([...lanes.matchAll(/data-job="([^"]+)"/g)].map(m=>m[1]),ids);
    }
    state.buildHold="磁盘可用空间需超过 2 GB，空间释放后自动继续";
    assert.match(render(jobs.slice(0,4),"pending").html,/空间释放后自动继续/);
  } finally {
    state.settings={};
    delete state.buildHold;
  }
});

test("联合测试只占一个构建位，按成员编号能找到整批，发布后按需求保留记录",()=>{
  const batch={ids:["N-012","N-013"],key:"hash"};
  const rows=batch.ids.map((id,n)=>job(id,"testing",{batch,title:n?"笔记名称":"窗口位置"}));
  const out=render(rows);
  assert.equal(out.counts.active,1);
  assert.deepEqual(out.ids,["N-012"]);
  assert.match(out.html,/窗口位置[^]*N-013[^]*笔记名称/);
  assert.match(ui.buildLanes("test","测试","testing",2),/空闲/);
  rows.forEach(x=>x.state="review");
  assert.equal(render(rows,"review","N-013").counts.review,1);
  assert.deepEqual(render(rows,"review","笔记").ids,["N-012"]);
  rows.forEach(x=>x.state="published");
  assert.equal(render(rows,"done").counts.done,2);
});

test("功能验收展示本轮测试和最多两张预览，不暴露发布操作或旧截图",()=>{
  state.main="base";
  state.installed={sha:"tested",hash:"signed"};
  const j=job("N-013","review",{title:"精简名称",base:"base",sha:"tested",testedSHA:"tested",
    checksum:"signed",passed:621,attachments:[{name:"需求原图.png"}],
    reviewShots:["笔记入口","<搜索>","更多"].map((name,id)=>({name:name+".jpg",id:"shot"+id}))});
  const {html,ids}=render([j],"review","",true);
  assert.match(fields.filters.innerHTML,/^<button data-tab="review"[^>]+aria-pressed="true">功能验收/);
  assert.deepEqual(ids,["N-013"]);
  assert.match(html,/精简名称[^]*621 项测试通过[^]*签名已核验[^]*本机已安装[^]*笔记入口[^]*&lt;搜索&gt;[^]*3 张验收截图[^]*查看并验收/);
  assert.equal(html.match(/data-preview=/g).length,2);
  assert.doesNotMatch(html,/data-do="accept"|需求原图|<搜索>/);
  assert.match(render([{...j,reviewShots:[]}],"review").html,/本轮暂无验收截图/);
  for (const changes of [{base:"old"},{checksum:"stale"},{testedSHA:"other"},{stopRequested:true}])
    assert.doesNotMatch(render([{...j,...changes}],"review").html,/data-preview|查看并验收|本机已安装/);
  delete state.main;
  delete state.installed;
});

test("待验收为零时展示测试与打包进展，搜索和其他项目仍按原分组",()=>{
  const rows=[job("N-011","packaging",{passed:631}),job("N-013","testing",{passed:621}),
    job("N-014","coding")];
  const {html,ids,counts}=render(rows,"review","",true);
  assert.deepEqual(ids,["N-011","N-013"]);
  assert.equal(counts.review,0);
  assert.match(html,/暂无待验收功能[^]*631 项测试通过[^]*正在构建本机测试版/);
  assert.doesNotMatch(html,/621 项测试通过|查看并验收|data-do="accept"/);
  assert.deepEqual(render(rows,"review","N-011",true).ids,[]);
  assert.deepEqual(render(rows,"review").ids,[]);
  assert.deepEqual(render(rows,"all").ids,["N-011","N-013","N-014"]);
});

test("功能验收只列一次可合批的需求，搜索单项也展示整批和各自测试数",()=>{
  const pins=[{id:"N-101",rev:3,sha:"first"},{id:"N-102",rev:5,sha:"second"}];
  const rows=pins.map((p,i)=>job(p.id,"packready",{...p,waitingReview:true,passed:610+i,title:i?"优化视图":"显示设置"}));
  const other=job("N-103","testing");
  state.reviewPrep={groups:[pins],hold:""};
  state.main="base";
  try {
    for(const q of ["","优化视图"]){
      const {html,ids}=render([...rows,other],"review",q,true);
      assert.deepEqual(ids,["N-101","N-102"]);
      assert.match(html,/显示设置[^]*610 项测试通过[^]*优化视图[^]*611 项测试通过/);
      assert.equal(html.match(/data-do="prepareReview"/g).length,1);
      assert.match(html,/N-103 还在开发或测试[^]*一起打包并安装/);
      assert.doesNotMatch(html,/data-do="accept"|已安装|签名已核验/);
    }
    state.reviewPrep.hold="等待 N-100 本轮验收或发布结束";
    const waiting=render(rows,"review").html;
    assert.match(waiting,/等待 N-100/);
    assert.doesNotMatch(waiting,/data-do="prepareReview"/);
    assert.deepEqual(render(rows,"all").ids,["N-101","N-102"]);
  } finally { delete state.reviewPrep; delete state.main; }
});

test("软件项目联合验收只计一个候选，完成后按需求分别计数",()=>{
  const ids=["D-001","D-002"],batch={key:"shared",ids};
  const list=state=>ids.map(id=>job(id,state,{batch,kind:"dev",workflow:{joint:true,test:"check"},passed:1}));
  const review=render(list("review"),"review");
  assert.equal(review.counts.review,1);
  assert.match(review.html,/自动测试通过/);
  assert.doesNotMatch(review.html,/核对安装版本/);
  const done=render(list("done"),"done");
  assert.equal(done.counts.done,2);
  assert.equal(done.counts.all,0);
  assert.deepEqual(done.ids,ids);
});

test("单项验收绑定所选需求，队列和验收都可操作并显示依赖",()=>{
  const pins=[{id:"N-101",rev:3,sha:"first"},{id:"N-102",rev:5,sha:"second"}];
  const rows=pins.map(p=>job(p.id,"packready",{...p,waitingReview:true,passed:620,base:"base"}));
  const child=job("N-103","packready",{dependsOn:"N-101",mainWait:"N-101",waitingReview:true,passed:625});
  state.reviewPrep={groups:[pins],hold:""};
  state.main="base";
  try {
    const group=render(rows,"review").html;
    for (const pin of pins) assert.ok(group.includes('aria-label="单独验收 '+pin.id+'"'));
    const queue=render(rows,"all").html;
    assert.equal((queue.match(/单独验收 · 打包并安装/g)||[]).length,2);
    assert.doesNotMatch(queue,/一起打包并安装/);
    state.reviewPrep.groups=[[pins[0]]];
    const live=render([rows[0],child],"review");
    assert.deepEqual(live.ids,["N-101"]);
    assert.match(live.html,/N-103 依赖 N-101[^]*单独验收 · 打包并安装/);
    state.reviewPrep.hold="正在核对 main";
    assert.doesNotMatch(render([rows[0],child],"all").html,/data-do="prepare(Single|Review)"/);
  } finally {delete state.reviewPrep;delete state.main;}
});

test("自动准备只展示当前可验收版本，明确提示下一项的前置关系",()=>{
  state.main="base";
  state.installed={sha:"parent",hash:"local"};
  state.reviewPrep={automatic:true,groups:[],hold:"等待 N-014 本轮验收或发布结束"};
  const parent=job("N-014","review",{base:"base",sha:"parent",passed:634,checksum:"local",testedSHA:"parent"});
  const child=job("N-015","packready",{base:"parent",sha:"child",passed:640,dependsOn:parent.id,
    dependencyBase:"parent",waitingReview:true,mainWait:parent.id});
  try {
    const {html,counts}=render([parent,child],"review");
    assert.equal(counts.review,1);
    assert.match(html,/634 项测试通过[^]*N-015 依赖 N-014[^]*合入 main 后自动准备验收/);
    assert.doesNotMatch(html,/data-do="prepare(Single|Review)"/);
    const waiting=render([parent,child],"all").html;
    assert.match(waiting,/640 项测试通过 · 依赖 N-014，合入 main 后自动准备验收/);
    assert.doesNotMatch(waiting,/等待打包/);
  } finally {delete state.reviewPrep;delete state.main;delete state.installed;}
});
