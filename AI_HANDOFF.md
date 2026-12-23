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

**代码基线**　工作台的公开仓库为 [Lucas-Fong/personal-devops-platform](https://github.com/Lucas-Fong/personal-devops-platform)，采用 [MIT 许可证](LICENSE)。`8034ddf` 是初始化提交。`6ac459b` 保存了 2026-12-19 多 AI 改造前的成果，包括通用软件开发流程、Nexus 单独与联合验收、部分验收及相关界面。每次接手都要用上面的命令确认当前版本。Git 只保存代码和说明，任务、项目绑定、目录授权与登录状态在本机。

「DevOps 开发平台」当前从本地 main 开工，验收后快进合并到本地 main。工作台创建的独立任务副本只含已提交内容。接续未提交的修改时先核对本机当前目录和正在编辑的文件。避免两个 AI 同时改同一工作树。工作台本身的合并、推送和运行版重载是三个独立操作。按用户当次授权执行，验收后如要更新正在使用的服务，先确认任务已收尾，按下文重载。

## 开发工作台

产品优先提供中文浏览器界面，支持多项目并发、AI 调度、进度查看和人工验收。沿用 Python 服务、SQLite 和原生网页，按实际需要选择技术，无需把工作台打成 Mac 应用。新功能建议独立分支，接续修改保留当前成果。不要顺手重置、清理或提交别人的修改。

| 要改的功能 | 先读这些文件 |
| --- | --- |
| 启动、运行副本、本机接口 | `devops`、`server.py` |
| 软件验收、历史回归、实测与连续打回 | `acceptance.py`、`board.py`、`review_batch.py`、`pipeline.py`、`tests/test_acceptance.py`。规则按创建时的 `reviewPolicy` 生效，不回填旧任务。 |
| 状态、调度、任务记录与并发 | `board.py`、`integration.py`、`review_batch.py` |
| 项目创建、偏好、通用开发与文稿交付 | `project_setup.py`、`projects.py`、`workflow.py` |
| AI 角色、模型、选择、执行、会话和交接 | `providers/`（`global_pool`/`project_pool`/`pool_limit`）、`board.py` 的 `dispatchPending`/`dispatch_job`/`ask`/`switchProvider`、`pipeline.py` 的 `ask`、`codex_chat.py`、`tests/test_providers.py` |
| 附件、Notion 和清理 | `attachments.py`、`notion_sync.py`、`purge.py` |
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

## 换 AI 继续工作

**桌面工具接手源码**　用 WorkBuddy、DeepSeek Harness、CodeBuddy 或 Codex 在本机打开这个目录。按本文开头核对 Git 和原任务。每次交接说明本轮目标、用户限制、分支和提交、未提交文件、已验证和未验证的路径、运行版是否已重载。不要把私有对话全文或凭证写入仓库。在外部会话里追问不会自动更新工作台。

**工作台派发新任务**　项目选「DevOps 开发平台」可开发工作台本身，选「Nexus」可安排应用开发。先在「调度设置」测试对应 AI，选择「调度 AI」及其模型，并在「执行 AI 池」勾选参与执行的 AI、为每个 AI 分别设置模型和并行上限。新需求若在提交时直接指定执行池内的 AI 则直接执行；否则带 `dispatchPending`，由调度 AI 从执行池候选中只读分派；`./devops add --ai codebuddy` 指定的 AI 不在池内时仍进入分派，失败时回退池内第一个 AI。项目配置可从全局池限定子集并覆盖模型与并行上限（`executePool`）。命令行用 `./devops add --project 'DevOps 开发平台'` 从标准输入读取原文，明确排队后才执行。省略项目会发给 Nexus，务必核对。可用 `./devops add --help` 查看本版接入清单。WorkBuddy 可作为外部开发工具，目前工作台的腾讯后台入口是 CodeBuddy CLI。

**同一需求跨 AI 交接**　用户同意更换后，在原卡操作。执行中先暂停该条，等进程和对话同步结束。选择「更换 AI」并确认。新 AI 按原状态继续，在下一次模型调用时收到原要求、反馈、计划、验收条件、可用附件、差异文件和诊断摘要，可读当前独立工作目录。旧会话 ID 保留，不跨工具续用。已暂停或出错的需求还需继续或重试，待验收任务经打回才重新开发。联合任务、已授权合并或正在等待构建授权时不直接更换。没有自动转发或自动重派。

## 新增后台接入模块

1. 参照 `providers/codebuddy.py` 或 `providers/dsh.py` 新建模块，在 `providers/__init__.py` 显式导入并加入 `REGISTRY`。声明稳定的 `ID`、显示名 `NAME`、固定命令 `EXE`、图片能力 `IMAGES`、Codex 深链能力 `CHAT_LINK`。启动复制清单、命令行选项、设置、项目、任务选择器和并行限制共用注册表。不要接收用户传入的可执行路径或命令模板。
2. 实现 `run`，接收本轮目录、规则、输入、输出 schema、权限、超时、停止信号、可选会话和 `model`。校验目录、会话和最终成功状态，只有确认归属后才用 `on_thread` 记录会话和可取得的模型名。返回最终 JSON 对象，字段由 `pipeline.ask` 校验。保留只读拆解、限定目录写入、禁用无关工具和取消进程组。错误要明确返回，不能偷偷切到另一家服务。
3. 仅支持只读回执的工具实现 `receipt`。跨工具不要打开、写入或删除其他后台的会话。登录和模型配置由相应 CLI 管理。测试补全、拆解、修改、续聊、异常输出、暂停、附件和交接，使用临时仓库核验实际文件。工作台继续负责 Git、测试、安装、验收和发布。
4. 实现 `models()`，从工具本身取得可选模型，返回模型 ID 和显示名的二元组列表。列表有短时缓存。只取清单，不读取或复制认证信息。执行入口使用 `providers.model_for` 解析已冻结的任务模型和项目覆盖。全局 `providerModels` 保留未启用 AI 的默认选项，能否自动分派仍由 `executePool` 决定。校验模型下拉框在调度设置、Nexus 和绑定目录的软件项目中都能正确保存和回显。

## 并行开发和排队合并

- Nexus 部分验收由 `review_batch.py` 根据保留项决定后续操作。保留项需要实测时，`batch.recheck` 表示重新构建的验收批次，即使只有一项也要安装、重新实测并由 Lucas 再次验收。只有无需实测且已明确授权合并的保留项能使用 `batch.partial` 直接进入发布复测。不得把重新安装操作视为推送授权。

- 工作台和 Nexus 的项目并行上限分别由项目配置控制，实际并发还受执行池、AI 名额、同一区域和前置依赖限制。测试与打包独立限流。合并、安装与回退共用互斥的执行位置。进入合并队列的先后由本机验收顺序决定，冲突返修不占用这个位置。
- 工作台绑定仓库由启动器传入 `NEXUS_DEVOPS_PLATFORM`，仅该目录的本地 main 交付使用专用队列。入口见 `merge_queue.py`、`board.py`、`workflow.py` 和 `integration.py`。启动器复制的文件清单中要保留 `history.py` 和 `merge_queue.py`。运行版变更仍须选择没有在途任务的时间重载。
- 工作台开工和交付前检查本地 main。看到未提交提示时先核对内容、归属和未跟踪文件，避免强行清理或自动提交。新任务的候选提交落后时自动迁移。升级时已停在待验收的旧卡只预检，点卡片上的更新按钮再迁移。原工作目录保留在上一代。本机验收仅在迁移前后的 Git 路径、模式和新旧对象完全相同且复测成功时沿用。冲突修复、补充需求、换模型和暂停均不能沿用迁移中的授权。
- 工作台自动复测使用导出的候选版本，在隔离环境内运行 Python 编译检查、集成/项目/队列测试及全部前端测试。完整开发回归仍按本文上方两条命令执行。Nexus 保留独立工作树、安装版验收、完整复测和版本标签规则。新 SHA 必须重新验收，禁止把工作台的本地合并授权用于远端。
- D-001 支持在原卡切换模型，用本机清单校验，保留会话历史与工作目录。D-002 的「历史代码」可以查看项目仓库和需求副本中的提交及文件差异。验收故障需要区分卡片原提交 `sha`、本地交付提交 `deliveredSHA` 与 Nexus 正式发布提交 `releaseSHA`。
