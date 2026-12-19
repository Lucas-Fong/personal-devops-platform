// Exercise both project editing routes and the dialogs they share with other screens.
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const web = process.env.TEST_UI ? path.dirname(process.env.TEST_UI) : path.join(__dirname, "../web");
const read = name => fs.readFileSync(path.join(web, name), "utf8");
const js = read("app.js"), css = read("app.css");

function slice(start, end) {
  const from = js.indexOf(start), to = js.indexOf(end, from);
  assert.ok(from >= 0 && to > from, "无法定位代码片段 " + start);
  return js.slice(from, to);
}
const renderers = [
  slice('"use strict";', 'document\n  .querySelectorAll'),
  slice("const kinds =", "const projectFor ="),
  slice("const btn =", "const active ="),
  slice("function renderDistribution(", '$("project").onchange'),
  slice("function prefs(", "function previousConversations("),
  read("onboarding.js")
].join("\n");

function dialog() {
  const classes = new Set(), content = {scrollTop: 0};
  return {
    innerHTML: "", open: false,
    classList: {
      add: name => classes.add(name),
      remove: name => classes.delete(name),
      toggle: (name, on) => on ? classes.add(name) : classes.delete(name),
      contains: name => classes.has(name)
    },
    showModal() { this.open = true; },
    close() { this.open = false; },
    querySelector: selector => selector === ".setup-content" ? content : null,
    querySelectorAll: () => []
  };
}
function fixture(fields = {}) {
  const dialogs = {prefs: dialog(), setupDialog: dialog()};
  const project = {
    id: "p", name: "测试项目", kind: "dev", background: "项目背景", config: "项目配置",
    provider: "", options: {interval: 60, parallel: 2, delivery: "manual", base: "head"},
    ...fields
  };
  const state = {
    demo: true, buildLimit: 4, main: "abcdef1234567890", free: 20,
    settings: {provider: "codex", providerLimits: {codex: 2}, limit: 2, testLimit: 2, packLimit: 2, pause: false},
    providers: [{id: "codex", name: "Codex", installed: true}, {id: "other", name: "Other AI", installed: false}],
    reviewPrep: {automatic: false},
    onboarding: {defaults: "默认规则", templates: []}
  };
  const scope = {
    state, currentProject: () => project, crypto: {randomUUID: () => "demo"},
    document: {getElementById: id => dialogs[id] || null}
  };
  vm.runInNewContext(renderers, scope);
  return {scope, state, project, ...dialogs};
}

test("项目背景与配置各占整行，长文本保留内容、长度限制和保存入口", () => {
  const background = "中文".repeat(3000), config = "https://example.invalid/" + "x".repeat(2950);
  const {scope, prefs} = fixture({background, config});
  scope.projectDialog(false);
  assert.ok(prefs.open && prefs.classList.contains("config-dialog"));
  const html = prefs.innerHTML;
  assert.match(html, /class="config-fields"/);
  assert.match(html, /id="projectAI"/);
  assert.match(html, /id="advanced"[^]*name="setupLimit"/);
  for (const [id, limit, text] of [["background", 6000, background], ["config", 3000, config]]) {
    assert.match(html, new RegExp('class="stack config-wide">[^<]*<textarea [^>]*id="' + id + '" maxlength="' + limit + '"'));
    assert.ok(html.includes(">" + text + "</textarea>"));
  }
  assert.match(html, /<\/div><div class="actions config-actions"><button [^>]*data-do="saveProfile"/);
});

test("绑定目录的项目通过设置向导编辑，切回新建项目或 GitHub 连接时恢复原布局", () => {
  const {scope, project, prefs, setupDialog} = fixture({rootId: [1, 2], repo: "演练目录", git: true});
  scope.projectDialog(false);
  assert.ok(!prefs.open && setupDialog.open && setupDialog.classList.contains("config-dialog"));
  assert.match(setupDialog.innerHTML, /class="config-fields"[^]*id="projectAI"[^]*name="brief"[^]*name="background"/);
  assert.match(setupDialog.innerHTML, /id="advanced"[^]*class="config-fields"[^]*name="base"[^]*name="setupLimit"[^]*data-setup="notion"/);
  assert.doesNotMatch(scope.setupAdvanced("dev", project.options), /config-fields/);
  assert.match(setupDialog.innerHTML, /class="setup-foot"[^]*data-setup="next"[^>]*>保存配置/);
  assert.doesNotMatch(setupDialog.innerHTML, /class="setup-steps"/);
  setupDialog.close();
  scope.projectDialog(true);
  assert.ok(!setupDialog.classList.contains("config-dialog"));
  assert.match(setupDialog.innerHTML, /新建项目[^]*class="setup-steps"/);
  setupDialog.close();
  scope.projectDialog(false);
  assert.ok(setupDialog.classList.contains("config-dialog"));
  setupDialog.close();
  scope.startProjectWizard(project, true);
  assert.ok(!setupDialog.classList.contains("config-dialog"));
  assert.match(setupDialog.innerHTML, /保存连接/);
});

test("调度设置保留并行上限、AI、可选的验收方式及独立操作栏", () => {
  const {scope, state, prefs} = fixture();
  scope.prefs();
  assert.ok(prefs.open && prefs.classList.contains("config-dialog"));
  const html = prefs.innerHTML;
  assert.match(html, /class="settings-grid"/);
  assert.match(html, /合计最多 4 项[^]*main · abcdef12[^]*可用空间 20 GB/);
  for (const id of ["limit", "testLimit", "packLimit", "defaultAI", "autoReview", "defaultPrefs"])
    assert.equal(html.split('id="' + id + '"').length, 2);
  assert.match(html, /data-limit="codex"[^]*?value="2" selected/);
  assert.match(html, /data-ai="other" disabled/);
  assert.match(html, /<\/details><\/div><div class="actions config-actions">[^]*data-do="save"[^]*data-do="pauseAll"/);
  prefs.close();
  state.reviewPrep = null;
  state.settings.pause = true;
  scope.prefs();
  assert.doesNotMatch(prefs.innerHTML, /id="autoReview"/);
  assert.match(prefs.innerHTML, /data-do="pauseAll"[^>]*>恢复调度/);
});

test("复用 prefs 打开知识库或需求示例时移除配置样式", () => {
  const {scope, prefs} = fixture();
  scope.projectDialog(false);
  scope.notionDialog();
  assert.ok(!prefs.classList.contains("config-dialog"));
  assert.doesNotMatch(prefs.innerHTML, /parallel-limits|id="testLimit"|id="background"/);
  prefs.close();
  scope.prefs();
  prefs.close();
  scope.example();
  assert.ok(!prefs.classList.contains("config-dialog"));
  assert.match(prefs.innerHTML, /data-sample=/);
});

test("配置弹窗独立限宽，中间区域滚动，宽屏并排、窄屏单列", () => {
  assert.match(css, /#prefs:is\(\.config-dialog, :has\(\.parallel-limits, #testLimit, #background\)\),\s*#setupDialog\.config-dialog\s*\{[^}]*width:\s*min\(1120px, calc\(100% - [^}]*max-height:[^}]*dvh/);
  assert.match(css, /\.config-dialog > \.dialog-body\s*\{[^}]*min-height: 0;[^}]*overflow-x: hidden;[^}]*overflow-y: auto/);
  assert.match(css, /\.config-dialog > \.dialog-head,\s*\.config-dialog > \.config-actions\s*\{[^}]*flex: none/);
  assert.match(css, /#prefs > \.dialog-body > \.actions:has\(\[data-do="save"\][^}]*position: sticky/);
  assert.match(css, /\.config-dialog textarea\.field\s*\{[^}]*overflow-wrap: anywhere/);
  assert.match(css, /\.config-dialog \.config-wide\s*\{[^}]*grid-column: 1 \/ -1/);
  assert.match(css, /\.config-dialog \.settings-grid\s*\{[^}]*grid-template-columns: repeat\(2, minmax\(0, 1fr\)\)/);
  assert.match(css, /\.settings-grid \.ai-prefs\s*\{\s*grid-row: span 2/);
  assert.match(css, /@media \(max-width: 720px\)\s*\{\s*\.config-dialog \.config-fields,\s*\.config-dialog \.settings-grid\s*\{\s*grid-template-columns: minmax\(0, 1fr\)/);
  assert.match(css, /@media \(max-width: 480px\)\s*\{\s*\.config-dialog \.parallel-limits\s*\{\s*grid-template-columns: minmax\(0, 1fr\)/);
});
