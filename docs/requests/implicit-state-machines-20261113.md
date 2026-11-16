---
template: doc
theme: paper
title: 项目隐式状态机清单
subtitle: 2026年11月13日初始静态调查，实施结果另见完成清单
file: implicit-state-machines-20261113
lang: zh
style: off
---

## A 结论和阅读方法

项目的状态机主要藏在数据库状态字段、文件回执、修订号、布尔标记和页面条件分支中。本次按业务归属整理了 **71 组有状态流程**。一个编号可以包含彼此协作的子状态机；同一种页面加载循环不按每个控件重复计数。

**跨记录关系较复杂的流程包括批改控制、配置发布、付费请求回执、训练证据发布和永久删除。** 这些流程分别涉及多个状态记录。只看一个 `status`，无法知道整项操作是否完成。各项实施和保留结果见[面向使用者的完整完成清单](state-machine-improvements-20261113.html)。

用途：保留实施前的状态、触发事件和转换条件调查。本文的源码位置、行号和状态关系对应下述初始基线。后续选定的 42 项已实施并验收，29 项保留；当前结果见[改进完成清单](state-machine-improvements-20261113.html)。

范围：检索了 `backend/`、`question_bank/`、`integration/`、`frontend/src/`、`components/`、`agent_bridge/`、`handout_tools/`、`tools/` 和 `update_tools/` 中的 895 个自有源码及工具文件；另核对两份当前数据库结构。基线为本地 `main` 的 `852913e88` 加当时未提交改动。未提交的考试配置界面改动也纳入了阅读。

依赖、运行时、构建产物、原型、设计稿和真实用户数据不在这份业务清单内。检索覆盖整个上述范围，逐项证据来自状态写入处及相关条件分支；未运行真实业务。下列箭头列主要转换，不是逐条枚举全部异常分支。

| 标记 | 含义 |
|---|---|
| 隐式 | 没有一个完整的状态字段；状态由文件、修订、多个标记或多个记录共同决定。 |
| 分散 | 已有状态名称，但转换条件分布在方法、SQL、任务处理器或页面中。 |
| 派生 | 从其他记录计算出的显示或可用状态；应与产生它的原始状态一起阅读。 |

`backend/status_contracts.py` 约束 4 个持久字段的合法取值。它没有定义各业务事件允许执行的全部状态转换。数据库 `CHECK` 和前端字符串联合类型也主要约束取值。

```flow LR
教师操作 -> 后台任务
后台任务 -> 批改运行
批改运行 -> 逐份批改项
逐份批改项 -> 答卷与成绩
答卷与成绩 -> 教师最终分锁
答卷与成绩 -> 考试汇总状态
```

这张图表示协作关系。例如，处理器正常结束可以让后台任务成为 `succeeded`，而批改运行仍是 `paused`；见 [任务结束处理](../../backend/jobs/manager.py) 第 578 行和 [批改任务](../../backend/jobs/grading_run.py) 第 24 行。

## B 考试配置和阅卷 16 组

| 编号与流程 | 状态和触发事件 | 约束与隐含状态 | 初始源码定位 |
|---|---|---|---|
| E01 考试运行 | `created → running → completed / failed`；清空批改成果可回到 `created`。 | 分散。考试状态与任务、运行、逐份结果分别保存。开始运行有占用判断。 | [sessions.py](../../backend/repositories/sessions.py) 第 1160 行；[grading_service.py](../../backend/scan_grading/grading_service.py) |
| E02 扫描上传批次 | 上传草稿 `draft → frozen`；追加文件保留冻结批次；整体替换建立下一批次。 | 隐式。清单、批次编号、转换回执及归档文件共同决定是否完成；中断后按回执恢复。 | [workspace.py](../../backend/scan_grading/workspace.py) 第 761、952、1095、1757 行 |
| E03 预检归属和缺考 | 自动识别后，教师选择 `match / invalid / pending`；保存后重算冲突、待处理和缺考。 | 隐式。识别快照、人工决定、决定修订、已批改归属共同决定能否开始。已批改资料限制重新匹配。 | [workspace.py](../../backend/scan_grading/workspace.py) 第 1330、1464 行；[grading_workflow.py](../../backend/grading_workflow.py) 第 350 行 |
| E04 已批卷解除和认领 | 已匹配成绩 → 备份并解除 → 待认领 → 认领到学生；删除学生还会产生 `student_deleted`。 | 隐式。答卷归属、成绩、教师分锁、缺考和备份文件一起变化；认领拒绝覆盖已有成绩。 | [paper_assignment.py](../../backend/scan_grading/paper_assignment.py)；[students.py](../../backend/repositories/students.py) 第 322 行 |
| E05 批改运行控制 | `running → pause_requested → paused → running`；正常结束为 `completed`；失败为 `failed`；完成或失败可显式补批。 | 分散。恢复要求同一最新运行、配置身份和批改模式。取消还依赖控制文件和任务状态。 | [grading_run_store.py](../../backend/scan_grading/grading_run_store.py) 第 102、117、165、180 行；[workspace.py](../../backend/scan_grading/workspace.py) 第 408、421 行 |
| E06 逐份批改和答卷处理 | 运行项：`pending → grading → graded / failed / conflict`，另有 `skipped_existing / skipped_duplicate`；答卷另存 `pending / grading / graded / failed / skipped`。 | 分散。两套记录不是同一字段；保存结果和状态更新还核对当前学生归属。 | [grading_run_store.py](../../backend/scan_grading/grading_run_store.py) 第 287、320、329 行；[papers.py](../../backend/repositories/papers.py) 第 64、83 行 |
| E07 题框草稿和确认 | 未绑定 `unbound` → 自动 `auto` 或人工 `manual`；编辑草稿 → 校验 → 确认；配置变化后重新确认。 | 隐式。`is_confirmed`、多题框确认、映射状态、草稿修订和模板快照是独立维度。草稿读取另有 missing/compatible/incompatible/corrupt。 | [answer_region_commit_service.py](../../backend/answer_regions/answer_region_commit_service.py)；[answer_region_draft_service.py](../../backend/answer_regions/answer_region_draft_service.py)；[template-regions.ts](../../frontend/src/stores/template-regions.ts) 第 22 行 |
| E08 配置工作区 | `draft → source → generation → editor`；保存 `idle → saving → success / conflict / failure / unknown`。 | 隐式。阶段由来源、任务和编辑器是否存在推导；`editorDirty` 与待核对请求令牌独立。结果未知时先核对，不能当作确定失败。 | [config-workspace.ts](../../frontend/src/stores/config-workspace.ts) 第 30、246、686、1068、1107 行；[useSessionSwitch.ts](../../frontend/src/composables/useSessionSwitch.ts) |
| E09 配置生成和恢复 | 逐题 `pending / running → passed / blocked / failed`；暂存分析 → 汇总 → 发布配置 → `config_mapping` → 任务结束。 | 隐式。检查点、原任务、分析资料和已绑定文件共同决定重试入口。重启时已绑定而停在映射阶段的任务有专门收尾。 | [config_generation.py](../../backend/jobs/config_generation.py) 第 254、374、421、3017 行；[status_projection.py](../../backend/config_generation/status_projection.py) 第 8 行；[store.py](../../backend/jobs/store.py) 第 1737 行 |
| E10 判定资料编辑跨库保存 | 准备回执 → 准备配置文件 → 保存题库版本 → 暂存冻结资料 → 绑定本场配置 → `completed=true`。 | 隐式。回执的 `publication`、`completed` 与当前绑定路径承担状态判断；只允许修改尚未批改题，重试复用操作编号。 | [evidence_save.py](../../backend/config_workspace/evidence_save.py) 第 122 行 |
| E11 考试同步题库 | `not_started → running → ready / partial / failed`；来源变化可回到 `not_started`；旧任务可能得到 `stale` 结果。 | 隐式。任务拥有者、来源身份、配置修订、题库关联和冻结资料跨库协作。只有仍拥有本次同步的任务才能推进场次状态。 | [question_bank_sync.py](../../backend/jobs/question_bank_sync.py) 第 96、1569 行；[store.py](../../backend/jobs/store.py) 第 894 行 |
| E12 评分复核和最终分锁 | 无结果/失败 → AI 可用或待复核 → 教师确认 `teacher_final`；再次人工编辑推进锁修订。 | 隐式。`ungraded / failed / ai_ready / ai_review / teacher_final` 是合并后的视图；分锁存在与否决定分数来源，AI 新结果不覆盖教师锁。 | [review/service.py](../../backend/review/service.py) 第 368、984 行；[repositories/review.py](../../backend/repositories/review.py) 第 370 行 |
| E13 已有成绩导入 | 上传 → 校正列和学生 → 预览 → 解除阻断 → 确认写入 → 保存回执。 | 隐式。预览版本、匹配结果、覆盖选项、写入标记共同决定入口；先准备答卷文件，再事务保存成绩、分锁、考勤和场次状态。 | [ImportScoresView.vue](../../frontend/src/views/ImportScoresView.vue) 第 213 行；[planning.py](../../backend/score_import/planning.py) 第 1300 行；[writer.py](../../backend/score_import/writer.py) 第 494 行 |
| E14 导入答卷诊断 | `pending → running → usable / review / unknown_result`；教师复核 → `confirmed`；来源变化 → `stale`。 | 分散。`usable` 标记与状态共同决定证据可用性；重启后未确定的已发送请求变为 `unknown_result`。 | [diagnosis_repository.py](../../backend/score_import/diagnosis_repository.py) 第 92、134、140、153 行；[store.py](../../backend/jobs/store.py) 第 1762 行 |
| E15 填空分数核对 | 诊断汇总后成为 `matched` 或 `review`；教师认可差异 → `acknowledged`；资料变化重新核对。 | 隐式。`revision` 与 `confirmed_revision` 决定认可是否仍适用；核对结果影响相关诊断是否可用。 | [diagnosis_repository.py](../../backend/score_import/diagnosis_repository.py) 第 182、210、236 行 |
| E16 本场配置文件发布 | 编辑草稿 → 校验修订 → 发布新文件 → 绑定路径 → 刷新题框映射；失败撤销新文件。 | 隐式。文件存在、场次绑定路径及配置修订承担提交状态；映射结果为 `not_present / refreshed / reconfirm_required`。 | [publish.py](../../backend/config_workspace/publish.py) 第 204、228、330、456 行 |

{table filter}

## C 题库和知识标准 17 组

| 编号与流程 | 状态和触发事件 | 约束与隐含状态 | 初始源码定位 |
|---|---|---|---|
| Q01 文档提取和人工复核 | 文档准备后为 `review_required / ready`；题目、答案有 `candidate / teacher_verified / rejected / missing`。 | 分散。文档是否就绪依赖题目复核、答案关联和文字层；重排或修改后重新判断。这里已有枚举，转换在流水线方法中。 | [contracts.py](../../question_bank/document_pipeline/contracts.py) 第 22 行；[pipeline.py](../../question_bank/document_pipeline/pipeline.py) 第 117、223、245 行 |
| Q02 文档发布和文件恢复 | 文件清单 `staging → publishing → published`；失败可回滚或成为 `recovery_required`；修复后重新发布。 | 隐式。数据库 publication/item、暂存文件和发布回执一起决定完成度；本发布路径的 outbox 直接记录 delivered，不额外假设它经过 pending。 | [publication.py](../../question_bank/document_pipeline/publication.py) 第 29、118、278、325、364 行 |
| Q03 批量题库导入 | 逐文件解析 → 去重 → 保存题和素材 → 汇总；分支包括 `duplicate / failed / needs_ocr`。 | 隐式。任务完成、单文件导入成功和题目分析完成分开记录；已有来源和导入文件身份决定跳过或继续。 | [batch_importer.py](../../question_bank/importers/batch_importer.py) 第 890 行；[question_import.py](../../backend/jobs/question_import.py) |
| Q04 综合分析操作和投影 | 操作 `running → succeeded / partial / failed / cancelled`；每题 `tag_status`、`criteria_status` 各自 `pending → succeeded / failed / cancelled`，或 `not_requested`。 | 隐式。操作、物理请求和两种投影是三层状态；部分成功可保留，恢复只接收可核实的既有结果。 | [repository.py](../../question_bank/training_criteria/repository.py) 第 160、285、325、425、547 行；[analysis.py](../../question_bank/training_criteria/analysis.py) |
| Q05 分析补齐调度 | A 题目分析 → B 补关联 → 已授权缺项补打 → 可选章节整理；渠道异常或取消后停止派发，已发请求继续收尾。 | 隐式。`stop_scheduling`、未来请求队列、费用授权、逐字段缺口和回执共同决定下一步；本地恢复走单独路径。 | [combined_analysis.py](../../question_bank/training_criteria/combined_analysis.py) 第 1777、2055 行；[question_bank_repair.py](../../backend/jobs/question_bank_repair.py)；[knowledge_link_job.py](../../backend/jobs/knowledge_link_job.py) |
| Q06 判定资料和解题证据版本 | `proposed → approved / rejected`；新版本替代旧版本 → `superseded`；题目内容改变 → `stale`。 | 分散。判定版本、证据版本、质量状态及内容身份共同决定当前可用资料。教师批准与模型候选有不同覆盖规则。 | [versioning.py](../../question_bank/training_criteria/versioning.py) 第 650、850、1340 行；[solution_evidence/repository.py](../../question_bank/solution_evidence/repository.py) 第 396、526 行 |
| Q07 判定资料补齐批次 | 批次 `pending → running → succeeded / partial / failed / cancelled`；条目另有 `skipped`。 | 分散。开始条目、结束条目、聚合批次、取消和重启恢复分别修改记录。 | [versioning.py](../../question_bank/training_criteria/versioning.py) 第 1041、1157、1183、1229、1248、1274 行；[criterion_backfill.py](../../backend/jobs/criterion_backfill.py) |
| Q08 题目内容身份有效期 | 当前内容 → 内容修改 → 旧资料及索引失效 → 新资料可用；文档内容修订还存 `active / superseded`。 | 隐式。已保存的内容身份与判定版本相比较；标签变化和题面变化走不同失效路径。 | [question_identity.py](../../question_bank/services/question_identity.py)；[question_revision.py](../../question_bank/services/question_revision.py)；[publication.py](../../question_bank/document_pipeline/publication.py) 第 244 行 |
| Q09 考试题与规范题关联 | `suggested → confirmed / rejected`；同步失败可撤回该任务建立的自动关联。 | 分散。人工决定和自动关联有不同更新条件；自动同步不能直接覆盖已确认或已拒绝的决定。 | [source_question_link_service.py](../../question_bank/services/source_question_link_service.py) 第 30、55、78、143、395、459、525 行 |
| Q10 词表提案治理 | `pending → approved / merged / rejected`；词条可退役，审核同时可能建立或修改身份。 | 分散。提案状态、词表修订和词条活动状态分别保存；审核动作在治理服务中集中一部分，发布仍在其他模块。 | [governance.py](../../question_bank/taxonomy/governance.py) 第 3581、3827 行 |
| Q11 AI 词表建议批次 | `queued → running → completed / partial / failed`；取消经过 `cancelling`；来源变更 → `stale`；失败条目可显式重试回 `pending`。 | 分散。批次与条目两层状态，加取消标记和词表修订；重启恢复与人工重试是不同入口。 | [taxonomy_review_suggestions.py](../../question_bank/services/taxonomy_review_suggestions.py) 第 334、360、407、448、786、1051 行 |
| Q12 分类审核应用和撤销 | `prepared → applying → applied / partial`；撤销 `undoing → undone`。 | 隐式。审核回执、逐组写入状态、逐题修订和 `undo_status` 共同决定重试及撤销范围。 | [taxonomy_review_service.py](../../question_bank/services/taxonomy_review_service.py) 第 258、299、567、716 行 |
| Q13 关键步骤候选 | 生成批次 `queued → running → completed / partial / failed / cancelled / stale`；候选审核 `pending → accepted / rejected / dismissed`，支持 reopen。 | 隐式。接受新步骤后还存在 `approved_new` 待发布阶段；候选接受不立即成为活动标准，标准发布另有流程。 | [skill_candidates.py](../../question_bank/services/skill_candidates.py) 第 127、445、541、599、1098、1249、1570 行 |
| Q14 分类储备和题型整理发布 | 记录请求 → `running → received → ready_for_review` → `publishing → published`；可无建议结束、搁置或成为 `outcome_unknown`。 | 隐式。分类储备、章节题型、待归类题型有三份相近实现，各自保存回执；任务成功后还可能等待教师确认。 | [classifications.py](../../backend/jobs/classifications.py) 第 22 行；[chapter_types.py](../../backend/jobs/chapter_types.py) 第 25 行；[pool_types.py](../../backend/jobs/pool_types.py) 第 41 行；[store.py](../../backend/jobs/store.py) 第 1480 行 |
| Q15 知识发布及治理关系 | 发布 `candidate → active`，旧发布 → `retired`；回退再切换活动发布。节点身份 `active / retired`；关系与细项映射有 `suggested / confirmed / rejected / retired`。 | 分散。已有专用事务和 `_transition_relation` 帮手；活动发布、身份及关系快照仍是协作状态。不是完全没有治理接口。 | [knowledge_graph_release/repository.py](../../question_bank/knowledge_graph_release/repository.py) 第 454、836、1191 行；[solution_evidence/repository.py](../../question_bank/solution_evidence/repository.py) 第 188 行 |
| Q16 典型错法生命周期 | 模型候选 `candidate` → 有实际出现或教师确认的 `confirmed`；改名合并 → `merged`；还有 `rejected`。 | 分散。预测资料还要检查题目版本；合并链指向现行错法，自动记录不复活已拒绝或合并的旧行。 | [error_pattern_service.py](../../question_bank/services/error_pattern_service.py) 第 66、245、350 行；[predicted_error_patterns.py](../../question_bank/services/predicted_error_patterns.py) |
| Q17 题库展示投影发布 | 完整可读 → 来源写入使完成标记失效 → 批量维护 → 完整可读；中断保持不可用。 | 隐式。版本元数据、批次写连接和展示完成标记承担状态；普通读取查询已有投影，缺资料时报不可用。 | [question_projection.py](../../question_bank/services/question_projection.py) 第 1、878 行 |

{table filter}

## D 组卷和训练 11 组

| 编号与流程 | 状态和触发事件 | 约束与隐含状态 | 初始源码定位 |
|---|---|---|---|
| T01 共用试卷篮 | 空篮 → 加题/调整 → 保存；来源变化或修订冲突 → 保留当前篮并要求处理；规则合规后可导出或生成训练草稿。 | 隐式。题目列表、来源身份、修订和出卷规则共同决定可执行操作。前端另有 loading/saving/conflict。 | [assembly_basket_state.py](../../question_bank/services/assembly_basket_state.py)；[assembly_workspace_service.py](../../question_bank/services/assembly_workspace_service.py)；[assembly.ts](../../frontend/src/stores/assembly.ts) 第 87 行 |
| T02 推荐草稿与题目编辑 | 创建草稿 → 锁题/解锁/排除/换题 → 新修订；已锁题必须先解锁才能排除或替换。 | 隐式。数据库声明 `draft / reviewed`，主要编辑状态还在题目 `locked`、排除记录和草稿修订中；不能仅据枚举推断每个值都有当前写入入口。 | [personalized.py](../../question_bank/recommendation/personalized.py) 第 2207、4304 行 |
| T03 单份训练卷制作 | `creating → review_pending → frozen`；生成失败 → `failed`，已存快照可用于继续制作。 | 隐式。状态、文档是否生成、教师上传文件、页面身份及冻结资料一起决定进度；只有待审核版本能冻结。 | [personalized_papers/module.py](../../question_bank/personalized_papers/module.py) 第 204、324、1881、1999、2112 行 |
| T04 批量制作训练卷 | 批次 `creating → complete / partial / failed / cancelled`；条目 `pending → running → succeeded / failed`。 | 分散。批次结果由各学生条目聚合；取消和失败重试保留已完成实例。 | [personalized_papers/module.py](../../question_bank/personalized_papers/module.py) 第 620、836、861 行 |
| T05 收卷批次和学生答卷 | `manual_review ↔ ready`；取消 → `cancelled`。追加、匹配、替换或忽略页面后重算。 | 派生。每份答卷需页数完整且没有未解决问题；批次又依赖其答卷和未归属页面。 | [training_submissions/module.py](../../question_bank/training_submissions/module.py) 第 209、555、593、990 行 |
| T06 收卷页面归组 | 导入为 `unassigned / assigned / duplicate / conflict`；教师 match/replace/dismiss → `assigned / replaced / dismissed`。 | 分散。replace 会把旧页面改为 replaced，并把新页面设为 assigned；页码、实例、批次修订限制操作。 | [training_submissions/module.py](../../question_bank/training_submissions/module.py) 第 429、895 行 |
| T07 训练判定运行与发送次数 | 运行 `running → succeeded / manual_review / failed / cancelled`；控制轴 `active ↔ paused` 或 `cancelled`；尝试 `pending → running → 结束`。 | 隐式。一次尝试的 `request_count` 从 0 变 1 后才允许发送；暂停不撤销已发请求。恢复中断与重新付费重试分开，保留已有候选和教师锁。 | [training_assessment/module.py](../../backend/training_assessment/module.py) 第 893、989、1112、1461、1637 行 |
| T08 逐点判定与教师锁 | 模型候选 → 教师确认/修改 → 最终逐点结果；候选和最终结果都可为 `met / not_met / uncertain / unreadable`。 | 隐式。四态是判定结果；流程状态由候选是否存在、教师锁、复核修订和题目完整性决定。不能把四态本身当作先后四个阶段。 | [training_assessment/module.py](../../backend/training_assessment/module.py) 第 759、1685、2184 行 |
| T09 训练证据发布和撤回 | 生成 outbox `pending → delivering → delivered / failed`；重放未完成投递；证据记录 `active / withdrawn`。 | 隐式。来源事务和目标投递分开提交，以操作令牌、证据版本和回执对账。发布与撤回都通过 outbox。 | [evidence.py](../../backend/training_assessment/evidence.py) 第 51、168、301、552、624 行 |
| T10 发布反馈和回收页面阶段 | 反馈 `publication_pending → partial / complete`，撤回为 `withdrawn`；页面推导 `scan / judge / publish / done`。 | 派生。反馈同时读取投递、有效点和当前掌握度；页面按缺页、待复核、待发布决定阶段，未知状态单独保留。 | [evidence.py](../../backend/training_assessment/evidence.py) 第 690、824 行；[training-return.ts](../../frontend/src/features/training/training-return.ts) 第 100 行；[training_assessment/module.py](../../backend/training_assessment/module.py) 第 318、2537 行 |
| T11 学期掌握度后台发布 | 来源版本变化 → 待更新 → 合并短期变化 → 计算 → 发布；失败等待后再尝试；处理中又有变化则保留更新目标。 | 隐式。目标版本、已发布版本、`_job_id`、变更时间、重试时间和停止事件控制生命周期；没有单一状态枚举。 | [semester_mastery_updates.py](../../integration/semester_mastery_updates.py) 第 55、85、107 行；[semester_mastery_store.py](../../integration/semester_mastery_store.py) |

{table filter}

训练证据的主要关系如下。模型判定完成后，教师仍可复核。发布入口再决定哪些结果进入掌握度。

```flow LR
冻结训练卷 -> 收卷归组
收卷归组 -> 模型判定
模型判定 -> 教师复核
教师复核 -> 证据待投递
证据待投递 -> 证据已投递
证据已投递 -> 掌握度发布
证据已投递 -> 撤回证据
```

## E 错因 报告和讲评 4 组

| 编号与流程 | 状态和触发事件 | 约束与隐含状态 | 初始源码定位 |
|---|---|---|---|
| R01 错因整理与主题归类 | 未生成 → 逐题整理 → ready/partial/failed；缺模型配置为 not_configured；新错法产生待归主题，归类后可展示。 | 隐式。场次状态、逐题已保存结果、输入版本及主题关联共同决定待处理范围；已成功内容与上次尝试结果分开。 | [class_analysis.py](../../backend/class_analysis.py) 第 820、1482、2139 行；[cause_themes.py](../../backend/cause_themes.py) 第 211 行 |
| R02 报告生成和新旧状态 | 流水线依次整理错因、生成个人报告，结果 ready/partial；已存内容 `missing → current → stale → current`，个人报告另有 old_prompt/unavailable。 | 隐式。文件、生成时间、改分时间和更新标记决定新旧状态；后台任务成功、报告已保存、报告反映最新成绩是三个问题。教师报告复核说明另有保存确认记录。 | [report_pipeline.py](../../backend/report_pipeline.py) 第 45 行；[report_results.py](../../backend/report_results.py) 第 36 行；[personal_reports.py](../../backend/personal_reports.py)；[analysis_review_notes.py](../../backend/analysis_review_notes.py) |
| R03 讲评稿编辑和来源更新 | 无稿 → 起草 → 编辑保存；来源变化 → 更新预览 → 应用更新 → 可恢复更新前稿件；导出绑定指定修订。 | 隐式。`draft.json`、`refresh.json`、`before-refresh.json`、来源版本和修订是状态载体；前端 dirty/saving/savePromise/保存定时器控制自动保存。 | [review_lessons/store.py](../../backend/review_lessons/store.py) 第 98、127、138、161、174 行；[useReviewLesson.ts](../../frontend/src/components/results-center/useReviewLesson.ts) 第 21、71、238 行 |
| R04 课堂播放器 | 当前题屏与当前揭示步 → 下一步/上一步/换题/重置；编辑模式还可捕获文字改动。 | 隐式。`index`、`stages`、`idx` 和 editable 控制可见内容；next 与 nextScreen 是不同事件。 | [player.js](../../backend/review_lessons/assets/player.js) 第 63、327 行 |

{table filter}

## F 后台 模型和数据维护 13 组

| 编号与流程 | 状态和触发事件 | 约束与隐含状态 | 初始源码定位 |
|---|---|---|---|
| O01 通用后台任务 | `queued → running → succeeded / failed`；排队中取消直接 cancelled；运行中先设 cancel_requested，再确认 cancelled。 | 分散。终态通常不再覆盖；重启收尾、配置绑定收尾和分类本地恢复有专门路径。`paused` 在通用取值中声明，当前批改暂停主要由 E05 的运行记录表达。 | [store.py](../../backend/jobs/store.py) 第 17、1611、1649、1677、1706、1737 行；[manager.py](../../backend/jobs/manager.py) 第 578 行 |
| O02 付费请求回执 | 无回执 → `sending → received`；未确定结果 → `outcome_unknown`；已有完整返回可本地接收。 | 隐式。请求身份、输入版本、物理尝试次数及原始返回决定能否恢复。中考考情报告另有 prepared/sending/received/completed/invalid/outcome_unknown，同属一次发送与接收流程。 | [training_criteria/repository.py](../../question_bank/training_criteria/repository.py) 第 77、102、120 行；[entrance_trends.py](../../backend/jobs/entrance_trends.py) 第 17 行 |
| O03 模型请求重试和参数降级 | 等待发送 → 一次调用 → 成功；允许重试且错误可重试时，延迟后进入下次尝试；调用方允许参数降级时可切换备用参数；额度耗尽则结束。 | 隐式。retry_index、策略、错误类别和参数回退标记共同控制路径；外部助手通道将自动重试额度设为 0。 | [gateway.py](../../backend/llm/gateway.py) 第 197、224、247、305、364 行；[llm_client.py](../../backend/llm/llm_client.py) |
| O04 模型并发与节奏控制 | 等待许可 → 占用许可 → 归还；过载 → 降低并发/冷却 → 连续成功后恢复。请求开始时还预约下一时间槽。 | 隐式。active、queued、effective_max_in_flight、cooldown_until、successes_since_adjustment 和 `_next_slot` 是控制状态。配置变更会调整状态。 | [execution.py](../../backend/llm/execution.py) 第 155、198、256 行；[request_pacer.py](../../backend/llm/request_pacer.py) 第 10 行；[pacing.py](../../backend/llm/pacing.py) |
| O05 外部助手接单 | `pending → completed / expired`，也可被调用方 abandon；相同完整返回允许重复接收。 | 分散。deadline、请求身份和输入指纹限制接收；已结束任务拒绝不同或过期返回。这与历史 workspace_ai_tasks 表不是同一实现。 | [external_assistant.py](../../backend/llm/external_assistant.py) 第 48、94、107、114 行；[assistant_tasks.py](../../tools/assistant_tasks.py) |
| O06 备份 恢复与离线操作 | 预演计划 → 确认消费 → 准备待重启操作 `restart_required → applying → applied / rolled_back / failed`；执行前可 cancelled。 | 隐式。计划、待执行标记、操作日志、逐文件替换记录及安全备份一起承担状态；崩溃后根据日志继续或回退。 | [plan_store.py](../../backend/ops/plan_store.py)；[journal.py](../../backend/ops/journal.py) 第 63、104、124、154、230 行；[offline.py](../../backend/ops/offline.py) 第 99 行 |
| O07 考试删除和恢复 | 有效考试 ↔ 回收状态；永久删除：暂存文件 → 提交数据库删除 → 清理题库引用 → 清理暂存文件。 | 隐式。`is_deleted`、暂存清单和考试行是否仍存在决定恢复或继续删除；数据库已删而文件未清理有单独待处理状态。 | [sessions.py](../../backend/repositories/sessions.py)；[session_cleanup.py](../../backend/files/session_cleanup.py) 第 362、431、686、731 行；[useSessionDeletion.ts](../../frontend/src/composables/useSessionDeletion.ts) 第 14 行 |
| O08 题目和试卷删除恢复 | 题目 is_deleted 切换；整卷 import_status/deleted_at 保存回收状态；永久删除提交后可能仍有文件清理或派生更新待完成。 | 隐式。删除回执、旧状态、共享题引用、storage_cleanup_pending 和 post_delete_updates_pending 共同表达完成度。 | [question_write_service.py](../../question_bank/services/question_write_service.py) 第 996、1154、1222、1443 行 |
| O09 考试原件释放和清空 | `complete → scans_released`；清空 `clearing → cleared`；中断保留清理回执。 | 分散。数据库业务结果与原始文件保留状态分开；清理状态决定后续扫描和页面能力。 | [session_originals.py](../../backend/files/session_originals.py) 第 69、254、410 行 |
| O10 答卷页面压缩归档 | 当前版本 `prepared → applying → archived → restoring → restored`；prepared 可取消为 restored；旧版回执还用 archiving。 | 分散。逐页处理进度与回执一起支持继续；读取异常显示 unreadable，未开始显示 none。 | [page_archive.py](../../backend/files/page_archive.py) 第 198、617、689、756、841 行 |
| O11 数据库升级和代码更新 | 数据库核对 → 当前结构或待升级 → 备份升级 → applied/rolled_back/failed；代码更新另存备份和 migration_status，再决定能否回退代码。 | 隐式。结构签名、迁移记录、更新回执和备份是否存在决定路径；migration_status 未确定时不能按“未迁移”处理。 | [schema_migrations.py](../../backend/schema_migrations.py)；[migrate_db.py](../../update_tools/migrate_db.py) 第 677、708、789、807 行；[apply_update.py](../../update_tools/apply_update.py) 第 120、364、390 行 |
| O12 存储台账就绪状态 | 未初始化 → 完整；文件开始修改 → pending 登记 → 完成登记 → 完整；未收尾或登记失败 → 不可用。 | 隐式。台账存在、storage_pending 计数和 `.incomplete` 标记决定能否展示完整空间统计。 | [storage_ledger.py](../../backend/files/storage_ledger.py) 第 48、65、210、261、284 行 |
| O13 前端构建就绪状态 | 无成功记录/输入变化 → 构建 → 输入未再变化且产物齐全 → 保存成功记录；失败保留无有效记录状态。 | 隐式。`.startup-build.json`、源码时间信息、依赖与产物是否存在决定复用或拒绝启动。 | [ensure_frontend.py](../../tools/ensure_frontend.py) 第 15、57、77 行 |

{table filter}

## G 前端独立交互 8 组

下表只列尚未被前述业务流程完整表达的浏览器状态。E08、E13、T10 和 R03 已包含各自的页面流程。

| 编号与流程 | 状态和触发事件 | 约束与隐含状态 | 初始源码定位 |
|---|---|---|---|
| U01 异步资源加载 | `idle → loading → ready / empty / error`；保留旧数据的读取失败为 stale-error；切换范围后取消或忽略过时响应。 | 隐式。状态之外还有数据是否存在、AbortController、请求序号及范围身份。相同模式在多处独立实现，实例位置见下方索引。 | [workbench.ts](../../frontend/src/stores/workbench.ts) 第 13 行；[question-bank.ts](../../frontend/src/stores/question-bank.ts) 第 27 行；[mastery-overview.ts](../../frontend/src/stores/mastery-overview.ts) 第 10 行 |
| U02 保存和操作互斥 | `idle → saving → idle / saved / conflict / error`；模型设置另有 activating/deleting，题框另有 uploading/assignment。 | 分散。各 store 各自管理互斥、修订冲突和错误。保存成功后的刷新不是保存状态本身。 | [assembly.ts](../../frontend/src/stores/assembly.ts) 第 20 行；[taxonomy-review.ts](../../frontend/src/stores/taxonomy-review.ts) 第 26 行；[model-profiles.ts](../../frontend/src/stores/model-profiles.ts) 第 22 行；[template-regions.ts](../../frontend/src/stores/template-regions.ts) 第 23 行 |
| U03 后台任务跟踪和通知 | 未跟踪 → 跟踪/轮询 → 终态；网络错误 → 退避轮询；另有未读 → 已读 → 已隐藏。 | 隐式。references、timers、inFlight、generations、retryCounts、terminal、readAt、dismissedAt 组合表达；刷新重进重建跟踪。 | [jobs.ts](../../frontend/src/stores/jobs.ts) 第 13、139、206 行 |
| U04 复核编辑草稿 | 无草稿 → 与服务器一致 → dirty → 确认保存 → 清除/更新草稿；来源修订变化时保留并核对。 | 隐式。baseRevision、baseScoreText、baseStepsJson 与 dirty 控制差异；切题和晚到响应不能把另一题草稿当作当前编辑。 | [review-drafts.ts](../../frontend/src/stores/review-drafts.ts) 第 27、169、301 行；[review-queue.ts](../../frontend/src/stores/review-queue.ts)；[ReviewScoringInspector.vue](../../frontend/src/components/review/ReviewScoringInspector.vue) |
| U05 付费操作确认和结果核对 | 预览 → submitting → running；提交回应不明确 → ambiguous → 按原令牌查任务；整理完成 → review → publishing → done。 | 分散。补齐、候选生成和题型整理对话框各有实现。ambiguous 是待核对状态，不能直接触发第二次请求。 | [QuestionRepairDialog.vue](../../frontend/src/components/question-bank/QuestionRepairDialog.vue) 第 20 行；[SkillCandidateRunDialog.vue](../../frontend/src/components/question-bank/SkillCandidateRunDialog.vue) 第 23 行；[PoolTypeDialog.vue](../../frontend/src/components/question-bank/PoolTypeDialog.vue) 第 30 行 |
| U06 学生名单导入和删除核对 | 导入 `idle → previewing → previewed → committing → committed`，失败 conflict/error；删除 `loading → ready → deleting`。 | 分散。预览对象、列映射、名单修订与操作状态共同控制确认按钮；名单变动后需重新预览。 | [students.ts](../../frontend/src/stores/students.ts) 第 17、60、78 行；[students/service.py](../../backend/students/service.py) |
| U07 确认队列和受约束切换 | 对话框空闲 → 当前请求 → 结算 → 下一排队请求；考试切换 空闲 → 检查待核对请求/未保存修改 → 切换或返回。 | 隐式。confirmRequest、pendingQueue、switching 和配置草稿标记控制流程；重复切换受 switching 限制。 | [useConfirm.ts](../../frontend/src/composables/useConfirm.ts) 第 29 行；[useSessionSwitch.ts](../../frontend/src/composables/useSessionSwitch.ts) 第 10 行 |
| U08 题框指针交互和历史 | select/create 模式；pointerdown 进入平移/移动/缩放/绘制，pointerup 提交，pointercancel 取消；编辑推进 undo/redo 历史。 | 隐式。mode、interaction、draftRegion、spacePressed、selectedUuid、历史栈及 disposed 共同控制行为；不是一个布尔 drawing 就能表达。 | [editor.js](../../components/answer_region_editor/editor.js) 第 304、752、946、1026、1080、1091 行 |

{table filter}

U01/U02 的同形实现索引如下。这里按位置归组，避免把一个页面的主列表、详情、预览重复当作不同业务。

| 位置 | 具体实例 |
|---|---|
| `frontend/src/stores/` | analysis、assembly-assistant、assembly、config-workspace、curriculum-scope、file-center、mastery-overview、model-profiles、ops、question-bank、results-center、review-queue、scan-grading、session、students、taxonomy-review、template-regions、training、workbench。 |
| `frontend/src/composables/` | use-evidence-viewer；useSessionDeletion 的 loading/ready/working/unknown/done 已归入 O07。 |
| `frontend/src/views/` | ImportScoresView、ModelProfilesView、StudentEvidenceView、TrainingRecommendationsView、FileCenterView、ResultsCenterView、ScanGradingView 的加载与任务刷新。 |
| `frontend/src/components/config/` | DuplicateCompareDialog、ImportAnswerCards、ConfigSourceUpload、ConfigGenerationPanel 的读取、上传或生成等待；主工作区仍归 E08/E09。 |
| `frontend/src/components/question-bank/` | ChapterExamProfile、ChapterExamTypicalViewer、CriteriaReviewPanel、EntranceQuestionDetail、PaperLibrary、question-insights、QuestionSimilarSheet、SolutionEvidenceReview、TaxonomyCandidateReview、TrainingCriterionReview、ClassificationReserveDialog、useEntranceTrendReport。补齐阶段显示另在 repair-workflow。 |
| `frontend/src/components/results-center/` | ClassAnalysisPanel、StudentPaperPanel、PersonalReportReader、PersonalReportExportDialog、ReportPipelineButton、useReviewLesson；报告和讲评业务分别归 R02/R03。 |
| `frontend/src/components/review/` | ReviewAnswerPanel、ReviewBatchWorkspace、ReviewScoringInspector 的 rubric/preview 加载；ImportDiagnosisWorkspace 的选择、编辑和保存归 E14。 |
| 其他组件及功能 | settings/AiDiagnosticsPanel；students/BankQuestionSheet、StudentStuckChainDialog；training/QuestionPreviewDialog、PersonalizedRecommendationDraft；features/training/use-training-return、wrong-question-book-export 的操作中、批量停止和任务恢复标记。 |

## H 解析器 2 组 及未计入项

| 编号与流程 | 状态和触发事件 | 约束与隐含状态 | 初始源码定位 |
|---|---|---|---|
| P01 JSON 本地解析修复 | 字符串外 → 字符串内 → 转义后 → 字符串内/外；括号入栈出栈；按解析错误逐步修复，再尝试解码。 | 隐式。多个扫描函数重复维护 in_string、escaped、stack、previous。带有括号栈，更准确地说是带栈的状态解析器。 | [json_repair.py](../../backend/llm/json_repair.py) 第 47、105、193、218、266、301、420 行 |
| P02 题目 答案和页脚分段 | 题面段 → 答案段；解析中按标记切换“保留解答/跳过说明”；Word 导入在正文与出版页脚之间切换。 | 隐式。in_answer_section、in_inline_answer、in_solution、in_publisher_footer 与当前题块控制后续行的归属。 | [question_blocks.py](../../backend/document_parsing/question_blocks.py) 第 807、907 行；[batch_importer.py](../../question_bank/importers/batch_importer.py) 第 1817、2025 行；[docx_importer.py](../../question_bank/importers/docx_importer.py) 第 496 行 |

{table filter}

**结构中仍有声明、但本次没有找到当前业务写入入口的状态，没有计入 71 组。** 它们值得在以后清理历史结构时复核：

| 结构 | 本次定位结果 |
|---|---|
| workspace_ai_tasks / workspace_ai_handoffs | 有 prepared、send_attempt_reserved、result_unknown、adopted 等结构约束；当前本项目未找到对应业务执行器。O05 外部助手使用另一套文件回执。 |
| authoring_works / authoring_reviews | 有 running/succeeded/failed/unknown；未找到已接入的命题训练业务流程。 |
| knowledge_relation_suggestion_runs / items / requests | 留有建议批次状态结构；当前词表建议 Q11 使用自己的状态文件，不能据这些表推断关系建议入口仍在运行。 |
| training_tasks / variants / exports | 留有 draft/ready/exporting/completed 等结构，并有删除影响查询；当前个性化训练主路径见 T02–T10。 |
| mastery_v2_rollout_state 及评估表 | 留有发布控制结构与数据版本依赖；未找到当前业务中的 rollout 状态推进入口。 |

结构证据：[grading.json](../../backend/current_schema/grading.json)、[question_bank.json](../../backend/current_schema/question_bank.json)。这里只标记未找到当前写入入口，没有删除或迁移这些表。

以下值也没有单独计成状态机：难度和掌握档位、题型、错误类别、training_task_items.stage 的 direct/prerequisite/transfer、固定导航页签、HTTP 状态码、CSS transition。它们是分类或展示值。T08 特别区分了“判定结果四态”与“候选到教师最终判定的流程”。

实施结果见[完整完成清单](state-machine-improvements-20261113.md)。原选定的 42 项已按 13 批完成验收，29 项保留现有机制。本文保留初始盘点，不将初始源码行号当作改动后的定位。

初始调查验证：交叉核对状态定义、主要写入语句、转换条件、恢复入口和前端投影。初始调查阶段未执行真实模型、数据库写入或故障注入。

后续实施验证：相关业务、恢复、保存及桌面检查的范围见完成清单文末。真实模型和教师数据保持原样。
