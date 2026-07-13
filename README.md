# 今日AI看点：AI新闻研究与深度解读视频生成

这是一个本机单用户应用，将指定日期的 AlphaSignal 邮件新闻转换为可追溯的中文研究报告，并进一步生成“今日AI看点”风格的单新闻深度解读视频。

项目严格分成两个阶段。研究阶段负责查找邮件、联网核实事实并保存结构化知识；视频阶段只读取已经保存的研究结果，结合固定风格指南调用独立的视频生成模型。两个阶段使用不同的模型配置，互不混用。

## 完整工作流程

### 阶段一：邮件定位与联网研究

1. 用户在网页输入邮件日期和新闻标题。
2. 程序优先通过只读 IMAP 访问 QQ 邮箱；失败后回退 Gmail。
3. 程序从目标 AlphaSignal 邮件中提取新闻并进行标题匹配。
4. OpenRouter 上的研究模型联网核实新闻，要求至少两个来源并输出结构化结论。
5. 研究结果自动保存为：

```text
data/research/<日期>/<新闻标题>/vNNN/research.md
data/research/<日期>/<新闻标题>/vNNN/research.json
```

研究阶段使用以下配置：

```env
OPENROUTER_API_KEY=
OPENROUTER_MODEL=x-ai/grok-4.5
OPENROUTER_BASE_URL=https://openrouter.ai/api/v1
```

### 阶段二：单新闻深度解读视频生成

1. 视频脚本读取第一阶段生成的 `research.json`。
2. 按照 [视频风格指南](docs/video_style_guide.md) 动态读取报告中实际存在的内容，根据场景时长和中文旁白语速拆分场景；不会为缺失内容强行创建空场景。
3. 默认先使用文本模型把研究报告精简成目标时长内的口播脚本，并缓存为 `video_script_concise.json`；然后生成 `generation_plan.json`。这一步不会提交视频任务，但首次精简会产生一次少量文本模型费用。
4. 用户确认计划后，通过 `-Execute` 显式调用独立视频模型。
5. 每个动态场景都把对应研究内容作为视频模型的指导提示词；只有核心机制确实涉及算法、架构或计算过程时才启用黑底技术动画。
6. 每个场景生成一个短视频片段，任务完成后自动下载并合并为 `final.mp4`。
7. 输出保存在：

```text
data/videos/<日期>/<新闻标题>/vNNN/
├── generation_plan.json
├── clips/
└── final.mp4
```

视频阶段使用独立配置：

```env
VIDEO_API_KEY=
VIDEO_MODEL=google/veo-3.1-fast
VIDEO_BASE_URL=https://openrouter.ai/api/v1
VIDEO_ASPECT_RATIO=9:16
VIDEO_RESOLUTION=1080p
VIDEO_SCENE_DURATION=8
VIDEO_NARRATION_CHARS_PER_MINUTE=250
VIDEO_SCRIPT_MODE=concise
VIDEO_SCRIPT_TARGET_SECONDS=80
```

`VIDEO_NARRATION_CHARS_PER_MINUTE` 用于根据每个场景的时长计算旁白上限，默认 250 字/分钟，应保持在风格指南建议的 220–280 字/分钟范围内。

`VIDEO_SCRIPT_MODE=concise` 为当前默认模式，文本模型会在不增加新事实的前提下重写口播稿，并按 `VIDEO_SCRIPT_TARGET_SECONDS` 限制场景数。内部仍保留 `full` 模式以生成完整长视频；当前前端尚未暴露此选项。精简层默认复用研究阶段的 `OPENROUTER_API_KEY` 和 `OPENROUTER_MODEL`，也可通过 `VIDEO_SCRIPT_API_KEY`、`VIDEO_SCRIPT_MODEL` 和 `VIDEO_SCRIPT_BASE_URL` 独立覆盖。

视频模型必须支持 OpenRouter 异步视频生成 API、目标画幅、分辨率和时长。模型能力和价格可能变化，执行前应在 OpenRouter 的视频模型列表中确认。`-Execute` 会产生真实费用。

## 初始化

在 PowerShell 中进入项目目录：

```powershell
cd E:\generate_video
.\scripts\setup.ps1
```

脚本只在当前项目创建 `.venv`、`.cache` 和 `tmp`，并从示例创建 `secrets\.env`。随后编辑 `secrets\.env`，填写研究、邮箱和视频模型配置。

邮箱必须使用授权码或应用专用密码，不要填写 QQ 密码或 Google 主密码。程序以 `readonly=True` 打开收件箱，并通过 `BODY.PEEK[]` 读取邮件，避免修改已读状态。

## 运行研究网页

```powershell
.\scripts\start.ps1
```

打开：

```text
http://127.0.0.1:8000
```

输入日期和新闻标题并等待研究完成。成功后页面会显示研究文件路径。

## 创建视频生成计划

先对已经生成的 `research.json` 运行计划模式：

```powershell
.\scripts\generate_video.ps1 -Report ".\data\research\2026-06-20\Unsloth-shrinks-GLM-5-2-by-84-so-it-runs-locally-on-a-256GB-Mac\v004\research.json"
```

检查对应 `data\videos\...\generation_plan.json`。该命令不会调用视频模型。

## 实际生成视频

确认场景计划、账户余额、视频模型能力和预计费用后运行：

```powershell
.\scripts\generate_video.ps1 -Report ".\data\research\2026-06-20\Unsloth-shrinks-GLM-5-2-by-84-so-it-runs-locally-on-a-256GB-Mac\v004\research.json" -Execute
```

脚本会轮询每个异步任务、下载视频片段并合并为 `final.mp4`。已有片段只有在 FFmpeg 可完整解码时才会复用；下载使用临时文件并在校验后原子替换，中断或损坏的片段会重新生成。

## 低成本视频测试

在生成完整视频前，建议先使用测试模式。测试模式只选择第一个实质内容场景“结论钩子”，按 `VIDEO_SCENE_DURATION` 生成一个短片；默认约8秒，不会提交整套场景：

```powershell
.\scripts\generate_video.ps1 -Report ".\data\research\2026-06-20\Unsloth-shrinks-GLM-5-2-by-84-so-it-runs-locally-on-a-256GB-Mac\v004\research.json" -Test
```

上面的命令只创建 `generation_plan_test.json`，不产生费用。确认测试提示词后执行：

```powershell
.\scripts\generate_video.ps1 -Report ".\data\research\2026-06-20\Unsloth-shrinks-GLM-5-2-by-84-so-it-runs-locally-on-a-256GB-Mac\v004\research.json" -Test -Execute
```

测试视频输出为对应目录下的 `test-preview.mp4`，测试片段存放在 `test-clips/`，不会覆盖完整视频。

## 测试与清理

```powershell
.\scripts\test.ps1
.\scripts\clean.ps1
```

清理脚本只删除可重建缓存和临时目录，不删除研究报告、生成视频、数据库、凭据或虚拟环境。

## 当前边界

- 视频模型一次通常只生成数秒内容，因此项目采用多场景生成再合并，而不是把整篇报告一次提交给模型。
- 当前版本使用视频模型自身生成的场景音频。统一中文旁白、精准字幕、背景音乐混音和真实新闻素材自动采集属于后续增强阶段。
- 模型生成画面不能作为新闻事实证据；报告中的来源仍是事实依据。
- 视频生成不符合零数据保留模式。提交前应确认第三方视频提供商的数据处理规则。
