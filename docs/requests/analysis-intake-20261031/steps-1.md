# 实施步骤（一）：第 0–3 步

规则见 [rules.md](rules.md)，硬约束见 [README](README.md#硬约束)。每一步都写了“完成标准”：全部满足后单独提交，再进入下一步。

本文的行号依据 2026-10-31 的工作区，仅帮助定位，改动前以实际代码为准。

## 第 0 步：基线

1. 用 `git status --short` 和 `git diff <文件>` 判断每个未提交改动属于哪个任务。
   - **八下打标任务**：之前会话中 Codex 的修改，记录在 `docs/requests/baxia-*.md`。改动集中在打标、分析、补齐、关联、`type_detector.py`、`tag_schema.py` 及对应前端文件。
   - **考后讲评任务**：未跟踪的 `backend/review_lessons/`、`backend/api/routers/review_lessons.py`、`backend/api/schemas/review_lessons.py`、`frontend/src/api/review-lessons.ts`、`frontend/src/components/results-center/ReviewLesson*.vue`、`useReviewLesson.ts`、`frontend/src/styles/review-lessons.css`、`docs/requests/post-exam-review-prototype-20261031/`，以及已跟踪文件中与它相关的改动。
   - **其他文档**：`docs/requests/student-knowledge-map-prototype-20261031/`、`docs/requests/knowledge-relations-evidence-audit-20261031.md`。
   - **本交接文档**：`docs/requests/analysis-intake-20261031/`，以及 `docs/requests/README.md`、`open-items.md` 中指向它的行。
   - **其他未归类文件**：例如 `backend/llm/transport.py`、`backend/repositories/results.py`、`backend/api/routers/assembly.py`。逐个看 `git diff`，按内容判断归属。
2. 只提交八下打标任务和本交接文档，其他任务保持未暂存。同一文件里混有多个任务的改动、无法拆开，或判断不了归属时，先问用户。
3. 运行 `tools/run_test_suite.py --inventory` 和 `quick`，记下已有的失败。

**完成标准：** 八下相关修改已单独提交；`git status` 中其他任务的文件仍未暂存；基线测试数量（22/114/114）和 `quick` 的结果已记入工作笔记，供收尾报告使用。

## 第 1 步：B 步补关联（`missing_links` 模式）

位置：`backend/jobs/knowledge_link_job.py`。新增一种模式，不改原有 `missing_only`、`regenerate`、`missing_skills`、`missing_knowledge` 四种模式的行为。

**接口**：payload 为 `{"question_ids": [...], "mode": "missing_links", "authorization"?: {"request_limit": int}}`。`question_ids` 必须给出，规则与 `missing_skills` 相同。

**每题要发送的判定点**（基于当前证据版本和活动标准）：

- **技能缺口点**：非客观判定点，在 `effective_evidence_point_knowledge_links` 中没有任何已解析的 `sk_` 关联（直接、前置都不算），而且没有有效的逐点理由（见下文“理由”）。注意，现有的 `covered` 查询只统计直接关联（第 355–375 行），本模式要把前置也算作已覆盖。
- **知识缺口**：整题没有第 3 级细项覆盖（判定见 [R4](rules.md#r4-细项知识点)）时，发送该题全部判定点，包括客观判定点。
- 每个点在请求中只出现一次，并带上 `needs_skill: bool`，标明它是不是技能缺口点。

**候选**：沿用 `_candidates()` 在 `missing_skills` 下的结果，即合同中可链接的细项、小节、技能，加上更早册别的小节，再去掉题型键（`is_type_key`）。`_candidates()` 目前不保留合同条目的 `volume_id`（约第 526–553 行），本模式要把它带上，供下文判断技能所属学期。

**提示词和回复格式**：

- 只在本模式下改动。`link_request_schema()` 增加 `mode` 参数；本模式下，每个点的对象增加必填字段 `no_match_reason: string`。`build_knowledge_link_gateway` 目前不带参数调用它（约第 210 行），要改为按 `request["mode"]` 传入。其他模式的请求保持字节不变。
- 在 `_LINK_RULES` 之后追加本模式规则：
  - 每道题至少给一个判定点关联 1 个 `level=3` 的细项；
  - `needs_skill=true` 的点二选一：在 links 中给 1 个 `sk_` 技能，或在 `no_match_reason` 写“本小节无合适技能：<理由>”；
  - 其他点的 `no_match_reason` 写空串；
  - 以前学期的技能只能标 `supporting_prerequisite`。
- 本模式不使用原规则中“连小节也不能确定时返回空 links”这句退路。

**接收时的本地规则**（在第 798–853 行的循环中增加）：

- `sk_` 候选的 `volume_id`（来自合同候选条目）早于本题册别时，把角色改为 `supporting_prerequisite`，并在 `downgraded_links` 中记 `reason_code="earlier_volume_skill"`。中考题不改角色。
- 继续执行 `_constrain_skill_links`（客观点不挂 `sk_`，每点最多 1 个直接 `sk_`），以及现有的候选外编号丢弃逻辑。

**写入**：

- 每个写入点的最终关联，等于该点现有的有效关联（包括主题型）加上本次新增的关联。新增关联包括细项、小节和 `sk_`；该点已有相同编号和相同角色的关联时跳过。
- `link_job` 来源的行在同一点内优先显示（见 `load_point_links` 的说明）。`missing_knowledge` 分支（第 984–992 行）中，只借用来源类型的选法：`kind = LINK_JOB_KIND if any(link.source_kind == LINK_JOB_KIND for link in existing) else 'migrated_from_embedded'`，让新旧关联合并显示。该分支里“只留细项”和“已有直接细项就跳过”两条过滤不要照搬，否则 `sk_` 关联会被丢掉。
- 写入后用 `load_point_links` 读回，确认主题型和原有关联都还在。
- 写入前的三项核对与 `missing_skills` 相同：当前证据版本、活动标准、是否有教师关联。

**理由**：

- 给 `_record_link_no_match` 增加两个参数：`part`（`"skills"` 或 `"knowledge_points"`）和 `point_reasons: dict[str, str]`。
- 本模式下，对“没有写入任何 `sk_`、但理由非空”的技能缺口点，记录 `part="skills"`、`review_source="model_result"` 和 `point_reasons`。
- 同一证据版本、同一标准下已有的 `point_reasons` 要合并保留，不能被新记录覆盖掉。

**无候选**：

- 题目需要技能，但候选里没有任何 `sk_`：记 `part="skills"`、`review_source="no_candidates"`。
- 题目需要知识，但候选里没有任何第 3 级细项：记 `part="knowledge_points"`、`review_source="no_candidates"`。
- 缺候选的那一部分不发请求，沿用第 710–725 行的做法。另一部分如果有候选，这道题仍然发送，只发需要那一部分的点。两部分都没有候选时，整题不发。

**补发**：第一轮结束后，仍然满足下列任一条件的题，只把这些点再发一轮。每题最多补发 1 轮。

- 整题没有第 3 级细项；
- 有 `needs_skill` 的点既没有 `sk_`，也没有理由。

补发的请求中增加 `"round": 2`，并给每道题加上 `missing` 字段，说明还缺什么。这样模型能看到反馈，请求内容也与第一轮不同。链接网关的 `operation_id` 按提示词和格式计算哈希（约第 213–218 行），内容相同的请求会直接取回存档中的旧回复。

**请求上限**：

- 本模式的总请求数不超过 `2 × ceil(题数 / batch_size)`；`batch_size` 默认是 8。
- payload 带了 `authorization.request_limit` 时，达到上限就停止派发。未发送的题在 summary 中写为 `not_sent`。
- summary 增加 `repair_requests` 和 `skill_reason_points` 两项计数。

**测试**：在 `tests/test_api_question_bank_write_routes.py` 中已经调用 `run_knowledge_link_job` 的现有测试函数里（约第 548–700 行），增加一次 `missing_links` 运行。网关替身按下面 4 个场景返回，逐条断言：

1. 返回以前册技能，角色为 direct：保存为前置；
2. 某个点不给技能但给了理由：理由写入记录；
3. 某道题第一轮没有细项：只对这道题补发 1 轮；第二轮仍然没有时，不再发送；
4. 写入点的主题型和原有关联仍在。

同时断言网关的调用次数，以及每次请求中的题号。

**完成标准：** 上述断言全部通过；其他四种模式的现有断言不变；`--inventory` 仍为 22/114/114。

## 第 2 步：状态判定

位置：`backend/jobs/question_bank_repair.py` 的 `_compute_repair_preview`（约第 368–666 行），以及前端 `frontend/src/components/question-bank/repair-workflow.ts`。

**技能缺口**：

- 现有的 `skill_gaps` 已经排除了有前置技能的点。在此基础上，再排除有有效逐点理由的点：记录满足 `part="skills"`、`review_source="model_result"`，且证据版本和标准都与当前一致。
- 排除后仍有缺口点：`skills` 仍在 `missing` 中，没有结论。
- 缺口点都有理由：`skills` 留在 `missing` 中，同时写 `no_match["skills"] = "<n> 个步骤本小节无合适技能"`，按现有逻辑会判为 `awaiting_classification`。
- `part="skills"`、`review_source="no_candidates"` 的记录，对该题全部缺口点都算结论。
- 旧版只有题级标记、没有 `point_reasons` 的 `model_result` 记录，不算结论。

**知识缺口**：`_link_no_match_text` 中，只有 `no_candidates` 算结论；`model_result` 不再算（[R4](rules.md#r4-细项知识点)）。这些题会重新成为 B 步的候选。

**题型**：保持现有逻辑。有效的 `type_review` 和 `type_pending` 都算结论。

**需处理原因**：

- 在 `_compute_repair_preview` 中，为每个 `workflow == "needs_attention"` 的条目增加 `attention_reason`：一句中文，只说第一个原因，只用已保存的数据计算。
- 优先顺序：
  1. `blocked_reason`（素材、退回、标准等）；
  2. “基础分析未完成：缺<标签/解题证据/判定点/参考答案>”；
  3. “缺细项知识点：AI 未给出”；
  4. “第 x、y 步没有关联技能，也没有说明”；
  5. “缺主题型，也没有说明”。
- 补齐任务结束时，`remaining[].reason` 仍按现有写法，把本轮的分析失败原因放在最前（第 799–805 行），不受上面顺序影响。

**分类储备**：`question_bank/services/classification_reserve.py` 的 `reserve_items` 生成技能条目时：

- `point_ids` 改用带理由的点；
- `reason` 用这些理由拼接，超过 200 字截断。

**测试**：在同一测试文件中，找到已经断言三个状态计数的现有用例（第 123 行起的函数中有 `repair_preview` 和 `completion_summary` 的断言），补充下面 4 种输入：

- 旧的知识点 `model_result` 标记：仍判为需处理；
- 缺口点全部有理由：判为完成·待归类；
- 一个缺口点没有理由：判为需处理，`attention_reason` 中写出步骤号；
- 断言三个状态的题数相加等于题数。

**完成标准：** 上述断言通过；前端单元测试和类型检查通过；处理结果页的三个数字与 API 一致。

## 第 3 步：A 步瘦身，并自动接续 B 步

### 3a. A 步只带题型

位置：`question_bank/training_criteria/adapters.py`。

1. `OpenAICombinedAnalysisGateway.__init__` 增加关键字参数 `deferred_links: bool = False`。
   - 只有 `backend/jobs/tagging_sync.py`（约第 815 行）传 `True`。
   - `config_generation.py`（约第 822 行）和 `criterion_backfill.py`（约第 147 行）不改，按 [R9](rules.md#r9-适用范围) 保持整份分析。
2. `deferred_links=True` 时：
   - `_combined_prompt` 的候选合同改用 `_prompt_candidate_contract(..., include_knowledge=False)`。现有分支在这种情况下只保留题型候选。
   - 在 `evidence_instructions` 中，删去与关联知识有关的句子：开头“候选知识表是……新造近义知识词。”一句，以及从“每个 evidence point 的 fine_term_links 只能引用……”到“不要推断或返回核心图谱映射。”。
   - 在 `question_type_mode` 的附加说明中，删去“主题型作为整题任务，必须以 direct 挂到每个 evidence point……才不挂。”。
   - 加上这句：“每个 evidence point 的 fine_term_links 返回空数组 []；主题型由程序挂到判定点，细项知识点与技能由后续步骤关联。”
   - `combined_response_format` 的 `allowed_term_ids` 中，`knowledge` 设为空，题型枚举保留。这样 `fine_term_id` 会退回普通字符串（`_enum_string_schema` 遇到空列表时的现有行为），这是预期结果。
   - `include_knowledge=False` 也会去掉合同中的 `curriculum_volume` 小节（约第 1092 行），这也是预期结果。
   - 修复批次同样经过 `analyze()`，所以第 4 步的修复请求会自动采用这里的处理。
3. 接收逻辑不用改：`analysis.py` 的 `normalize_question_type_result`（约第 3537–3545 行）已经把主题型挂到每个判定点。模型如果仍返回了合法的非题型关联，照常保留。

**测试**：在已经构造 `OpenAICombinedAnalysisGateway` 的现有用例中（`tests/test_api_question_bank_write_routes.py` 约第 147–200 行），用同一批合成题分别构造 `deferred_links=True` 和 `False` 两个请求，然后断言：

- `True` 的请求中，所有知识候选都是题型键，提示词里没有“fine_term_links 只能引用”；
- `False` 的请求与现有预期一致；
- A 步保存后，该题的标签、解题证据、判定点三项都没有缺失（依靠现有的 `derived_pending` 归属标记）。

两种请求的字符数只记入报告，不写成断言。

在 `tests/test_session_question_bank_sync_job.py` 中，断言考试路径请求里的知识候选不变。

### 3b. A 步之后自动接续 B 步

- **预估**：`/api/question-bank/tagging-jobs/preview`（`backend/api/routers/question_bank.py`，约第 2038 行）在现有的章题型计划之外，增加返回 `link_plan = {"question_count": n, "request_limit": 2 * ceil(n / 8)}`。n 是本次提交的全部 `question_ids` 数量。
- **提交**：`/api/question-bank/tagging-jobs` 接收 `link_authorization = {**link_plan, "confirmed": true}`。需要在 `QuestionTaggingJobRequest`（`backend/api/schemas/question_bank.py`，约第 569 行）中增加这个可选字段。后端重新计算预估，与提交内容不一致时返回 409。校验方式与 `chapter_type_authorization`（约第 2085–2094 行）相同。
- **接续**：`backend/jobs/default_handlers.py` 中有 `tagging_with_type_completion` 和 `submit_chapter_types`。参照 `submit_chapter_types` 的写法：
  - 如果 tagging 结果里有成功的题，并且 payload 带有已确认的 `link_authorization`，就提交一个 `knowledge_link` 任务，payload 为 `{"question_ids": 成功题号, "mode": "missing_links", "source_job_id": 本任务号, "authorization": {...}}`；
  - 用 `find_latest_job_by_payload` 防止重复提交；
  - 结果中写入 `link_job_id` 和 `link_state`。
  - `question_bank_repair` 的子任务不带 `link_authorization`，不会触发接续。
- **前端**：`QuestionImportJobs.vue` 的 `startTagging`（约第 243 行）和 `PaperLibrary.vue`（约第 765 行）都会先预估再提交，两处都要带上 `link_authorization`。确认文案见第 8 步。
- **补齐任务**：`question_bank_repair.py` 第 772–796 行原来分两次调用（`missing_skills`、`missing_knowledge`），改为调用一次 `missing_links`。对象是 A 步之后基础项完整、仍缺知识或技能、并且没有被阻断的题。删掉“本轮已经分析过的题不补知识”这条排除。B 步的请求上限用同一公式计算，算进补齐预览的上限（第 8 步）。

**测试**：在已经调用 `run_question_bank_repair_job` 的现有用例中（约第 634 行），断言同一次补齐对同一道题依次执行 A 步和 `missing_links`，调用次数在上限以内。接口预估与提交的一致性检查，沿用现有的章题型授权测试方式，补充 `link_authorization` 的输入。

**完成标准：** 题库路径的 A 步请求中，没有非题型的知识候选；考试路径的断言不变；导入后会接续 B 步，且带有经过校验的上限；补齐任务对同一题依次执行 A、B 两步；`--inventory` 仍为 22/114/114。
