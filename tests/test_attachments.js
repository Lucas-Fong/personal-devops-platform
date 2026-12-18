// node --test tests/test_attachments.js
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {test} = require("node:test");
const vm = require("node:vm");

function fixture() {
  const fields = {prompt:{id:"prompt",dispatchEvent(){}},feedback:{id:"feedback"},
    "prompt-files":{}, "feedback-files":{}, composer:{id:"composer",classList:{add(){},remove(){}}}};
  const listeners = {}, notices = [];
  const document = {addEventListener(name, handler) {listeners[name] = handler;},querySelectorAll:()=>[]};
  const ctx = {
    document, $:k=>fields[k],selected:"nexus",current:"N-003",currentProject:()=>({kind:"nexus"}),
    activeJob:()=>({kind:"nexus"}), input:fields.prompt, crypto, Event, URL, toast:s=>notices.push(s),
    icon:()=>"",esc:x=>String(x).replaceAll("<","&lt;"), FileReader:class {
      readAsDataURL(f) {
        f.arrayBuffer().then(bytes=>{
          this.result = "data:;base64," + Buffer.from(bytes).toString("base64");
          this.onload();
        });
      }
    }
  };
  const source = fs.readFileSync(path.join(__dirname,"../web/attachments.js"),"utf8");
  const intake = vm.runInNewContext(source + "\nintake",ctx);
  return {fields,notices,listeners,ctx,intake};
}

test("拖动附件只影响当前项目，提交完成时保留随后选择的文件",async()=>{
  const {fields,ctx,listeners,intake} = fixture();
  function drop(file) {
    let cancelled=false;
    listeners.drop({target:{closest:()=>fields.composer},preventDefault:()=>cancelled=true,
      dataTransfer:{types:["Files"],files:[file]}});
    assert.ok(cancelled);
  }
  drop(new File(["test-data"],"参考.txt"));
  const sent = intake.batch("prompt");
  assert.equal(sent.length,1);
  const [payload] = await sent.encode();
  assert.equal(Buffer.from(payload.data,"base64").toString(),"test-data");
  ctx.selected="other";
  assert.equal(intake.batch("prompt").length,0);
  ctx.selected="nexus";
  drop(new File(["more"],"补充.pdf"));
  sent.clear();
  assert.equal(intake.batch("prompt").length,1);
  assert.match(fields["prompt-files"].innerHTML,/补充.pdf/);
  assert.doesNotMatch(fields["prompt-files"].innerHTML,/参考.txt/);
  intake.batch("prompt").clear();
  assert.ok(fields["prompt-files"].hidden);
});

test("粘贴截图阻止文件名插入，普通文字正常粘贴，补充附件按任务隔离",()=>{
  const {fields,ctx,listeners,intake} = fixture();
  let cancelled=0;
  function paste(files) {
    listeners.paste({target:fields.feedback,preventDefault:()=>cancelled++,
      clipboardData:{files,getData:()=>""}});
  }
  paste([]);
  assert.equal(cancelled,0);
  paste([new File(["fake"],"截图.png",{type:"image/png"})]);
  assert.equal(cancelled,1);
  assert.match(fields["feedback-files"].innerHTML,/预览 截图.png/);
  assert.equal(intake.batch("prompt").length,0);
  ctx.current="N-004";
  assert.equal(intake.batch("feedback").length,0);
  ctx.current="N-003";
  assert.equal(intake.batch("feedback").length,1);
  intake.batch("feedback").clear();
});

test("附件过大或数量超限时不提交部分文件",()=>{
  const {intake,notices,listeners} = fixture();
  const target = {dataset:{files:"prompt"},files:[{size:20971521}]};
  listeners.change({target});
  target.files=Array(11).fill({size:1});
  listeners.change({target});
  assert.equal(intake.batch("prompt").length,0);
  assert.match(notices.join(" "),/20 MB.*10 个/);
});
