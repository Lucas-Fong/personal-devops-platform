const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const web = process.env.TEST_UI ? path.dirname(process.env.TEST_UI) : path.join(__dirname,"../web");
const js = fs.readFileSync(path.join(web,"onboarding.js"),"utf8");
const ctx={esc: String,icon:()=>""};
vm.runInNewContext(js,ctx);
test("候选文件等量替换和内容变化均逐条标明，忽略项不参与比较",()=>{
  const before={files:["a.js","b.js"],hashes:{"a.js":"1","b.js":"1"},rootId:[1,10]};
  const after={...before,files:["a.js","c.js"],hashes:{"a.js":"2","c.js":"1"},rootId:[1,10]};
  assert.deepEqual([...ctx.previewChanges(before,after)],["修改　a.js","新增　c.js","移出　b.js"]);
  assert.equal(ctx.previewChanges(before,{...before,skipped:5}).length,0);
  assert.match(ctx.previewChanges(before,{...before,rootId:[2,20]})[0],/目录/);
  assert.match(ctx.previewChanges(before,{...before,remote:"owner/repo"})[0],/远端/);
});
test("高级配置按类型展示，分开本地和远端发布",()=>{
  const options={interval:300,parallel:1,base:"main",delivery:"main"};
  const dev=ctx.setupAdvanced("dev",options);
  assert.match(dev,/value="300" selected/);
  assert.match(dev,/value="main" selected>快进合并到本地 main/);
  assert.match(dev,/不自动推送 GitHub/);
  const work=ctx.setupAdvanced("work",{interval:0,delivery:"folder"});
  assert.match(work,/value="0" selected>仅手动同步/);
  assert.match(work,/交付成果/);
  assert.doesNotMatch(work,/需求分支基线|合并到本地/);
  assert.match(ctx.setupAdvanced("nexus",options,true),/自动复测并合并 GitHub main/);
});
test("自定义周期与验收提示",()=>{
  assert.equal(ctx.intervalCopy(0),"仅手动同步");
  assert.equal(ctx.intervalCopy(75),"每 75 秒同步一次");
  assert.equal(ctx.intervalCopy(),"每 1 分钟同步一次");
  assert.match(ctx.deliveryCopy("main"),/本地 main，不推送/);
  assert.match(ctx.deliveryCopy("branch"),/本地需求分支/);
  assert.match(ctx.deliveryCopy("folder"),/交付成果/);
});
test("新偏好保留自由文本，旧模板四项完整合并，快捷要求可撤回",()=>{
  assert.equal(ctx.preferenceText({text:"保留原文\n不推送"}),"保留原文\n不推送");
  assert.equal(ctx.preferenceText({limits:"不要推送",verify:"验收",audience:"给团队",output:"交付"}),"给团队\n交付\n验收\n不要推送");
  const item="保留原始数据。", base="中文交付。";
  assert.equal(ctx.toggleRequest(base,item),base+item);
  assert.equal(ctx.toggleRequest(base+item,item),base);
});
test("未启用 Notion 时高级配置隐藏同步周期，分支说明按场景切换",()=>{
  const form=ctx.setupAdvanced("dev",{base:"head",delivery:"manual",parallel:2},false,{panel:"绑定知识库",enabled:false});
  assert.match(form,/<details[^>]*>[\s\S]*绑定知识库[\s\S]*<\/details>/);
  assert.doesNotMatch(form,/setupInterval/);
  assert.match(ctx.branchHelp("main"),/独立/);
  assert.match(ctx.branchHelp("head"),/切换分支/);
});

test("软件开发可选择分支、联合验收、构建命令、安装和标签，其他类型不继承",()=>{
  const o={base:"github",delivery:"github",related:true,joint:true,test:"python3 check.py",
    package:"zip -q preview.zip index.html",artifact:"preview.zip",install:true,tag:true};
  const dev=ctx.setupAdvanced("dev",o);
  for(const text of ["GitHub main · 跟随远端","关联开发","联合验收","测试命令","自动打包","产物相对路径",
      "自动安装到独立目录","验收后推送 GitHub main","自动递增版本号并创建标签"]) assert.ok(dev.includes(text),text);
  assert.equal((dev.match(/type="checkbox"[^>]+checked/g)||[]).length,6);
  const nexus=ctx.setupAdvanced("nexus",{},true);
  assert.match(nexus,/自动复测并合并 GitHub main/);
  assert.equal((nexus.match(/type="checkbox"[^>]+checked/g)||[]).length,2);
  assert.doesNotMatch(nexus,/测试命令|打包命令|写入本地需求分支/);
  assert.doesNotMatch(ctx.setupAdvanced("work",o),/关联开发|联合验收|打包命令/);
  assert.doesNotMatch(ctx.setupAdvanced("dev",{base:"head",delivery:"manual"}),/type="checkbox"[^>]+checked/);
});
