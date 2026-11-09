# 匿名教学案例的数据读取与核对方法

用途：记录历次考试匿名案例使用的源码口径。本稿的方法依据来自代码和项目文档；本轮实际盘点、案例结果及教师补充的实施方式见[实数单元匿名案例](teaching-achievement-cases-20261107.md)。

## 评分与目标

`session_details.result_id`连接`session_results.id`；一行是题或评分小问，题号为`Qn`或`Qn(Pm)`，单小问仍用`Qn`。最终分取教师锁优先。选择、填空记录作答结果；解答题逐点记录另存于`raw_json.detail_metadata[题号].step_assessments`，字段包括`step_id/part_id/achievement/score_awarded/student_evidence/missing_or_error/reason`。合并给分`combined_scores`只提供组总分。[读取口径：get_active_assessment_rows](../../backend/repositories/results.py#L625)。

教师逐点结果在`raw_json.teacher_reviews[题号].steps`，须匹配当前锁的修订、扫描批次和最终分；有最终分锁而缺少匹配的教师逐点结果时，不采用旧AI步骤贡献。带`carried_error_from`的连带失分不重复计为独立卡点。[判断：_teacher_step_records](../../integration/diagnosis_profile_service.py#L2177)。

题库库`grading_question_links`按`grading_session_id/source_question_id`连`bank_question_id`，仅取`confirmed`，小问查不到时回退父题。[关联函数](../../backend/students/exam_evidence.py#L11)。再按当场评分依据的`steps[].evidence_point_ids`连接冻结快照的判定点及已解析直接目标`stable_key`。跨考试比较同一目标，分别列题型、难度和结果粒度；缺快照的整题回退证据不细分为步骤错误。[project_session](../../integration/question_tag_projection_service.py#L86)。

## 报告与时序

正文位于`reports_dir/.personal_reports/session_{考试编号}/{学生编号}.json`，顶层有`narrative/generated_at/needs_update/source`。`narrative`内有逐题反馈`question_analyses`、带`question_ids`的问题`problems`、与问题同序的建议`suggestions`；建议包含`first_action/completion_check`。[字段契约](../../backend/reporting/analysis_report_prompts.py#L40)。当前正文缺失时，按[PersonalReportStore._legacy_entry](../../backend/report_results.py#L101)核对兼容索引及其引用正文。

主生成流程以输入采样时间写`generated_at`，不表示交付时间。[保存调用](../../backend/reporting/analysis_report_exporter.py#L3383)。无时区时间按本机北京时间解释。仅有后测日期时，报告日期早于后测日期才判为在先，同日待核实。扫描考试创建时间与评分时间不代替施测日；导入考试从`templates/session_{编号}/import_context.json`取`exam_date`，其创建时间中的08:00是排序约定。[日期读取](../../backend/score_import/context.py#L49)。

## 材料与使用

阅卷库`jobs`的`wrong_question_export/personalized_handout_export`任务保存`payload_json/result_json/status/created_at/started_at/finished_at`；成功只表示材料生成。[错题本生成](../../backend/jobs/wrong_question_export.py#L78)。题库库`personalized_recommendation_drafts`与`personalized_recommendation_revisions`按`draft_id/revision`连接，推荐正文为`draft_json`；`personalized_paper_instances`与`personalized_paper_items`保存冻结卷，冻结只证明可打印。回收查`training_submissions`；发布查`training_evidence_records.status=active`及对应`training_evidence_outbox.status=delivered`。完整反馈要求`training_feedback_snapshots.status=complete`且其`source_review_revision`等于当前`training_assessment_runs.review_revision`。材料生成、实际交付、学生作答分别列证据。[发布实现](../../backend/training_assessment/evidence.py#L168)。

## 只读解析

连接使用标准库`sqlite3`的`mode=ro`与`query_only`。可复用[load_stored_json](../../question_bank/stored_json.py#L35)解析TEXT或gzip BLOB；[question_id_coordinates/resolve_known_question_id](../../backend/question_id_contract.py#L73)解析题号，两模块无数据初始化或文件缓存写入。普通报告用`json.loads`。不实例化`JobStore`，其构造会初始化数据库。输出仅保留匿名代号、汇总及必要的判断摘要，不复制身份字段、原卷或原始报告。
