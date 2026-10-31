# 实施步骤（二）：第 4–10 步

规则见 [rules.md](rules.md)，硬约束见 [README](README.md#硬约束)。第 0–3 步见 [steps-1.md](steps-1.md)。行号仅用于定位，以实际代码为准。

## 第 4 步：A 步定向修复（每题最多 1 次）

**背景**：调度器里本来就有反馈修复，入口是 `analysis.py` 的 `submit_repair` 和 `_question_with_repair_context`，覆盖解析失败、接收校验失败、逐题保存失败三种情况。但它有两个问题：

- 有回复存档时，`adapters.py` 第 416 行把 `max_auto_retries` 设为 0，修复实际上被关掉了；
- 修复请求会把整份候选重新发一遍。

**接口**：

- `OpenAICombinedAnalysisGateway` 增加关键字参数 `repair_budget: int = 0`，取值只能是 0 或 1。它和 `max_auto_retries` 互相独立：后者控制传输层重试，有存档时仍然是 0。
- `tagging_sync.py` 构造网关时，传 `repair_budget=1`。导入分析和补齐任务（`repair_missing_only`）都这样传。
- `_gateway_feedback_limit(gateway)` 改为返回 `max(repair_budget, max_auto_retries)`，结果限制在 0–5 之间。

**修复请求的内容**：

- `_question_with_repair_context` 在 `repair_context` 中增加 `"scopes": sorted(scopes)`。`QuestionAnalysisInput` 对 `repair_context` 的字段做白名单校验（约第 246–300 行），要允许这个新字段。
- 它有三处调用（约第 1431、1497、1650 行）：
  - 逐题保存失败（第 1650 行）时，`scopes` 取该题实际失败的 projection；
  - 整批解析失败或校验失败（第 1431、1497 行）时，`scopes` 取本次请求的全部 projection。
- 只在网关 `deferred_links=True` 时缩小修复请求，也就是题库的 `tagging_sync` 路径。`criterion_backfill` 和考试配置路径的修复请求保持原样（R9）。
- 缩小规则：遇到带 `repair_context` 的题，`_combined_prompt` 这样处理候选：
  - `scopes == ["training_criteria"]` 时，候选合同里只保留题型；
  - 其他情况下，候选按第 3 步的 A 步规则处理，只带题型和五维标签。
  - 两种情况都不带细项知识点和技能。回复格式的枚举也按第 3 步处理。

**不修复的情况**：传输异常、`AnalysisRecoveryError`、结果未知。这三种情况调度器现在就不会进入修复分支，保持不变即可。

**次数**：

- 修复请求的 `feedback_left` 为 0，所以每道题最多修复 1 次。
- A 步的请求上限是“首轮不超过题数 n，修复不超过 n”，用在第 8 步的确认文案中。

**测试**：在 `tests/test_api_question_bank_write_routes.py` 中，找到构造 `CombinedQuestionAnalysisModule` 的现有用例（约第 147–200 行），补充两组输入：

1. 第一次返回缺少某个难度特征，第二次返回完整结果：
   - 断言只发了 1 次修复请求；
   - 修复请求的知识候选只有题型；
   - 修复请求的 `repair_context.scopes` 正确；
   - 结果已保存。
2. 第一次就抛出传输异常：断言没有修复请求。

两组都要断言网关的总调用次数。

**完成标准：** 上述断言通过；考试路径（`DeferredCombinedQuestionAnalysisModule`）的修复行为不变；`--inventory` 不变。

## 第 5 步：截边界，丢弃候选外编号

**截边界**：位置是 `question_bank/models/tag_schema.py` 的 `_normalize_feature_int` 和 `_normalize_part_features`（约第 308–393 行）。

- 值是数字但超出 `PART_FEATURE_RANGES`：截到最近的边界，并在该小问的对象上写 `"corrections": [{"field": 字段名, "returned": 原值, "saved": 保存值}]`。
- 值不是数字或缺失：仍然报错，报错文字保持现有格式。
- 归一化会执行多次：`_normalize_part_features` 每次都按固定键重建小问对象（约第 378–390 行），`_with_quality` 中还会再执行一次 `TagAnalysis.from_dict`（`ai_tagging_service.py` 约第 2610、2737 行）。所以重建时要保留已有的 `corrections`，并与本次的校正合并。不能因为第二次看到的值已经在范围内，就把记录丢掉。
- `corrections` 跟着小问特征一起存入 `question_part_difficulty_features.features_json`，不需要迁移。
  - `standard_difficulty.py` 的 `build_part_records` 和 `save_assessment`（约第 119–133、228–233 行）按白名单取键，要把 `corrections` 加进去。
  - 确认读取方按字段名读取特征，不会因为多出一个键而算错。
- `ai_tagging_service.py` 的 `_with_quality` 把已校正的小问判为有效，并加一条不阻断的说明：“已校正：小问…的…由 x 改为 y”。

**候选外编号**：

- 先确认五维标签（能力、方法、思想、模型、特殊考法）的候选外编号，现在是否只丢那一条。
- 如果现在是整块拒收，就改为只丢那一条，并把丢弃情况记入质量说明。
- 能力标签丢完变成空时，判为无效。这样就会走第 4 步的定向修复。
- 在报告中写明改动前的实际行为。

**界面**：

- 题目详情显示小问难度的位置，有校正时加“已校正”字样，悬停显示原值和保存值。
- 可以通过搜索“公式难度”或 `part_features` 的前端用法找到这个位置。

**测试**：`tests/test_session_question_bank_sync_job.py` 约第 598–626 行。

- 现有断言要求 `knowledge: 3` 判为无效，并且“不截边界”。这条断言改为新的预期：
  - `quality_status` 为有效；
  - 该小问的 `knowledge == 2`；
  - `corrections` 为 `[{"field": "knowledge", "returned": 3, "saved": 2}]`；
  - 质量说明中含“已校正”。
- “缺少 computation”和“小问标识错误”两组的预期保持不变。
- `gateway.calls` 的断言保持不变。

**完成标准：** 上述断言通过；同一题的公式难度与按截边界后的值重新计算的结果相同；`--inventory` 不变。

## 第 6 步：渠道暂停

**位置**（三处，规则相同）：

- `question_bank/training_criteria/analysis.py` 中 `CombinedQuestionAnalysisModule` 的调度循环（约第 1287–1690 行）；
- `combined_analysis.py` 中 `DeferredCombinedQuestionAnalysisModule` 的调度（约第 2100–2160 行）；
- `knowledge_link_job.py` 的批次循环（约第 656–750 行）。

**规则**：

- 维护计数 `consecutive_channel_failures`。
- 请求以异常结束，且错误类别属于 `{"timeout", "connection", "rate_limit", "server_transient"}` 时，计数加 1。
- 收到任何回复都清零，包括无法解析的回复（`GatewayResponseParseError`）和没通过校验的回复。
- 其他类别的失败不改变计数。
- 计数达到 3：设置 `stop_scheduling = True`，`stop_category = "channel_paused"`。
  - `analysis.py` 中，剩余批次由现有的收尾循环（约第 1673–1681 行）记为 `channel_paused`；
  - 已经发出的请求照常等待返回。
  - 链接任务中，没发出的题在 summary 中写为 `not_sent`。
- 考试配置路径的 `DeferredCombinedQuestionAnalysisModule._run` 有两处不同：
  - 渠道错误分两个分支处理：`timeout` 和 `connection` 走 `outcome_unknown` 分支（约第 2107–2120 行），其他走普通失败分支。两个分支都要累加计数。已经因为 `outcome_unknown` 停止派发的，保持原有行为。
  - 剩余批次用 `record_unscheduled_cancellations`（约第 2023 行）记录，类别为 `channel_paused`。
  - 它的 `_analysis_error_category`（约第 2966–2984 行）缺少 `_error_category` 中按“rate limit”文字识别限流的兜底，要补上。
- `channel_paused` 的题从未发送，可以重新分析，不会重复收费。这与“结果未知”不同，不要混在一起。
- `tagging_sync.py` 的 `_combined_public_category` 增加 `channel_paused`，任务中心显示：“渠道连续出错，已暂停；N 道题未发送，可稍后重新分析，不会重复收费。”

**测试**：

- 在第 4 步的同一个用例中，加一组网关替身：每次调用都抛出 `server_transient`，准备 5 个以上批次。首个请求单发的机制保证请求按顺序执行。断言：
  - 恰好调用 3 次；
  - 其余题的类别都是 `channel_paused`。
- 在第 1 步的链接任务用例中，加同样的一组输入，断言调用 3 次。

**完成标准：** 三处调度都按规则暂停；断言通过；`--inventory` 不变。

## 第 7 步：步骤诊断

**考试与卡点**：位置是 `backend/step_diagnosis.py`。

- 第 194 行的 `key_step_scope` 对所有考试都设为真，删掉只限八上的条件。
- `_resolved_skill_keys`：
  - 先取直接的 `sk_`；
  - 没有直接的，再取 `supporting_prerequisite` 的 `sk_`；
  - 只取已解析的，同一步骤内去重。
- 歧义消解查询 `current_point_sk`（约第 237–265 行）中的 `role = 'direct'` 条件，改成同样的取法。
- 卡点统计接口 `/api/training/key-step-type-stats` 复用这里的结果，不需要另外改。

**题卡**：

- 在 `question_bank/services/question_skill_index.py` 的 `_profile_parts` 中，为每一题另外汇总 `diagnostic_skills`：直接技能，加上“没有直接技能的点”上的前置技能。快照中暴露为 `diagnostic_skills_by_question`。
- 原有的 `by_question` 保持不变，因为技能筛选、章节统计等功能还在用它。
- `question_read_service.py`（约第 2011–2022 行）的列表项新增字段 `diagnostic_skills`。前端 `question-insights.ts` 的卡点筛选改用这个字段，原有的 `skills` 字段不改含义。

**测试**：这项改动不涉及 `AGENTS.md` 中要求补测试的几类（分数、保存、恢复、费用、隐私），所以不新增测试。

- 用 `.test-runs/` 下的临时脚本和合成数据验证：八下考试会出现关键步骤；只有前置技能的步骤会计入卡点；有直接技能的步骤，统计结果与改动前相同。
- 结果写入报告，然后删除临时脚本。

**完成标准：** 临时验证结果已写入报告；`quick` 通过；分数、排名相关的现有测试不变。

## 第 8 步：界面

- 用户能看到的“联合分析”都改为“分析入库”：
  - `frontend/src/components/question-bank/TrainingCriterionReview.vue` 第 41 行；
  - `backend/jobs/manager.py` 约第 575 行，任务中心显示的进度文字。
  - 其他后端文字中，凡是会出现在接口返回或任务进度里的，都一并修改。
- 处理结果中，每道需处理的题都显示 `attention_reason`。位置在 `QuestionBankTodo.vue` 和 `QuestionRepairDialog.vue` 中现有的原因位置。
- **费用确认**：导入分析（`QuestionImportJobs.vue`、`PaperLibrary.vue`）和补齐对话框都显示请求上限，文案沿用 `ClassificationReserveDialog.vue` 第 135 行的写法：“本次最多发送 X 次请求：题目分析不超过 n 次，定向修复不超过 n 次，补关联不超过 2×⌈n/8⌉ 次。按服务商计费，结果未知时不会自动重发。”
  - X 是三项之和；
  - 补齐对话框中，n 按各步实际题数计算。
- 显示第 5 步的“已校正”和第 6 步的暂停提示。
- 只在用户使用的桌面窗口检查（见 `docs/testing/README.md` 的“界面验收范围”）。

**完成标准：** 前端规范检查、单元测试、类型检查通过；桌面窗口中，上述四处显示正确。

## 第 9 步：文档

在同一批提交中直接改写过时的句子，不在文末追加变更记录：

- `CONTEXT.md`：
  - 分析入库，包括 A 题目分析和 B 补关联；
  - 三个状态的定义（R1）和字段分三类（R2）；
  - 关键步骤“每步必有结论”；
  - “已校正”。
- `docs/product/KNOWLEDGE_AND_TRAINING.md`：
  - 删除“八下尚无题型的章用本章学科网细项知识点”；
  - 题型、知识点、关键步骤按 R3–R5 改写；
  - 补齐流程改为单次 `missing_links`；
  - 卡点按 R6 改写；
  - “联合分析”改为“分析入库”。
- `docs/product/GRADING.md`：
  - 步骤诊断按 R6 改写；
  - 写明考试路径仍是一次整份分析（R9）；
  - 用语改为“分析入库”。
- `ARCHITECTURE.md`：题库路径改为两步分析，B 步通过 `knowledge_link` 任务接续；更新用语。
- `docs/security/SECURITY.md`、`docs/maintenance/storage-policy.md`：只改用语。
- `docs/requests/README.md`、`open-items.md`：在本目录那一行写明已实现的部分和仍待授权的事项。
- 运行 `tools/check_documentation.py`。

**完成标准：** 文档检查通过；在权威文档、前端源码，以及后端会返回给页面的文字中搜索“联合分析”，没有结果。代码注释和发给模型的提示词不在此列。

## 第 10 步：收尾验证

1. 运行 `tools/run_test_suite.py --inventory`，确认是 22/114/114。然后运行 `quick` 和 `full`。`full` 包括前端规范检查、单元测试、类型检查、独立构建和真实浏览器复核。
2. 确认端口 8016 没有被其他任务占用后，运行 `npm run e2e:question-bank`。这个入口使用真实本地 API 和合成数据，只能使用模型替身，不配置真实密钥。
3. 用第 3 步的同一批合成题，报告 A 步请求在新旧两种方式下的字符数和知识候选条数。
4. 按 [README 的收尾报告格式](README.md#收尾报告格式)写出报告，并逐条列出[待授权事项](README.md#待授权事项本轮不做)，这些事项不执行。

**完成标准：** 所有测试入口都通过；报告的每一项都有内容；工作区中只剩其他任务原本就有的未提交文件。
