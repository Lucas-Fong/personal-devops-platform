# 工作台开发与 Nexus 排期交接

在 Lucas 这台 Mac 上打开 `~/Library/Mobile Documents/com~apple~CloudDocs/AI-Center/DevOps Platform` 作为工作区。新会话可直接发送下面这段话。

> 请用简体中文。先读根目录的 AGENTS.md 和 AI_HANDOFF.md，按说明只读核对本机改动和 Nexus 队列。告诉我当前代码基线、哪些工作还没提交、哪些需求在等我，以及下一步建议。先不要改文件、重启服务、排队、验收或推送。

## 先分清工作对象

| Lucas 要做的事 | 从哪里开始 |
| --- | --- |
| 改工作台的页面、队列、调度、项目配置或 AI 接入 | 在本目录开发。工作台中的项目名是「DevOps 开发平台」。不创建 Nexus 需求。 |
| 查看或安排 Nexus 的开发 | 在本目录使用 `./devops` 和本机任务卡。Nexus 是独立的 macOS 应用，源码在 `../Projects/Nexus-本地工作台`。 |
| 讨论可行性、解释现状、比较方案 | 查代码和实际记录后回答。没有明确派发指令时不创建任务。 |

## 新会话先核对现场

在工作台根目录运行。下面的条件判断避免服务停止时因查询队列而启动调度。

```sh
git status --short --branch
git log -1 --oneline
git diff --stat
git diff --cached --stat
git ls-files --others --exclude-standard
./devops status
if [ "$(./devops status)" = "http://127.0.0.1:47831" ]; then
  ./devops list --project Nexus
  ./devops list --project 'DevOps 开发平台'
fi
```

需要核对远端时运行 `git ls-remote --heads origin`。成功但没有输出表示没有远端分支。连接或鉴权失败时不能判断仓库为空。任务的前置关系、当前提交、所在工作树、反馈和验收进度以本机工作台详情为准，不从 Git 分支名或旧对话推断。

**2026-12-19 交接时的背景**　工作台已关联私有仓库 [Lucas-Fong/personal-devops-platform](https://github.com/Lucas-Fong/personal-devops-platform)，当时远端为空。本机 `main` 的初始提交是 `8034ddf`。后续通用软件开发流程、Nexus 单独与联合验收、部分验收和相关界面仍在本机工作区，含尚未跟踪的 `workflow.py` 和 `tests/test_workflow.py`。请用上面的命令刷新状态，保留其他会话的改动。

当时「DevOps 开发平台」配置为从本地 main 开工，验收后快进合并到本地 main。工作台创建的独立任务副本只含已提交内容。若要接着未提交的改动开发，直接使用本机现有目录，先核对正在编辑的文件。不要用空远端、旧提交或自动创建的副本覆盖当前目录。首次推送需 Lucas 明确授权。

## 开发工作台

产品优先提供中文浏览器界面，支持多项目并发、AI 调度、进度查看和人工验收。沿用 Python 服务、SQLite 和原生网页，按实际需要选择技术，无需把工作台打成 Mac 应用。新功能建议独立分支，接续修改保留当前成果。不要顺手重置、清理或提交别人的修改。

| 要改的功能 | 先读这些文件 |
| --- | --- |
| 启动、运行副本、本机接口 | `devops`、`server.py` |
| 状态、调度、任务记录与并发 | `board.py`、`integration.py`、`review_batch.py` |
| 项目创建、偏好、通用开发与文稿交付 | `project_setup.py`、`projects.py`、`workflow.py` |
| AI 调用、会话、附件、Notion | `pipeline.py`、`codex_chat.py`、`attachments.py`、`notion_sync.py` |
| Nexus 构建、安装、正式发布及内测 | `pipeline.py`、`runner_cache.py`、`installer.py`、`release.py`、`beta_release.py`、`beta_dmg.py` |
| 页面与回归测试 | `web/`、`tests/`。操作说明见 [README](README.md)，[验证记录](验证记录.md) 只代表当时结果。 |

### 验证与上线

1. 兼容已有配置、历史任务和数据。为改动补回归用例，关注跨项目隔离、并发与依赖、暂停恢复、失败重试和授权边界。
2. 在工作台根目录运行两组测试。要验证页面时，再在独立终端运行第二个代码块。端口占用就换空闲端口。

```sh
python3 -m unittest discover -s tests -v
node --test tests/test_*.js
```

```sh
demo_dir="$(mktemp -d)" && python3 server.py --demo-dir "$demo_dir" --port 47832
```

3. 浏览器打开演练进程输出的地址，核对页面和异常路径。结束时在该终端按 Ctrl+C。演练目录隔离队列，但派发 AI 任务仍可能实际调用模型。不要在演练时用 `./devops add`，它指向正式服务。界面改动需检查 Codex 侧栏真实路径并附脱敏实拍。无法访问侧栏时说明已测浏览器及未验范围。
4. 正式数据在 `~/Library/Application Support/Nexus DevOps/`。不要直接改 `queue.sqlite`、`runtime/` 或把队列、日志、凭证、附件提交到 Git。运行中再执行 `./devops start` 只会返回地址。新增运行文件时检查 `devops` 的复制清单和 `server.py` 的静态资源表。
5. 只有需要部署时才安排重载。先核对运行任务、安装、发布、同步和其他会话，确保空闲并备份。用 `./devops stop` 后再 `./devops start`，刷新页面，对照重载前后的任务与验收状态。交付时写明改了什么、测试结果、是否已在运行版生效以及未验证项。

## 安排 Nexus 开发

- **打开和查询**　Lucas 要求打开工作台时执行 `./devops start`。Codex 使用 `open_in_codex` 的 browser 打开返回地址，其他工具使用可访问本机的浏览器。用 `./devops list --project Nexus` 查重，展开原卡核对需求原文、最新补充、前置需求、测试、安装和等待原因。关闭聊天或浏览器不会停止后台。
- **新需求**　只在 Lucas 明确要求排队时提交。使用进程参数或标准输入完整传入原文，例如在 Python 中调用 `subprocess.run(["./devops", "add", "--project", "Nexus"], input=原文, text=True, check=True)`。禁止拼接 shell 命令。返回实际 N 编号，再读列表核实。提交超时时先查是否已创建，避免重复。
- **接续**　同一需求在原卡补充或打回，运行中需要变更时先按要求暂停该条。不要从其他聊天直接改动正在执行的工作树。每项有独立分支和工作树，根目录检出的分支可能落后。需要检查代码时，以任务卡「项目与分支 → 需求工作树」为准，读该版本的 `AGENTS.md` 和 `README.md`。设置页另读 `docs/settings-design.md`，沿用已验收的日历设计，保留配置、开关范围与快捷键。
- **依赖和安装**　关联需求可以从前置提交开发、测试，等前置合入后再迁移和按需复测。已测通过不等于已安装。一次只准备一个本机验收版，避免覆盖 Lucas 正在试用的版本。页面改动看已安装版实际画面，必要时按 README 的 `./devops shots` 流程关联本轮实拍。
- **验收与发布**　工作台负责需求分支、测试、签名和安装。日常沿用正式版本号与构建号。受控构建差异由 Lucas 本机授权，不能据此发布。只有 Lucas 在本机确认对应提交或批次的「验收通过并合并 main」、整批或部分通过，才授权流水线递增版本、正式复测并推送 Nexus main 与标签。不得代点、绕过或沿用历史授权。Notion、对话和演练不能代替验收。内测包与公开发布单独决定。Nexus 的授权不适用于工作台仓库。

## 换 AI 时的边界

DeepSeek Harness 或 WorkBuddy 可以在本机读本目录、编辑工作台和调用上述命令。新会话通过文件和任务记录接手，不能假定继承 Codex 聊天。用户在新会话里的补充也不会自动写回已有任务。

交接时，生产任务通过 `board.py` 的 `Board.ask`、`pipeline.py` 的 `ask` 接入 `codex_chat.py` 的 Codex app-server。状态回写另走 `Board.sync_note`。演练与项目偏好补全还会用到 `codex exec`。更换桌面工具不会把上述调用改成 CodeBuddy 或 DeepSeek Harness。

**后续可选方案，尚未实施**　若 Lucas 决定增加后台选择，建议项目设置默认 AI，新建需求可单独选择，并把所选工具、模型和会话 ID 绑定到该需求。旧任务保留 Codex。跨工具交接需明确选择，重新提供必要上下文，避免自动把源码和附件转给另一家服务。接入时验证结构化输出、会话接续、附件、只读与可写目录、取消、超时及失败恢复。保留原有测试、安装和人工发布权限。另查 `purge.py` 的对话清理和网页里的 Codex 专属链接，避免误操作。
