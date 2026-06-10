# Project Agent Instructions

## Communication

- 用中文和用户沟通，除非用户明确要求英文。
- 默认保持改动小、可回滚，并优先遵循本仓库现有计划。

## Required Plan Workflow

- 修改任何代码、测试、脚本或项目文档前，必须先读取：
  `docs/plans/2026-05-17-subtitle-translation-and-tagging.md`
- 开始任务前，先确认计划文件中对应 checklist 项仍是未完成状态。
- 如果计划里没有覆盖当前要做的任务，先把新的 checklist 项追加到计划文件，再修改代码。
- 完成一个计划项后，必须把计划文件里的对应 `[ ]` 改成 `[x]`，并在该项后面补一段简短完成说明或验证命令。
- 计划文件是唯一任务状态来源；不要另建独立状态文件来追踪 Agent 工作进度，除非用户明确要求。

## File Safety

- 不得修改、删除、移动、重命名或覆盖 `/Volumes/Expansion 1/to_be_uploaded_srts` 内的任何内容。
- 默认只允许写入当前项目目录和 `/Volumes/Expansion 1/translated srts`。
- 输出目录不得设置为源目录本身，也不得设置为源目录的子目录。
- 任何覆盖已有译文或元数据的行为都必须通过显式 `--force` 实现；默认行为必须跳过已有输出。

## Implementation Defaults

- 翻译输出使用语言子目录：`zh-CN/` 和 `en/`，并保留源文件相对路径和原文件名。
- SRT 处理必须保留 cue number、timestamp、空行结构、换行风格和文件名。
- 长任务必须支持断点续跑；正式输出文件、任务状态和缓存都可以作为 checkpoint。
- 成人检索标签只能用于合法成人内容搜索；不得输出性化未成年或年龄不明确的标签。

## Verification

- 每次完成代码修改后，运行与改动范围匹配的最小验证。
- 如果没有运行验证，最终回复必须说明原因和剩余风险。
- 最终回复保持简洁：说明改了什么、在哪里、怎么验证、是否有剩余风险。
