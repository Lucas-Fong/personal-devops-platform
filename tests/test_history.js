// Historical code dialog markup: escaping, version selection and degraded states.
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const code = fs.readFileSync(process.env.TEST_UI || path.join(__dirname, "../web/app.js"), "utf8");
const scope = {};
vm.runInNewContext(
  code.slice(0, code.indexOf("const paths =")) +
    code.slice(code.indexOf("function historyDiff("), code.indexOf("function renderHistory(")),
  scope,
);
const {historyDiff, historyResultsHTML, historyFileHTML, historyCompareHTML, historyHTML} = scope;

test("历史代码结果保留版本选择、文件入口并转义内容", () => {
  const data = {
    message: "没有找到匹配的历史代码",
    total: {commits: 1, tasks: 1},
    commits: [{
      source: "project", sha: "a".repeat(40), short: "aaaaaaaa",
      subject: "<script>alert(1)</script>", author: "dev", date: "2026-01-01",
      refs: [{name: "fix/timeout"}], files: ["src/<app>.py", "src/app.py"],
      task: {id: "D-001", title: "旧修复"},
    }],
    tasks: [{
      id: "D-002", title: "旧需求", state: "archived", branch: "codex/d-002",
      available: false, files: ["a.py"], note: "历史工作目录已清理，仅保留需求记录",
    }],
  };
  const html = historyResultsHTML(data, {from: null, to: null, comparePath: "", path: "src/app.py"});
  assert.match(html, /data-hist="from"/);
  assert.match(html, /data-hist="to"/);
  assert.match(html, /data-hist="compare"/);
  assert.match(html, /data-hist="file"/);
  assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /src\/&lt;app&gt;\.py/);
  assert.match(html, /历史工作目录已清理/);
  assert.match(html, /value="src\/app\.py"/);
  assert.equal(html.match(/data-hist="from"/g).length, 1);
});

test("差异视图区分新增删除并转义特殊字符", () => {
  const html = historyDiff("--- a\n+++ b\n@@ -1 +1 @@\n-old <tag>\n+new <script>");
  assert.match(html, /class="del">-old &lt;tag&gt;/);
  assert.match(html, /class="add">\+new &lt;script&gt;/);
  assert.match(html, /class="hunk">@@/);
  assert.doesNotMatch(html, /<tag>|<script>/);
});

test("历史文件、对比和空结果状态可读", () => {
  const file = historyFileHTML({data: {path: "src/app.py", source: "project", sha: "a".repeat(40),
    exists: true, binary: false, truncated: false, content: "print('<x>')", size: 12}});
  assert.match(file, /src\/app\.py/);
  assert.match(file, /print\(&#39;&lt;x&gt;&#39;\)/);
  const binary = historyFileHTML({data: {path: "image.bin", source: "project", sha: "a".repeat(40),
    exists: true, binary: true, truncated: false, content: "", message: "二进制文件不支持文本显示"}});
  assert.match(binary, /二进制文件不支持文本显示/);
  assert.doesNotMatch(binary, /history-file-view/);
  const compare = historyCompareHTML({compare: {data: {path: "src/app.py", identical: true,
    diff: "", message: "两个版本内容一致"}}});
  assert.match(compare, /两个版本内容一致/);
  const dialog = historyHTML({query: "<q>", path: "src/app.py", ref: "fix/timeout", loading: false,
    error: "", data: null, file: null, compare: null});
  assert.match(dialog, /id="historyQ"[^>]*value="&lt;q&gt;"/);
  assert.match(dialog, /只读查询/);
  assert.match(historyHTML({query: "", path: "", ref: "", loading: false, error: "路径无效",
    data: null, file: null, compare: null}), /data-hist="retry"/);
});
