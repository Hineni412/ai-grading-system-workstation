# 首页复核数量与报告状态读取方案

用途：供本轮性能任务决策。A 第 1 项的直接计数小改已按后续授权实现并通过隔离输入对比；实际提速尚未测量。其余内容均为尚未实现的建议，不授权改动真实数据。方案初稿仅依据源码与此前两次只读分段，后续只核对已批准的小改，没有追加真实数据读取、计时或服务操作。

## 建议与适用范围

建议分两部分实施。先把首页所需的小统计与完整页面资料分开，保留同一套判定规则。这部分不需要处理已有真实数据。若要让新进程首次打开首页也不再组织全场复核、打开每份报告正文，则需在原业务写入时保存统计，并对已有考试做一次明确授权的准备。只做读取精简，不能承诺达到任何未实测的速度。

范围仅为首页当前考试及最近考试卡片。复核页、成绩与排名、报告正文、训练证据、自动整理触发条件和模型费用规则均不改变。首页复核数量目前只统计 `score_status == 'ai_review'`：题数按不同题号计，条目数按复核条目计。它不包含未评分与处理失败。报告管线的 `teacher_pending` 另含未评分和失败，不能拿首页数量替代。

已取得的两次后台概况分段中，复核数量与个人报告状态是主要读取工作。进度读取各占概况约 2.4% 和 2.3%。报告正文均读取 88 次，但两次读取时间相差明显，不能把总耗时差值直接当作源码收益。这些数值只适用于该两次读取，不代表全库长期表现。

## 现有复用候选与不足

| 候选 | 可复用内容 | 不能直接满足首页的原因 |
|---|---|---|
| `ReviewApplicationService.list_questions/list_items` | 题号归一、同批次教师分优先、合并给分、冲突与失败规则 | 虽已 `include_evidence=False`，仍读取整场原始结果、构造与排序完整条目，再反复创建各题统计对象。统一分支还取全校学生、题框与预检展示信息。首页只需要两项数量。 |
| `PaperRepository.get_session_progress_source` | 答卷进度、缺考和扫描问题数量 | `needs_human_review` 数的是整份评分结果。它与按题和条目的当前复核状态不是同一统计单位，也不能覆盖教师分确认后的变化。 |
| `current_manual_context`、`ScanGradingWorkspace.get_preflight(read_only=True)` | 当前冻结扫描批次、预检修订与已匹配答卷范围 | 当前入口同时装配展示分组、问题、媒体与文件信息，并读取预检正文。保存统计时可复用同一范围判定；首页没有理由重组这些资料。 |
| `assemble_session_analysis(page_only=True)`、`get_session_report_snapshot` | 出勤、完整性、纯人工成绩合成、教师锁等既有报告规则 | 已避免作答正文与题库补齐，但仍组织题目记录、学生报告对象、排名和统计。报告状态只需要学生编号、跳过原因和成绩变动时间。 |
| `PersonalReportStore.load/list`、`resolve_result_state` | 新报告优先、旧格式兼容、损坏提示、生成时间与更新提醒 | `list` 会列目录并逐份 `load`，读取并解析报告正文。旧索引只有归属与部分字段，不能保证正文存在或可读。状态判断可以复用，当前存储入口不能直接提供完整的轻量状态目录。 |
| `_REVIEW_SUMMARIES`、`_status_inputs` 等已有内存结果 | 同进程内重复读取的既有行为 | 新进程没有这些结果；报告列表仍逐份读取正文。不新增同类缓存或预热。 |
| 空间台账 `storage_files/storage_sessions` | 文件字节数、归属与空间维护状态 | 没有报告是否可读、生成时间、更新标志或成绩完整性。不能把存在的文件数当作成功报告数，也不把报告业务判断塞入空间模块。 |
| 题库派生投影、学情发布表 | 题库或训练自身的小统计 | 数据归属、统计单位和教师分规则不同。本方案不向题库保存首页阅卷状态。 |

## A：不需初始化真实数据的精简

1. 已实现：`backend/review/service.py` 的 `ai_review_summary` 复用 `list_items(..., include_evidence=False)`，只累计 `ai_review` 条目与不同题号。`backend/workbench/service.py` 调用该入口，省去完整 `ReviewQuestion` 统计对象与按题排序。12 组隔离计数及其中 7 组完整首页结果前后一致，3 项既有复核检查通过。完整条目读取仍存在，实际提速与内存变化未测量，不能宣称主要工作已经消失。
2. 在 `backend/session_analysis.py` 把现有“学生纳入或跳过”的计算抽成共享计算。原完整分析和 `backend/personal_reports.py` 都调用这一个实现。首页只拿学生编号和跳过原因，保留原快照、出勤、完整性与纯人工成绩合成规则；省去记录、排名、题面和展示统计。`_student_change_times` 仍沿用当前按本场评分与教师确认时间取最大值的规则。
3. 如继续精简复核源，在 `backend/repositories/review.py` 为已有读取提供最小字段分支；只把判定所需的标志、题号、分数、置信度、错误类别与合并给分资料送到计算方。不能把“SQL 内仍解析原 JSON”表述为“读取不再解析正文”。要完全移除这项工作，仍需 B。

A 不新增表、不改已有文件、不调用模型，不需真实数据准备。首次进程仍会读取本场评分资料与报告正文。这里只改静态已确认的装配范围，效果须另行按同输入验证。

精确生产文件候选为：`backend/workbench/service.py`、`backend/review/service.py`、`backend/personal_reports.py`、`backend/session_analysis.py`；进一步缩小字段时增加 `backend/repositories/review.py` 与 `backend/repositories/reporting.py`。没有新页面、路由、通用策略层或注册表。

## B：原写入维护统计（需另行批准）

以下是确定保存统计后的一种具体实现，不是现有行为。复用阅卷库 `grading_system.db`，不另建统计数据库。首页只按考试编号查已经保存的行，不读取时补建，不轮询预热，不对整个库核验。

拟在同一份迁移内建立三张小表：

| 拟建表 | 主键与最小内容 | 用途 |
|---|---|---|
| `session_home_read_state` | 考试编号；复核与报告各自的就绪状态；当前批次/预检修订/配置修订；复核题数与条目数；报告当前、需更新、未生成等原有数量；本场修订 | 首页一次按当前考试和最近考试编号查表。两项就绪状态分开，不能因报告目录问题隐藏考试进度。 |
| `session_review_item_state` | 考试、来源模式、批次、原复核条目标识；学生、归一题号、原 `score_status` | 保存现有状态计算的最小结果，按受影响学生替换行，再更新本场计数。没有作答、图片、理由正文或分数副本。 |
| `session_report_read_state` | 考试与学生；纳入/跳过及原原因；当前成绩变动时间；是否有可读正文、生成时间、原更新标志、原读取错误及新旧来源 | 保留状态计算所需元数据。报告状态改变时更新对应学生及本场计数，不打开其他学生的正文。 |

三张表都归考试阅卷所有。派生行不推进全局 `results` 来源版本，避免更新统计反过来使自身失效。使用本场修订和原提交位置，不新增请求指纹、文件内容哈希或付费令牌。新增表的理由是现有表都没有这些业务状态，不能靠文件数量或整份评分标志还原。

复核状态的纯判断需从 `ReviewApplicationService` 分离并被原列表与写入维护共同使用。若保存在新文件，唯一候选为 `backend/review/status_rules.py`：现有 `service.py` 依赖仓储，仓储再导入它会形成循环；`rubric.py` 只负责评分依据读取，`manual_context.py` 负责扫描范围，都不适合承载这套纯判断。只有这一个真实实现，不再建接口层。报告状态继续复用 `resolve_result_state`，不能复制另一份“是否过期”的公式。

### 原写入由谁维护

以下接入位置是拟修改位置，不是已经存在的更新行为。优先在已持有的仓储事务中使用同一连接，不能由仓储另开连接去调用完整首页或报告分析。单个学生变化只重算该学生；批次、匹配或评分依据改变才重算该场。不得每保存一个学生都重扫所有考试或整场所有学生。

| 原写入 | 精确文件和入口 | 拟维护的内容 |
|---|---|---|
| 新评分、整份重批、单题重批与失败记录 | `backend/repositories/results.py`：`save_session_result`、`replace_result_details_atomic`、`record_result_retry_failure`；`publish_session_result_if_current_assignment` 的原事务 | 在教师分合并之后，更新该生复核条目、报告纳入条件与原成绩变动时间，再更新本场数量。真实结果保存失败时不发布新统计。 |
| 教师逐题/批量确认、人工改分、撤除锁 | `backend/repositories/review.py`：`confirm_teacher_score_lock/locks`、`apply_session_review_adjustments`、`update_session_detail_scores`、`update_result_detail/recalculate_result_score`、`delete_session_teacher_score_locks` | 统计同批次最终状态；同分确认仍按原锁的更新时间影响报告更新提醒。批量确认在原批量事务最后集中维护一次。 |
| 扫描预检结果正式采用 | `backend/jobs/scan_analysis.py`：`run_scan_analysis` 的正式文件替换位置 | 保存当前批次、范围与已有分析身份，不在首页重新读取或重新计算分析文件身份。只在正式采用之后更新本场统计。 |
| 冻结/替换批次、匹配决定与缺考决定 | `backend/scan_grading/workspace.py`：`freeze_uploads`、`save_decisions`、`commit_replacement_upload`、`start_new_upload_batch` | 维护当前范围与出勤对报告纳入的影响。文件改变前使相关统计暂不可用，正式采用后按新范围发布；候选失败不动当前正式范围。预检不可用时保留原来的兼容读取模式，不能擅自把旧成绩算进新批次。 |
| 评分依据保存与题框变更 | `backend/config_workspace/publish.py`：配置保存/发布后的正式绑定位置；`backend/jobs/store.py`：已有配置绑定写入；`backend/repositories/templates.py`：题框保存与替换的原事务 | 评分题号、满分、合并组变化时重算本场。仅媒体坐标变化且不改变状态判定时，不重算成绩或报告过期时间。配置提交失败仍保留原统计。 |
| 成绩导入、覆盖导入 | `backend/score_import/writer.py` 的现有整批事务 | 复用它已经调用的结果与教师锁写入；同一批最后发布一次统计，不在每条子写入重复刷新。仍遵守成绩导入考试不生成个人报告的原规则；首页已有返回字段继续与旧算法比较，不能因此把数量改为零。 |
| 个人报告成功保存 | `backend/report_results.py`：`PersonalReportStore.save`；唯一生成写回调用在 `backend/reporting/analysis_report_exporter.py` | 由已有调用方显式传入阅卷仓储。只登记采用成功的正文元数据，不把正文放进统计表，不增加模型请求。 |
| 报告/考试删除与学生历史删除 | `backend/report_results.py`：`delete_session`；`backend/repositories/sessions.py` 的批次清除/考试删除原事务；`backend/files/session_cleanup.py`；`backend/repositories/students.py`：`delete_student_history` | 随原授权生命周期维护派生行。删除学生不能级联抹掉仍保存的旧报告元数据；删除考试才随该考试一同删除。方案本身不执行这些删除。 |
| 备份恢复、数据覆盖导入 | `backend/ops/offline.py`：既有恢复/覆盖流程提交位置 | 源数据库或报告目录被替换时，把受影响状态标为待准备；恢复失败沿用原恢复结果。不能因打开首页而自动重新遍历报告或执行数据库迁移。 |

热点文件确实需要跨位置接入：首页模块看不到评分提交、正式批次文件替换、教师锁提交或报告原子替换，单改首页无法维护正确统计。影响仍限考试阅卷和既有本机恢复；不向题库、训练或班主任工作台写数据。不改通用 SQLite 连接层或全局缓存失效机制。

### 文件与数据库提交的衔接

数据库源写入与派生更新尽量在原事务完成。若统计计算出现可预期错误，保留原有效成绩写入并把该项统计标为不可用，不能把已收到的模型结果变成需要再次付费的失败。数据库自身提交失败则沿用原事务回退，旧数据保持原状。不能发布半份统计或把不可用当成零。

报告文件与统计表不能组成原子事务。复用 `PersonalReportStore.save` 的临时文件与 `os.replace`，顺序为：登记该生状态正在保存；替换正文；登记采用后的元数据并发布本场数量。使用考试/学生的稳定标识与本场修订处理本地重复保存，不新增付费请求令牌。替换前失败时保留原正文和原元数据；替换后登记失败时保留新正文并保持统计不可用，明确给出本地登记失败，不自动生成第二份报告。修复登记属于显式本地准备，不在读取中补做。

### 首页如何读取

先沿用现有考试筛选与最近列表，取得当前及最近考试编号。随后只查询 `session_home_read_state WHERE session_id IN (...)`；每场最多一行。当前考试与最近卡片复用同一行。不再进入 `list_items`、`get_preflight`、`assemble_session_analysis` 或报告目录。打开某份报告仍由原单份读取入口读取正文和图片。

未准备或发布失败时不回退为现场重建。复核项沿用现有概况加载失败/上次结果提示，不显示虚假的“0 项”；报告项沿用当前 `personal_reports=None` 的不可用表达，不隐藏考试进度。具体提示只接到已有错误位置，不加一排新按钮。`WorkbenchOverviewResponse`、自动整理与付费预估先保持原契约，不把新统计替换到付费目标筛选。

### 教师分、旧报告与错误的规则

- 有效同批次教师最终分优先；满分尺度变化、重复 AI 结果冲突、无评分、不完整、合并给分都保留现有状态。首页仍只数 `ai_review`，不能改数 `needs_review=True`，两者范围不同。兼容旧数据分支与有冻结批次分支分别比较，不擅自修改原分支规则。
- 报告纳入仍包含纯人工结果的既有合成，按原缺考/扫描异常及完整性规则给出原因。先有可读报告再看当前成绩：即使当前成绩不可用，已存正文仍可读。
- 新报告优先。新文件损坏但旧来源可读时保留旧正文与 `read_error`；旧索引有条目但正文缺失时仍保留错误，不按“未生成”自动派发模型。只有读取错误、没有正文的条目，仍不计入首页的未生成数量。
- `stale` 沿用原 `needs_update` 和本场该生评分/教师确认时间的比较；不因程序版本、提示词、题库标签或新显示样式变动而强制旧报告失效。当前解析不会生成 `old_prompt` 状态，该汇总字段保留为零，不凭字段名新增一种失效规则。
- 模型失败或取消发生在保存前时，上次成功报告和状态保持。不能用任务的 generated/failed 计数替代当前保存状态，也不能把生成时间直接当成成绩修订。
- 状态目录有一个需要确认的范围差异：它表示应用已登记的保存结果，不能在零正文读取时即时发现之后的外部手工删除或文件损坏。真正打开报告仍返回原错误与兼容回退。若完成标准要求首页每次立即发现这种变化，就不能同时要求首页完全不读正文；在标准明确前不把 B 宣称为全情形等价，也不偷偷增加逐份核验或读取时写回。

## 已有资料准备与授权

### 一次准备具体读什么

准备范围按将来实际批准的考试清单固定。既有测量有 4 场未删除考试，不能据此推断所有场次各有多少份报告。当前考试读到 88 次报告正文，其他场次的新旧报告数量本次没有核实。

- 按清单逐场查询阅卷库中的 `grading_sessions`、该场 `session_results/session_details`、`teacher_score_locks`、`session_attendance`、`exam_papers`，以及对应学生与题框。逐场处理，不把整库结果装进内存。
- 只读取这些考试绑定的评分依据与报告纳入判定所需配置。复用现有题号归一、完整性、纯人工结果合成与教师锁规则。
- 有扫描批次时，读取 `templates/session_<id>/scan_upload_batch.json`、`scan_analysis_latest.json`、`scan_decisions_state.json`，按现有只读预检规则取正式范围。没有可用正式预检时保留兼容模式，不新建或修复原文件。
- 对清单内考试读取 `reports/.personal_reports/session_<id>/` 的学生文件，并按现有加载顺序处理两种旧索引：`reports/.analysis_narrative_cache/personal_index/session_<id>.json` 和 `reports/.class_analysis/<id>.json`。
- 旧索引引用了合法 `cache_key` 时，才按原顺序读取 `.cache` 或 `.analysis_narrative_cache` 中的那份正文。不收录无索引归属的孤立文件，不扫描全部旧缓存正文来找归属。
- 每份报告只按原加载规则确认一次可读状态及元数据。新主文件优先、损坏时旧来源回退及读取错误一起保存到元数据；原报告不重写、不搬移、不删除。

不准备题库投影、掌握度、知识关系、错因模型输入、原卷图片或导出文件；不调用模型。不会为本方案复制真实资料到测试目录或普通文档。

### 新数据处理的精确目标

若选择 B，需批准两项具体操作：在 `user_data/databases/grading_system.db` 应用拟新增的 `018_home_read_summaries.sql` 迁移；随后仅为明确考试清单填充上面三张派生表。迁移编号以当前最大编号 017 为依据，实施前需协调是否已有其他任务占用，当前不创建或执行迁移。

备份沿用现有阅卷库迁移/备份入口，位于原 `user_data/backups/`；不另复制报告正文，因为本方案不改正文。授权前还需列出实际备份文件名、考试清单与预计派生行数，不能把此处的范围建议当作授权。新库的合成开发与源代码修改不等于获准迁移真实库。

准备时先写未就绪数据，逐场核对新旧完整业务结果，成功后发布该场就绪标记。中断或失败的场次保持不可用，原成绩、教师锁与报告正文不变；已发布场次的结果可保留。继续准备只能显式执行本地入口，不在首页自动发生。失败不触发任何模型重发。

最小回退为：保留识别新 schema 的代码，把首页两项统计读取切回原路径；新派生表暂不使用。不能直接退回不识别新迁移的旧程序，也不自动恢复旧数据库覆盖老师在此之后的新成绩。若确需覆盖数据库恢复，须另行列出目标与之后新增数据的影响，再取得授权。

### 准备入口的复用与新建理由

迁移执行复用 `backend/ops/offline.py`，不新建迁移机制。业务资料准备拟新增一个窄入口 `tools/prepare_workbench_summaries.py`，只负责指定考试的本地状态准备和匿名结果核对。`tools/maintain_question_bank.py` 属题库；`tools/storage_maintenance.py` 属空间统计；现有迁移执行器只执行 schema 迁移，不能解析报告兼容输入。这三者都不能直接承担此项阅卷业务准备，故不在其中增设含糊的通用分支。新入口不是页面或后台自动任务。

## 精确文件、工作量与验收目标

### 文件清单

- A 的核心 4 个文件及可选 2 个仓储文件已在前文列出。
- B 的纯规则和读取：拟新增 `backend/review/status_rules.py`，修改 `backend/review/service.py`、`backend/workbench/service.py`、`backend/personal_reports.py`、`backend/session_analysis.py`、`backend/report_results.py`、`backend/repositories/review.py`、`backend/repositories/reporting.py`。
- B 的原写入接入：`backend/repositories/results.py`、`backend/repositories/templates.py`、`backend/repositories/sessions.py`、`backend/repositories/students.py`、`backend/scan_grading/workspace.py`、`backend/jobs/scan_analysis.py`、`backend/jobs/store.py`、`backend/config_workspace/publish.py`、`backend/score_import/writer.py`、`backend/reporting/analysis_report_exporter.py`、`backend/files/session_cleanup.py`、`backend/ops/offline.py`。批量事务的统计发布要在原事务所有者收口，避免子写入重复维护。
- B 的 schema 与准备：拟新增 `migrations/grading/018_home_read_summaries.sql`、`tools/prepare_workbench_summaries.py`；由原生成器更新 `backend/current_schema/grading.json`。不新建数据库或连接层。
- B 后续验证复用 `tests/test_api_review_routes.py`、`tests/test_report_ai_teacher_comparison.py`、`tests/test_p3_11_schema_version_gate.py`，先扩展已有行为断言。若独立新增故障情形确需新增用例而超过数量上限，需先提出覆盖替换或数量授权，不能把独立故障塞进循环绕过检查。A 第 1 项只运行了既有检查与临时隔离对比，正式测试源码未改。
- 实现 B 时同步改 `ARCHITECTURE.md` 的阅卷统计归属、`docs/maintenance/storage-policy.md` 的保存/准备/恢复说明。若接受首页报告状态的时间范围差异，再在 `docs/product/GRADING.md` 写明。测试入口没有变化则不改测试入口文档。当前都不修改，避免把建议写成现状。

### 工作量估计

这些是单人实现与核对的粗略范围，不是交付日期，也不是性能承诺。

| 范围 | 估计工作量 | 限制 |
|---|---|---|
| A 的复核直接计数小改 | 2 个生产文件，约 1–3 小时 | 完整复核条目仍会读取；不能作为主要耗时已解决的依据。 |
| A 的报告输入精简及最小字段收敛 | 总计约 4–6 个生产文件，约 0.5–1.5 个工作日 | 仍读取已有报告正文；纳入规则要与纯人工及不完整情形完全一致。 |
| B 的报告元数据与原保存/删除/恢复维护 | 约 1.5–3 个工作日 | 依赖状态适用范围决定及真实 schema/初始化授权。 |
| B 的复核状态、原评分/批次/配置写入维护 | 约 2–4 个工作日 | 接入位置较多，不能漏掉导入和失败路径；与报告部分共享资料准备与验收。 |
| B 合并实施 | 约 3–6 个工作日 | 不简单相加；不含用户授权等待或未测的真实准备耗时。 |

### 可核验的完成条件

1. 在同一考试、册别、最近数量与相同来源版本下，首页全部业务字段与原实现一致；仅每次生成的响应时间单独处理。复核按题、条目、状态比较，报告按逐生状态、原因与首页数量比较，不能只比较总数。
2. 教师确认、同分确认、纯人工、AI 重批、缺失明细、重复结果、合并给分、出勤/匹配变化、配置尺度变化和保存失败，均使用原规则。自动整理和付费目标筛选不随本方案切换。
3. B 就绪后的新进程首页，这两项统计只按所需考试编号读摘要；报告正文打开次数为零，不装配全场复核列表、全场报告对象或预检展示资料。保留完整读取供真正的详情与导出使用，同时删除首页旧聚合与旧失效键路径，避免两套首页规则长期并存。
4. 写入只重算受影响学生；整场范围改变才重算该场。记录写入前后的同等输入耗时与内存，不能用首页提速掩盖保存明显变慢。派生计算失败不覆盖教师最终分、不丢已保存正文、不追加模型请求。
5. 初始化中断、文件替换后登记失败及恢复覆盖后的未就绪状态，都不会被读取为成功或零，也不会在读取中自动修复。已保存报告继续由单份原入口阅读。
6. 统一测量独立首次进程与真实桌面窗口，分别报告两项统计和整页结果、内存及代码净增减。没有实测前不给出低于某秒的承诺。全部证据只保留匿名汇总。
