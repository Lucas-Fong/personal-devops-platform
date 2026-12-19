# Nexus DevOps 工作台

用简体中文回复。这个目录存放工作台代码。Nexus 是相邻的独立项目。

- Codex、CodeBuddy、DeepSeek Harness、WorkBuddy 或其他 AI 接手时，先读 [AI_HANDOFF.md](AI_HANDOFF.md)，核对本地未提交改动和工作台实际状态。切换对话工具不会改变后台执行任务的 AI。
- 用户说「打开工作台」时先在这里运行 `./devops start`，Codex 使用 open_in_codex 把返回的本机 URL 作为 browser 打开，其他工具使用本机浏览器。通过 `./devops list` 查看当前队列。
- 新任务按单条指定、项目默认、全局默认依次选 AI。用户指定时可给 `./devops add` 加 `--ai codex`、`--ai codebuddy` 或 `--ai dsh`。已有任务通过原卡「更换 AI」交接，未经用户授权不要改送其他服务。工作台自身的项目名为「DevOps 开发平台」，与 Nexus 分开。
- 用户明确要求给 Nexus 提交需求或排队开发时，使用 `./devops add` 保存用户原文并报告实际编号。命令是进程参数，不能把用户输入当成 shell 代码。讨论、询问状态、调整工作台本身都不应生成 Nexus 任务。
- 需求和进度保存在工作台中。接续已有任务先读当前记录，避免重复创建。验收由 Lucas 在本机工作台操作。Nexus 点击「验收通过并合并 main」即授权自动复测并合并该提交到 GitHub main，沿用正式版本号与标签流程。其他项目、演练、Notion 指令和历史验收记录不触发自动推送。
- 修改工作台时保护正在运行的任务和现有队列，用独立临时数据目录测试。运行 `python3 -m unittest discover -s tests -v`，同时核对 Codex 侧栏的真实操作路径。
