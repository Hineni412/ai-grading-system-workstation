# 已批准修复的现有写入主路径

用途：为本轮 154 点补关联、363 题修订提供已核实的调用顺序。本文只读源码及匿名汇总，不执行真实写入或模型请求。以下代码片段是现有函数的调用形状，不是已经运行的安装脚本。

## 范围必须按清单限定

以 [remaining-point-remediation.jsonl](remaining-point-remediation.jsonl) 为批准范围入口：`restore_existing_single`、`link_new_operation` 合计 154 个唯一 `(question_id,part_id,point_id)`，涉及 137 题；`split_required`、`repair_criterion` 合计 668 个原点，按题去重为 363 题。两组有 81 题重叠。363 是题数，1672 是拆分操作草案数，不能把草案数当成应保存的新点数。

本次只读核查时，363 题的当前 canonical 解题证据均为 `proposed`，其中 0 题存在 `approved` canonical 版本，0 题有 training approved head。该时点结果不是执行时的写入前提替代品；最终写入处仍须核对源版本。

- 154 点：使用清单中已核明的唯一技能，保留判定正文、点身份、直接知识点及全部前置关系。不自动应用旧的 3946 点差异文件。
- 363 题：只修本轮列明义务及实现这些义务所必需的上下文。同题其余正确小问与点保持原数学含义。整题保存的新版本须包含全部小问，避免把只含变更点的片段当完整题覆盖。
- 两组重叠题：原版本上的 154 项补关联与新版本的合法继承分别记录。新点不能按数组位置或相同短 ID 自动继承旧点结论；只有数学义务未变的点才可复用原关联。
- 143 个 `keep_result` 不补造过程。替代路线择一完整取证，不能把所有可用路线合成必达点数。旧整点失败不复制成新子点失败。

## 标准发布：继承完整活动包，再补 331 条候选

已有入口是 [release repository](../../../question_bank/knowledge_graph_release/repository.py#L104)。本次检索的 API 路由没有完整标准上传、启用接口；`/api/graph/query`、`/api/graph/evidence` 是查询。维护工具也直接调用下列同一应用仓库函数，不需要新增功能。

```python
base = load_active_release(db_path)
payload = base.to_dict()
# 保留完整 sources/core_nodes/dispositions/mappings/relations/replacements。
# 在批准位置增补和澄清；设置新 release_id 与 predecessor_release_id。
payload.pop('content_hash', None)
candidate = KnowledgeGraphRelease.from_mapping(payload)
preview_install(db_path, candidate, taxonomy_catalog=catalog)
stage_release(db_path, candidate, actor_ref=actor,
    source_reference=reference, reason=reason,
    taxonomy_catalog=catalog, external_connection=conn)
activate_release(db_path, candidate.release_id,
    expected_active_release_id=base.release_id,
    actor_ref=actor, reason=reason, external_connection=conn)
```

`KnowledgeGraphRelease.from_mapping` 深复制并重算内容哈希。若仍携带旧 `content_hash`，内容变化会被拒绝。[contracts.py:87](../../../question_bank/knowledge_graph_release/contracts.py#L87)

`stage_release`、`activate_release` 都支持 `external_connection`，可在同一个题库 `BEGIN IMMEDIATE` 中暂存、继承关联、启用并更新派生。外借连接由调用者提交或回滚；不传外借连接时函数各有自己的事务。[schema.py:17](../../../question_bank/database/schema.py#L17)、[repository.py:169](../../../question_bank/knowledge_graph_release/repository.py#L169)

331 是本轮词表记录，包含保留的检索身份，不能把全部记录强制用作直接诊断。新包还须保留其余活动节点、映射和关系。启用时，未列入新包的非教师 confirmed 映射、关系会被退役；未列入的教师确认关系产生阻断，不能依赖“系统自动继承缺失项”。[repository.py:558](../../../question_bank/knowledge_graph_release/repository.py#L558)、[909](../../../question_bank/knowledge_graph_release/repository.py#L909)、[1042](../../../question_bank/knowledge_graph_release/repository.py#L1042)

旧 `stable_key` 的身份名称不能直接采用候选短名覆盖。`_ensure_identities` 要求它与身份表已有 `display_name` 完全相同。定义、范围、观察证据写入新 release profile；同义词与新旧身份处置按已审定映射、replacement 处理。[repository.py:703](../../../question_bank/knowledge_graph_release/repository.py#L703)

新增技能节点须有完整 definition/include/exclude/observable/rationale、教材锚点和来源；其 parent 关系使用真实小节稳定 ID。关系端点必须存在，parent 强度为 required，parent 和 prerequisite 不得成环；不能只写显示锚点代替关系。[validation.py:152](../../../question_bank/knowledge_graph_release/validation.py#L152)、[373](../../../question_bank/knowledge_graph_release/validation.py#L373)

新增技能还须加入配套 catalog 的 approved term、direct_core disposition、同名 primary self mapping。否则仅添加 core node 不会使 `FineTermCoreMappingRepository.resolve` 自动得到 resolved。新 taxonomy_revision 必须与持久化在 `payload['taxonomy_catalog']` 的配套 catalog revision 相同；只给 `stage_release(taxonomy_catalog=...)` 是传校验输入，不能代替包内保存。[既有构建器:340](../../../tools/build_key_step_release.py#L340)、[465](../../../tools/build_key_step_release.py#L465)、[loader.py:124](../../../question_bank/knowledge_graph_release/loader.py#L124)

## 关联保存：权威表与完整有效组

```python
load_point_links(db_path, evidence_version_ids, graph_release_id,
                 connection=conn)
inherit_release_links(conn, db_path=db_path, question_id=qid,
    evidence_version_id=vid, graph_release_id=new_release,
    effective_only=False, source_release_id=old_release)
replace_point_links(conn, evidence_version_id=vid, question_id=qid,
    graph_release_id=new_release, points=merged_points,
    source_kind='link_job', source_reference=reference,
    replace=False, refresh_projections=True, data_root=data_root)
```

`load_point_links` 返回 `{storage_version_id:{point_id:links}}`。它按请求发布选组，缺组时回退既有组；同点 `link_job` 优先。有效关联不能从旧 criterion JSON 内嵌列表代替读取。[knowledge_links.py:50](../../../question_bank/solution_evidence/knowledge_links.py#L50)

`inherit_release_links(...effective_only=False)` 把新发布绑定到原物理组，保留原来源与全部关系。写入时 `materialize_release_links` 执行按组复制；它先物化依赖该组的其他发布，避免修改源组连带改掉已有发布。[1044](../../../question_bank/solution_evidence/knowledge_links.py#L1044)、[1017](../../../question_bank/solution_evidence/knowledge_links.py#L1017)

`points` 每项格式为 `{part_id,evidence_point_id,links:[{term_id,stable_key,role,weight}]}`。154 点的 `merged_points` 必须来自完整有效组：只替换该点的直接 `sk_`，保留直接知识点与 `supporting_prerequisite`。若当前发布已有该目标点的旧 `link_job`，应在同一写事务内只清理这个 `(version,release,part,point,source_kind)` 的受控旧组，然后保存完整合并组；没有旧组则不需要清理。不要以全题 `replace=True` 提交这 154 点的子集，它会删除该版本、发布、来源的整组行。[930](../../../question_bank/solution_evidence/knowledge_links.py#L930)

**现有 `link_points_to_skill` 不能原样用于本轮保留知识点的要求。** 它保留非 direct 关系，却跳过全部既有 direct 行，因而也会移除或遮盖直接知识点；不是只替换 direct skill。该函数不能替代上述完整有效组合并。[1185](../../../question_bank/solution_evidence/knowledge_links.py#L1185)、[1226](../../../question_bank/solution_evidence/knowledge_links.py#L1226)

`replace_point_links` 默认刷新 `question_scope_summary` 与派生归属标签；关闭 `refresh_projections` 后由调用者在同一事务内刷新。它不负责验证目标节点活动状态、点确属该版本或“最多一项直接技能”，调用方须在写入处以批准清单和新标准核实。[930](../../../question_bank/solution_evidence/knowledge_links.py#L930)

## 判定资料：完整 canonical 与训练投影是两个保存动作

完整解题证据现有入口如下；`from_model_dict` 是契约解析器名称，本地调用它不等于调用模型。

```python
QuestionAnalysisInputLoader(db_path=db_path, data_root=data_root,
    external_connection=readonly_connection).load(question_ids)
QuestionSolutionEvidence.from_model_dict(payload, question_id=qid,
    source_content_hash=solution_evidence_source_content_hash(question),
    resolver=FineTermCoreMappingRepository(db_path))
SolutionEvidenceRepository(db_path, data_root=data_root).save(evidence,
    source_kind='teacher_manual', source_reference=unique_reference,
    created_by=actor, graph_release_id=active_release,
    connection=conn)
training_criteria_from_solution_evidence(evidence, question=question)
```

最后一个投影函数返回 `TrainingCriteriaDraft`，包含判定点及 embedded solution_evidence。[adapters.py:541](../../../question_bank/training_criteria/adapters.py#L541)、[contracts.py:423](../../../question_bank/solution_evidence/contracts.py#L423)、[analysis.py:2528](../../../question_bank/training_criteria/analysis.py#L2528)

canonical v2 输入必须保留完整 parts、response_mode、canonical_answer、evidence_points 及关联。每个 part 内 `step_index` 连续，depends_on 只能指向同小问更早的点；契约拒绝分数字段。直接答案小问按实际题目要求保留结果模式，不能统一标成 process_required。[contracts.py:271](../../../question_bank/solution_evidence/contracts.py#L271)、[633](../../../question_bank/solution_evidence/contracts.py#L633)

`SolutionEvidenceRepository.save` 返回**存储版本 ID**。传入 graph_release_id 时，它由 semantic evidence ID 与 graph release ID 合成，通常不等于 `evidence.version_id`。后续权威关联必须用返回值，不把 embedded semantic ID 当存储主键。[repository.py:392](../../../question_bank/solution_evidence/repository.py#L392)

该保存函数在 `teacher_manual` 来源下新增记录，不删除旧模型或人工版本；同一 source_reference 若内容变化则拒绝复用。它自动投影 embedded 关联，exact_objective 小问不投影直接技能，其余点的直接技能只取第一项。因而应先保证每点最多一个直接技能，再以权威表读取结果核实。[repository.py:392](../../../question_bank/solution_evidence/repository.py#L392)、[knowledge_links.py:834](../../../question_bank/solution_evidence/knowledge_links.py#L834)

`save` 不会把另存权威表的最新关联自动装回 payload。新版本必须先把仍适用的当前知识、前置关系及新点关联组装到新 payload；不能简单复制旧 embedded links。已变化点须人工判定关联，新拆子点不按序号继承。

### 训练版本的准确签名与“全新版本”条件

```python
TrainingCriterionModule.propose(self, *, question, draft, source_kind,
    source_reference, actor_ref, reason, expected_revision=None,
    parent_version_id=None)
TrainingCriterionModule.edit(self, *, question, criteria,
    expected_revision, parent_version_id, request_token, actor_ref, reason)
TrainingCriterionModule.review(self, command: CriterionReviewCommand,
    *, question)
CriterionReviewCommand(question_id, version_id, expected_revision,
    action, actor_ref, reason)  # action: approve / reject
```

`edit` 只是包装 `propose`，使用 `teacher_manual` 和 `manual:{request_token}`。`propose` 在同一题当前版为未决策 proposed/stale、未批准、无历史引用时，会更新该草稿原 ID，并增加 revision；因此调用 edit 本身不保证“另存全新 ID”。已批准、已决策或被历史引用的旧版不走该原位更新分支。[versioning.py:521](../../../question_bank/training_criteria/versioning.py#L521)、[639](../../../question_bank/training_criteria/versioning.py#L639)、[806](../../../question_bank/training_criteria/versioning.py#L806)

对本轮已确认须由新版本替代的、未批准的旧 proposed 草稿，可以复用已有 review 的 reject 动作保留旧正文及决定记录，再用该旧 ID 为 parent 调 edit；其 rejected 状态不符合原位更新条件。不要为了占位先批准已知有问题的旧资料。若已有教师决定、教师最终采用或历史引用，应保持其保护含义，不能套用无条件批量拒绝。[review:829](../../../question_bank/training_criteria/versioning.py#L829)

可执行的分题顺序：

1. 取得当前输入、canonical 存储版本、training workspace revision、关联组及批准清单中的源身份；确认该题确属 363。
2. 在内存构建完整新 canonical，解析契约、核对活动映射和质量；保存前不把题干、参考答案或真实载荷写进 docs、普通日志。
3. 如果旧 training 草稿仍符合原位更新条件，经本轮替代决定先调用 review reject。旧版若只有动态投影而没有持久 head，review 会先持久化该投影；此动作应在新 canonical 保存前完成，否则旧派生 ID 可能已不是当前版而被拒绝。
4. 用 `teacher_manual` 保存 canonical 及其完整关联，记录返回 storage ID。随后以旧 review 返回 revision、旧 parent ID 和每题稳定 request_token 调 edit，criteria 使用 `training_criteria_from_solution_evidence(...).to_dict()`。
5. 复读新 draft、对应 canonical 与权威关系；质量通过后，再用最新 revision 调 review approve 新 training 版。
6. 记录每题完成阶段、旧新版本 ID、点数与关联数。已经提交的阶段失败后不假称全批回滚；停止后续写入并按稳定引用识别已完成阶段。

canonical save 支持外借连接；training edit/propose/review **没有**外借连接参数，各自开启事务。不能在一个保持写锁的外层连接中调用 module.edit 并声称三步同事务，也不能据此声称 363 题全批原子提交。[repository.py:392](../../../question_bank/solution_evidence/repository.py#L392)、[versioning.py:556](../../../question_bank/training_criteria/versioning.py#L556)

teacher_manual 的 propose 即使携带 embedded evidence，也不自动另存 canonical；自动保存 embedded evidence 分支只适用于 combined_model/backfill。必须先按上面的 canonical 保存动作完成，不得为触发分支把人工修订伪标成模型。[versioning.py:542](../../../question_bank/training_criteria/versioning.py#L542)

`load_profiles` 优先选择 approved canonical，其次是最新 proposed，并以 rowid 处理同秒新旧顺序。training review approve 只修改 training 表及 head，不批准 canonical；这两种批准不能混同。本轮核查的 363 题没有 canonical approved 阻挡，但执行时若状态变化应停该题重新核对。[part_assessments.py:125](../../../question_bank/solution_evidence/part_assessments.py#L125)、[versioning.py:829](../../../question_bank/training_criteria/versioning.py#L829)

历史保护不仅看旧版状态，还检查训练题实例、逐点结果、证据记录、outbox、子版本、外键及已保存考试引用。canonical 的 teacher_manual 保存不清除这些旧记录。新版投入未来判定，不重写旧冻结步数、分值、教师最终分或学生逐点结果。[versioning.py:212](../../../question_bank/training_criteria/versioning.py#L212)、[repository.py:342](../../../question_bank/solution_evidence/repository.py#L342)

## 现有 HTTP 接口的实际边界

| 方法与路径 | 请求与用途 |
| --- | --- |
| GET `/api/question-bank/criteria/questions/{qid}` | training workspace、revision、当前及历史版本 |
| GET `/api/question-bank/criteria/versions/{vid}` | 指定 training 版 |
| POST `/api/question-bank/criteria/questions/{qid}/drafts` | expected_revision、parent_version_id、reason、points、auxiliary_rules、rationale、confidence |
| POST `/api/question-bank/criteria/questions/{qid}/review` | version_id、expected_revision、action、reason |
| GET `/api/question-bank/questions/{qid}/solution-evidence` | canonical 存储版本、完整 evidence 及 part assessments |

draft API 的 points 只含 answer_kind、point_id、target、observable_evidence、equivalent_rules、counterexamples、depends_on；它没有 part、response_mode、fine_term_links 输入，且服务器自己生成 request_token。因此它适合简化点文案编辑，不能原样完成本轮完整 363 题修复。完整本地维护须组合前述现有仓库与版本函数；本次源码检索未发现完整人工 canonical 或逐点关联的现成 POST API。[router:2038](../../../backend/api/routers/question_bank.py#L2038)、[schema:594](../../../backend/api/schemas/question_bank.py#L594)、[680](../../../backend/api/schemas/question_bank.py#L680)

## 备份入口与操作顺序

现有运维 API：先 POST `/api/ops/preflights`，请求 `{"operation":"backup","reason":"manual","scopes":["grading"]}`；取得 confirmation_token 后 POST `/api/ops/jobs`，请求 `{"confirmation_token":"..."}`；等 job 成功，核对结果 outcome、filename、file_count。`grading` 范围实际包含 grading_system.db、question_bank.db、相关 user_data 与受控 taxonomy 文件，不是只备份评分库。[ops schema:69](../../../backend/api/schemas/ops.py#L69)、[router:180](../../../backend/api/routers/ops.py#L180)、[backup_core.py:173](../../../update_tools/backup_core.py#L173)

现有本地函数也可复用：

```python
create_backup(reason='manual', include_api_keys=False,
    include_logs=False, dry_run=False, scopes=['grading'])
```

返回 dict 含 zip_path、file_count、total_size、files、error。应确认没有 error 且有已发布 zip，再开始写库。标准 stage/activate 和逐点关联写入本身不自动替本轮创建完整备份。[backup_core.py:283](../../../update_tools/backup_core.py#L283)、[ops job:147](../../../backend/ops/jobs.py#L147)

建议的执行批次是：准备精确清单及完整载荷 → 受控备份 → 标准及未变化关系继承、154 点完整合并组在题库事务内写入并启用 → 按题保存 363 个 canonical/训练新版本并核对 → 检查最终活动包、权威关联、当前版本与旧记录保持。81 个重叠题须把两个版本范围分清。

`tools/maintain_question_bank.py` 可参考其同事务安装和全点验证，但不能直接拿本轮 154 行当它的 `--links` 输入。它要求恰好覆盖全部受影响题目及每题全部点；其 standard_plan 还对旧 payload 使用原始 json.loads，当前压缩存储须另核兼容，不能未经验证直接执行。旧 `build_key_step_release.py` 的发布编号、范围和全版本改关联逻辑也固定于旧批次，不能直接重跑。[maintain:129](../../../tools/maintain_question_bank.py#L129)、[build:681](../../../tools/build_key_step_release.py#L681)

## 尚未通过执行验证的事项

- 本轮没有运行任何写入、安装预演、合成回归或真实模型。新包和新 payload 是否通过全部当前校验，由主任务在执行前验证。
- 通过 shell 探测 `127.0.0.1:8035/api/healthz` 被本环境套接字限制拒绝，不能据此判断服务是否运行。没有启动、停止或重启应用。
- 标准切换保留旧包，`rollback_release` 也是现有仓库能力；但它不自动撤销后续逐题写入的新 canonical/训练版本，不能声称单次回退即可恢复本轮全部状态。
- 新旧点的历史诊断只读归类、难度派生是否需要刷新，以及实际页面是否采用最新人工版本，仍须在主任务的合成验证和最终只读核对中确认。不能用旧整点成绩伪造新子点证据。

验证：已核对函数签名、分支、事务、版本保护与上述匿名范围汇总；未执行真实写入。

测试：未改，仅源码研究。

文档：只新增本文，不改产品规则或正式标准。
