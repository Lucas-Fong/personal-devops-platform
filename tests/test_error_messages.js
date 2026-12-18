// node --test tests/test_error_messages.js
const assert = require("node:assert/strict");
const {test} = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const code = fs.readFileSync(process.env.TEST_UI || path.join(__dirname, "../web/app.js"), "utf8");
const scope = {state:{settings:{}, jobs:[]}, has:(s, values)=>values.split(" ").includes(s)};
vm.runInNewContext(code.slice(0, code.indexOf("const paths =")) +
  code.slice(code.indexOf("function explainFailure("), code.indexOf("function renderJobs(")), scope);
const {explainFailure, failureNotice, eventText, reason} = scope;
const crash = "sandbox-exec 退出码 1\nerror: compile command failed due to signal 6 (use -v to see invocation)\n<unknown>:0: error: fatal error encountered during compilation";
const job = {state:"error",kind:"nexus",passed:584,resume:"verify",error:crash};

test("打包崩溃说明之前已通过的测试，保留可展开且经过转义的日志", () => {
  assert.match(reason(job), /编译器.*崩溃/);
  const html = failureNotice(crash + "<img src=x>",job);
  const summary = html.split("<details")[0];
  assert.match(summary,/584 项/);
  assert.match(summary,/重试当前环节/);
  assert.doesNotMatch(summary,/signal|sandbox|权限/);
  assert.match(html,/<details><summary>.*原始日志/);
  assert.match(html,/&lt;img src=x&gt;/);
  assert.doesNotMatch(html,/<img|<details open/);
  const archived = {...job,state:"archived"};
  assert.doesNotMatch(failureNotice(crash,archived),/重试当前环节/);
  assert.match(failureNotice(crash,archived),/恢复需求/);
  assert.match(scope.detailStatus(archived),/已归档/);
});

test("Git 检查提示位置，区分文件未就绪和格式错误", () => {
  const raw = "git 退出码 2\ndocs/nexus-editions.md:91: new blank line at EOF.";
  const title = eventText({state:"error",msg:"需要处理 · " + raw});
  assert.match(title,/空行/);
  assert.match(failureNotice(raw),/nexus-editions.md.*91/);
  assert.doesNotMatch(title,/EOF/);
  const storage = failureNotice("git 退出码 128\nfatal: mmap failed: Resource deadlock avoided");
  assert.match(storage,/iCloud/);
  assert.match(storage,/下载/);
  assert.match(explainFailure("a.swift:45: trailing whitespace.").title,/空格|空白/);
});

test("测试失败时区分正在自动修复和已经停止", () => {
  const raw = "sandbox-exec 退出码 1\nFAIL: /tmp/tmp/NotchOverlayStateTests.swift:189: expected false, got true";
  const j = {state:"coding", diagnostic:raw, fixes:1};
  assert.match(reason(j),/自动返修/);
  assert.match(failureNotice(raw,j),/浮层/);
  assert.doesNotMatch(failureNotice(raw).split("<details")[0],/自动返修|expected/);
  assert.doesNotMatch(reason({...j,state:"testing",events:[{msg:"正在测试"}]}),/自动返修/);
});

test("未知错误保留详情，中文提示和正常事件不丢失", () => {
  const foreign = "git 退出码 128\nfatal: unknown <message>";
  assert.doesNotMatch(explainFailure(foreign).title,/fatal|unknown/);
  assert.match(failureNotice(foreign),/原始日志/);
  assert.match(explainFailure("Permission denied").title,/权限/);
  assert.match(explainFailure("No space left on device").title,/空间/);
  assert.equal(explainFailure("测试入口受保护").title,"测试入口受保护");
  assert.equal(eventText({state:"error",msg:"已请求同步此需求到本项目 Notion"}),"已请求同步此需求到本项目 Notion");
});
