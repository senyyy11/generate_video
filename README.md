# 今日 AI 看点：新闻研究与视频生成工作台

这是一个面向本机单用户的 AI 新闻生产工具。用户输入日期和新闻名称后，系统从 AlphaSignal 邮件中找到对应新闻，联网生成中文研究报告；用户在网页中逐步确认研究文档、视频场景脚本和可选的精简脚本，最后再明确提交付费视频生成任务。

项目的核心原则是：每个阶段先落盘、再由人工确认；研究与视频生成互相衔接，但不会因为页面刷新或服务重启而要求重新跑完整流程。

## 当前支持的功能

- 通过只读 IMAP 查找指定日期的 AlphaSignal 邮件，优先使用 QQ 邮箱，失败时可回退 Gmail。
- 同时适配 AlphaSignal 工作日的多新闻邮件和周日单篇 Deep Dive 邮件。
- 根据用户输入的新闻名称，在目标邮件正文中匹配并提取该条新闻，而不是用整封邮件做研究。
- 通过 OpenRouter Web Search 进行联网研究，每个研究任务只调用一次研究模型。
- 将模型原始响应保存到本地；以 Markdown 为权威文档，再由纯本地解析器派生结构化 JSON。
- 在网页中编辑研究 Markdown；保存时同步更新 Markdown、JSON 和解析警告，不调用模型修复格式。
- 根据确认后的研究内容生成完整视频场景脚本，并支持逐场景编辑名称、时长、叙事作用、旁白和画面提示词。
- 完整脚本支持 7–30 个场景；可选精简脚本支持 7–20 个场景。
- 场景时长可在 4–12 秒内动态分配；自动脚本目标总时长为 60–150 秒，所有脚本硬上限为 240 秒。
- 用户可直接用完整脚本生成视频，也可生成、编辑精简脚本，并随时回退到完整脚本。
- 视频生成前二次确认付费操作；逐场景保存远端任务 ID、下载并校验视频片段，最后通过 FFmpeg 合并。
- 网络中断或服务重启后，可从历史任务恢复文档、脚本、视频结果和仍可轮询的远端视频任务。
- 提供独立的数据清理页面，按版本目录中所有文件的最新修改时间列出超过 7 天的内容，由用户勾选并确认后删除。
- 所有研究报告、脚本、视频和任务状态默认保存在当前项目，不依赖云盘或额外存储账号。

## 网页工作流程

1. 输入邮件日期和新闻名称，点击“开始研究”。
2. 系统读取当天 AlphaSignal 邮件，提取匹配新闻并完成一次联网研究。
3. 在网页中检查和修改 Markdown 研究文档。解析不完整时会显示警告，但不会丢弃模型返回内容，也不会阻止继续操作。
4. 确认文档后生成完整视频场景说明，在网页中修改并保存实际要提交的旁白和提示词。
5. 选择“直接生成视频”，或先点击“精简视频脚本”。
6. 精简结果可继续修改；可以回退到完整版本，也可以用精简版本生成视频。
7. 确认付费提示后，系统在后台生成场景片段、下载校验并合并最终视频，网页显示实时进度和结果链接。

网页顶部的“继续之前的任务”会从 SQLite 数据库和本地文件恢复状态，不会重新读取邮箱或重复联网研究。右上角的“主页面”和“数据清理”用于切换生产流程与本地数据管理。

## 研究阶段的设计

研究模型被要求返回带固定中文章节的 Markdown，包括概述、事件内容、背景、核心机制、重要性、影响、争议、时间线、视频要点、核心结论与证据和来源。

每次研究的处理顺序为：

```text
一次联网模型请求
  → 保存完整 API 响应
  → 保存 research.md
  → 本地解析 Markdown 和引用注释
  → 生成 research.json 与解析警告
  → 前端人工确认
```

`research.md` 是人工编辑的权威内容，`research.json` 是可以由 Markdown 本地重建的派生文件。标题缺失、来源不足、无效 URL 或结论没有可识别引用时只会形成 `research_parse_warnings`。研究阶段关闭 SDK 自动重试，不使用第二个格式模型，也不会为了修复 JSON 再调用研究模型。

用户主动勾选“忽略已有结果，重新研究”会创建新版本，并产生一次新的研究调用。

## 视频阶段的设计

完整场景由本地逻辑从人工确认后的结构化研究内容生成。精简功能会把人工确认后的完整场景交给文本模型重写，不会绕过用户修改重新读取原始研究报告。精简模型和研究模型可共用配置，也可以独立配置；当模型输出不满足约束时，精简阶段最多尝试两次，这与“研究阶段只调用一次”是两个独立边界。

视频生成使用独立的视频 API Key 和模型。每个场景都会单独创建异步视频任务，因此场景数量直接影响费用。系统会在提交前检查模型、画幅、分辨率和时长能力；场景提示词或时长发生变化后会产生新的指纹，不会误用旧片段。

每个远端任务的 ID 和状态保存在 `video_execution_full.json` 或 `video_execution_concise.json`。临时 TLS/网络错误会按配置重试；服务重启后，仍处于可轮询状态的任务可以继续处理。供应商已经明确标记失败的任务不会被显示成“可继续轮询”，重新提交前网页会提示可能产生新费用。

## 本地数据目录

同一日期、同一新闻可以有多个 `vNNN` 版本：

```text
data/
├── app.db
├── research/<日期>/<新闻标题>/vNNN/
│   ├── research_response_raw.json
│   ├── research.md
│   └── research.json
└── videos/<日期>/<新闻标题>/vNNN/
    ├── generation_plan_full.json
    ├── generation_plan_concise.json       # 使用精简功能后生成
    ├── video_script_concise.json          # 精简模型的缓存结果
    ├── video_execution_full.json          # 完整版远端任务状态
    ├── video_execution_concise.json       # 精简版远端任务状态
    ├── clips-full/ 或 clips-concise/
    └── final-full.mp4 或 final-concise.mp4
```

`data/app.db` 保存任务状态和文件路径。网页中的文件链接是查看或另存副本的入口，文件本身已经自动保存在项目目录中。

## 安装

需要 Windows PowerShell 和 Python 3.11 或兼容版本。安装脚本会在项目内创建独立虚拟环境，不修改全局 Python 环境。

```powershell
cd E:\generate_video
.\scripts\setup.ps1
```

首次运行后编辑 `secrets\.env`。不要把真实 API Key、邮箱授权码或应用专用密码提交到 Git；仓库只保留空值示例 `secrets\.env.example`。

最小研究配置：

```env
OPENROUTER_API_KEY=
OPENROUTER_MODEL=x-ai/grok-4.5
OPENROUTER_BASE_URL=https://openrouter.ai/api/v1

QQ_MAIL_ADDRESS=
QQ_MAIL_APP_PASSWORD=
QQ_MAIL_IMAP_HOST=imap.qq.com
QQ_MAIL_IMAP_PORT=993
```

邮箱字段应填写 QQ 邮箱授权码或 Gmail 应用专用密码，不能填写账户主密码。程序以只读模式打开邮箱，并使用 `BODY.PEEK[]` 读取正文，避免改变邮件已读状态。

视频生成配置：

```env
VIDEO_API_KEY=
VIDEO_MODEL=google/veo-3.1-fast
VIDEO_BASE_URL=https://openrouter.ai/api/v1
VIDEO_ASPECT_RATIO=9:16
VIDEO_RESOLUTION=1080p
VIDEO_NARRATION_CHARS_PER_MINUTE=250
VIDEO_SCRIPT_TARGET_SECONDS=80
VIDEO_POLL_INTERVAL_SECONDS=30
VIDEO_JOB_TIMEOUT_SECONDS=1800
VIDEO_NETWORK_RETRIES=5
```

精简脚本默认复用研究模型配置。需要分开计费或使用其他文本模型时可设置：

```env
VIDEO_SCRIPT_API_KEY=
VIDEO_SCRIPT_MODEL=
VIDEO_SCRIPT_BASE_URL=
```

Gmail 是可选后备邮箱，完整可用字段请参考 `secrets\.env.example`。模型支持的时长、画幅、分辨率和价格可能变化，实际生成前应确认当前供应商能力和账户余额。

## 启动

```powershell
.\scripts\start.ps1
```

浏览器打开 [http://127.0.0.1:8000](http://127.0.0.1:8000)。如果修改了 `.env` 中的模型或密钥，需要重启后端服务；重启后从历史任务继续即可，无需重新研究。

如果 PowerShell 执行策略阻止脚本，可以直接运行：

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

运行日志写入 `logs\app.log`。

## 数据清理

页面启动时会扫描一次清理候选项，但不会后台定时删除，也不会自动删除任何文件。

- 判断依据是 `vNNN` 目录及其所有子文件的最新修改时间，不是邮件日期目录名。
- 研究目录与视频目录按同一任务版本合并展示。
- 超过 7 天未更新的版本默认勾选，用户可以取消任意项目。
- 只有点击删除并再次确认后，才会删除最终勾选的版本。
- 正在读取、研究、精简或生成视频的任务不会出现在清理候选中。
- 删除范围被限制在 `data/research/.../vNNN` 和 `data/videos/.../vNNN`，不会触及数据库、凭据、日志或项目代码。

## 命令行兼容入口

网页是推荐入口。也可以直接从已有 `research.json` 生成计划：

```powershell
.\scripts\generate_video.ps1 -Report ".\data\research\<日期>\<新闻标题>\v001\research.json"
```

默认只创建计划，不产生视频费用。确认后显式执行：

```powershell
.\scripts\generate_video.ps1 -Report ".\data\research\<日期>\<新闻标题>\v001\research.json" -Execute
```

低成本测试模式只选择第一个实质内容场景：

```powershell
.\scripts\generate_video.ps1 -Report ".\data\research\<日期>\<新闻标题>\v001\research.json" -Test
.\scripts\generate_video.ps1 -Report ".\data\research\<日期>\<新闻标题>\v001\research.json" -Test -Execute
```

## 测试与本地缓存清理

```powershell
.\scripts\test.ps1
.\scripts\clean.ps1
```

也可以直接运行：

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

`clean.ps1` 只清理可重建的缓存和临时文件，不删除研究报告、视频、数据库、凭据或虚拟环境。

## 安全与当前边界

- `secrets/.env`、数据库、日志、研究数据和生成视频都在 `.gitignore` 中，不应上传到公开仓库。
- 邮件读取是只读操作；文件删除必须经过前端勾选和二次确认。
- 视频生成是真实付费操作。完整或精简版本通常包含多个独立场景任务，执行前请检查费用。
- 当前使用视频模型自身提供的场景音频；统一中文配音、精准字幕、背景音乐混音和真实新闻素材自动采集尚未实现。
- AI 生成画面不能作为事实证据，研究报告中的原始来源才是事实依据。
- 视频会提交给第三方模型提供商，不适用于要求零数据留存的内容。
