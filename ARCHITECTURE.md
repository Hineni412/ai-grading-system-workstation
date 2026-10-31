# 系统架构

本文记录运行方式、模块连接和数据归属。业务规则见[考试阅卷](docs/product/GRADING.md)与[题库、组卷和训练](docs/product/KNOWLEDGE_AND_TRAINING.md)；文件保留和备份见[存储策略](docs/maintenance/storage-policy.md)，维护授权见 [AGENTS.md](AGENTS.md)。

## 运行与前端开发

系统采用 FastAPI + Vue，在本机单进程运行。FastAPI 挂载 `frontend/dist`，页面与 `/api` 同源；日常地址为 `http://127.0.0.1:8035`，健康检查为 `/api/healthz`，接口文档为 `/api/docs`。

`运行.bat` 调用 `backend.api.launcher --startup-checks`，在同一 Python 进程中依次核对前端构建、端口、本机词表、前端产物和待执行的受保护操作，然后启动服务。任一步失败即停止。结构版本和知识标准在启动时核对；启动只准备接口处理状态，不预计算业务结果。OpenAPI、模型客户端、Excel 与 pandas 按实际使用加载。启动器默认设置 `OPENBLAS_NUM_THREADS=1`，提交内存约少 480 MiB，计算结果不变。

`tools/ensure_frontend.py` 根据源码、题框编辑器、构建配置、依赖安装状态和产物状态判断是否复用上次成功构建。输入变化、产物缺失或没有成功记录时执行完整构建；构建失败或期间源码再次变化时拒绝使用旧产物。仅含预构建产物的便携包直接校验成品。

| 开发入口 | 职责 |
|---|---|
| `frontend/package.json` | 依赖版本与开发、检查、构建命令的唯一声明 |
| `frontend/src/router/index.ts`、`frontend/src/navigation.ts` | 路由与核心导航 |
| `frontend/src/api/`、`frontend/src/stores/` | 请求契约、读取状态与页面选择 |
| `frontend/src/components/` | 业务组件与共享控件 |
| `backend/api/app.py` | 生命周期、路由装配、错误处理、静态页面与存储维护调度 |
| `path_manager.py` | 数据、配置、日志、输出与备份位置 |

前端开发使用 `npm run dev`；正式构建使用 `npm run build`，仅构建与包体积检查使用 `npm run build-only`。开发代理目标由 `frontend/vite.config.ts` 和 `VITE_API_TARGET` 决定。共享 `frontend/dist` 与正式服务会影响其他任务；隔离验证方式见[测试文档](docs/testing/README.md)。

## 模块与数据归属

| 模块 | 拥有的数据与职责 | 跨模块协作 |
|---|---|---|
| 考试阅卷 | 考试配置、学生、答卷、评分、教师最终分、复核、报告及共同任务元数据 | 通过集成层提供只读成绩和作答证据 |
| 题库与组卷 | 规范题、来源出现记录、标签、知识标准、判定点、试卷篮与导出 | 用稳定题号与已确认关联接收考试上下文 |
| 知识训练 | 掌握度、推荐草稿、冻结训练卷、回收判定及训练证据 | 读取考试证据；复核发布后向掌握度投影，不反写考试分数 |
| 集成层 | 考试与题库之间的范围、关联、快照和证据投影 | 复用 `integration/` 的只读服务，不让训练模块直接读取阅卷库 |

两份核心库为 `user_data/databases/grading_system.db` 与 `user_data/databases/question_bank.db`。派生题目投影、上传文件、来源归档、报告、配置和维护回执的位置及备份分类统一在[存储策略](docs/maintenance/storage-policy.md)维护。

跨数据库没有原子事务。跨库流程通过稳定标识、修订、快照、操作令牌、回执和对账协作；训练证据先进入来源 outbox，再投影到掌握度。一个库提交成功不代表整项流程成功。模块内的普通免费写入使用现有修订号和自然幂等；付费请求与跨库操作保留各自的令牌和回执。

考试题目与题库规范题通过已确认关联连接。考试冻结本场判定资料和分值，训练冻结采用时的题面、答案、无分判定点与来源。题库后来修改标签或正文，不覆盖历史考试依据或冻结卷。共享题号规则由 `backend/question_id_contract.py` 维护。

## 数据结构与写入边界

当前 SQLite 结构由 `backend/current_schema/` 定义，历史升级清单位于 `migrations/`。空库在事务内直接建立当前结构并核对签名；完整当前库核对定义、实际结构与迁移记录。旧库通过既有 `backend.ops` 预演、备份和受保护升级；未知或失败状态由版本闸门拒绝启动。更新、迁移及回退的具体步骤见[打包与更新](docs/maintenance/packaging.md)。

知识发布可共享未变化的逐点关联来源组，`effective_evidence_point_knowledge_links` 提供发布时的完整有效行；允许身份与来源范围随发布冻结。编辑前在同一事务内把相关共享组及依赖发布落为物理行，再执行原写入。旧标准、历史关联与证据快照保留。

推荐修订正文按草稿和修订号唯一保存，主记录和事件引用对应修订。草稿、冻结快照、知识发布、判定资料和分析正文使用压缩存储，旧 JSON 为兼容输入；字段和备份规则见存储策略。读取兼容格式不授权自动迁移真实数据。

内容身份集中由题库判定资料与分析模块维护。题面、答案或题型变化时，写入事务使旧判定版本及关联索引失效；普通读取复用已保存身份和题目内容索引，不为每次翻页重新计算正文摘要。费用确认使用的输入指纹与普通读取版本是不同用途。

## 页面读取与证据契约

### 题库与组卷

题库读取由 `question_bank/services/question_read_service.py` 组织。可用性、判定点数、知识与题型、难度、技能缺口、分析状态、中考参照及补齐结论按写入版本维护在派生投影中。列表先按条件查表、排序和分页，再取当页正文、图片与名称；首次建立、库替换或知识目录变化按批重建，批次全部完成后推进完成标记。

分类储备属于题库模块。未匹配结论和词表观察提供储备输入；`backend/jobs/classifications.py` 负责一次授权请求及免费确认发布。完整输入与返回保存在题库受控目录，任务表提供待确认状态；章节题型整理也先进入提案，再复用题型发布事务。考试分数、教师最终分锁和训练证据不随分类整理改变。

题库分析入库分为 A 题目分析和 B 补关联。A 只带题型与五维标签候选；导入分析保存后，通过带费用上限授权的 `knowledge_link` 任务接续 B。补齐任务在同一流程中依次执行 A 与 `missing_links`。考试配置与 `criterion_backfill` 继续一次整份分析，不拆分判定快照。题库分析在现有 `training_criteria/repository.py` 保存付费业务回执，先保存返回再解析和落库。独立知识关联复用该存档；本地恢复从原任务编号进入，复用标签与判定资料写入，不进入模型或章节整理入口。同一题库的打标、补齐和独立关联任务共用现有执行锁排队，单批内部请求仍可并发。回执文件、题库与任务库之间靠原编号和可重复接收对账，不构成跨库原子事务。

`question_skill_index.py`、`question_projection.py` 与 `chapter_exam_profile.py` 共享题目范围和当前有效关联。投影保存过程点是否已有前置技能，入库补齐不再把这些点算作必补缺口；原直接技能索引与训练目标保留；另存按点直接优先、前置回退的诊断技能，供题卡卡点读取。考试步骤诊断沿用冻结快照的同一规则，对所有学期开放。补齐结论同时保存完成、完成·待归类、需处理三种用户状态，读取只汇总既有行。章节考情与逐题考频共用同源卷组、阶段分母及难度准备，并在同一派生库事务保存。原题所属卷组从考频分子、分母同时剔除，无分母返回空值。

推荐和班级组卷先按投影限定训练目标、前置范围和整题难度，再读取合格候选的详细资料，不截断合格候选数量。重复题代表仍按原题号和既有去重规则确定；个人卷按本人记录排除近期原题，同组卷按成员并集排除。逐生难度、任务可观察性、相似题和整卷数量限制由现有选题服务判断。

组卷页面与题库通过 assembly store 共用试卷篮。当前卡片按需读取候选与首批题面；保存仍核对修订与来源。快速起草只返回候选，由前端按修订一次保存；来源冲突保留已有试卷篮。从班级组卷生成训练草稿复用训练模块，以组卷修订和班级幂等，固定全班同题同序。

深圳中考参照由 `exam_reference.py` 统一提供参考原题保留、匹配状态和排序优先级，题库、班级组卷与个性化推荐共用。中考考情报告只取星标参照卷的题目字段，直接查询已保存的主题型和直接知识索引；同型题数量和列表按主题型索引筛选规范题，复用原有去重、来源分类及难度关系规则，不为浏览报告重建全库参照匹配。未匹配参照、地区待核对不会单独排除其他条件合格的题；完整业务条件见题库产品文档。

### 学情与训练

`integration/evidence_scope.py` 提供考试范围和位次投影，`DiagnosisProfileService` 提供诊断与全年级掌握度。考试读取统一尊重教师最终分锁。目标类型由 `question_bank/question_types.py` 按章确定，题型章、知识点兜底章和兼容技能章可在同册并存。

学情看学生与看题型共用 `POST /api/training/overview` 和 `stores/mastery-overview.ts`。位次参考人群为整场有成绩学生，切换页面班级不缩小排名基准。出训练使用名单勾选，保留一人一卷和人工多人同卷；未指定成员的自动分组请求返回暂停提示，指定成员核对和已有草稿继续可用。

| 诊断响应 | 使用范围 |
|---|---|
| 默认完整响应 | 完整业务调用与采用前核对 |
| `include_student_detail:false` | 兼容群体摘要 |
| `response_mode:display` | 兼容显示响应 |
| `response_mode:display_shared` | 出训练页；共享目录与六项数组传输，前端恢复完整显示列表 |
| `response_mode:paper` | 生成试卷页；只取出卷所需目标身份、知识目录和原题失分引用 |

共享显示保留全部学生、知识项、掌握度、档位及观测、证据与来源引用数量；前端校验索引、数组长度和数值，再恢复独立对象。精简显示不代替采用、冻结及发布所需的完整来源检查。

掌握度唯一入口是 `question_bank/mastery/current.py`，拟合与区间在 `mastery/model.py`。缓存和保存快照按已有数据版本、知识发布、范围、自然周、参数及排除项区分。只读取选中目标时仍使用同一完整证据拟合的结果，不把局部结果当作整份发布。题库改动、考试改分和训练发布通过既有版本与失效路径通知读取方。

`integration/semester_mastery_updates.py` 通过 `SemesterMasteryStore` 在题库数据库同一事务发布掌握度、学生视图与组卷错因索引。掌握度行共享目标名称、稳定标识和参数版本，保留无观测行及全部计算字段；读取按学生和目标筛选，兼容原有独立对象行。组卷错因的场次题目状态、学生原因与分类记录由三张 `semester_assembly_*` 派生表保存，只取选定考试和学生，不保存作答正文或图片。后台发布模式下，没有该索引时返回更新状态；非发布模式仍使用原有来源计算。派生表不推进题库来源版本，避免发布触发自身重算。

### 成绩、错因与报告

工作台只读组合考试概况、样卷就绪、题库状态、训练卷列表状态与学情，不生成报告或训练证据。报告汇总读取已保存状态和改分时间，不在首页准备题图与公式。

成绩明细、班级分析、错因分析和学生作答证据复用成绩仓储及考试冻结快照。已保存错因按考试、学生与失分范围读取，不重建模型输入；旧输入缺少逐生结构时使用已有分析资料兼容投影。当前错因页的题目与学生详情在抽屉中阅读，复用原题与作答查看能力。

个人报告由 `backend/personal_reports.py` 维护输入与保存状态，在线、离线共用 `backend/reporting/analysis_report_exporter.py` 的渲染器。叙述、统计、原卷图片和临时导出分别读取；在线作答图按需从受控原卷裁切，不额外保存副本。离线 HTML 每个物理答卷页只内嵌一次，各题区通过 SVG 引用；ZIP 把这些页改为包内共享资源，不依赖原目录。`backend/files/page_archive.py` 为压缩页提供逻辑路径别名，媒体、报告与原卷导出复用，页标识和坐标不变。已保存或需要更新的结果均可阅读；模型生成与更新规则见阅卷产品文档。

试卷评价由 `backend/reporting/paper_review.py` 只读组合成绩、错因、题库难度、主次题型、冻结判定资料和章节考情，不调用模型。没有已保存错因结果时复用轻量成绩快照，不装配作答诊断正文；已有错因结果沿用原有完整证据读取。原题只读文字时不检查未请求的图片文件，图片仍在实际读取时核对。

考前掌握度排除本场，保持原学期人群基准。学情资料版本与参数一致时，直接读取正常学情发布已保存的完整拟合输入；资料缺失或过期时从原始证据装配。两路均严格截取本场之前的考试与训练证据，并用完整人群重新拟合，只提取本场参考学生有观测的目标概率并取平均，不计算本页不用的协方差、区间、档位和趋势。章节考情读取所涉册的既有统计，需更新时只构建该册考情与考频，不连带重建推荐选题和素材投影。已有可用主题型的题目不再读取随后会被主题型覆盖的逐点知识关联。

## 请求、任务与恢复

API 通过 `backend/api/` 的路由、契约和服务连接领域模块。旧页面加载结果不能覆盖新考试或新范围；页面读取复用相同范围的在途请求，写入或后台任务结束后使相关结果失效。保存、教师最终分锁、费用确认和恢复检查位于实际写入路径。

后台 Job 在应用进程内执行，状态持久化；进程退出后任务不会继续运行。任务中心负责进度、失败、结果与重新进入，不把重新打开结果等同于重新请求模型。临时导出由 `JobFileService` 与应用生命周期回收，具体保留期限见存储策略。

付费分析、批改、报告和趋势补充报告各自维护提交确认与持久回执。已保存的失败返回可通过同一接收路径本地重验；结果未知不能视作未发送，不自动追加付费请求。任务接口只提供本机页面所需状态；普通日志与敏感正文的边界见[安全文档](docs/security/SECURITY.md)。

## 模型与文档通道

`backend/llm/policy.py` 是请求种类、超时、限速和有限重试的代码权威，`backend/llm/errors.py` 统一失败分类。模型配置保存本机服务目标、密钥和执行参数；密钥不进入业务导出、文档或 Git。

外部对话式助手使用 `backend/llm/external_assistant.py` 的本机通道；`tools/assistant_tasks.py` 提供接题与回填。通道不启动模型、不登录账号、不转发真实 API；请求和回执保存在受控任务目录，结果回到原题库分析或阅卷流程校验。操作见[外部助手说明](docs/maintenance/assistant-operations.md)。

本地 OCR 由 `backend/document_parsing/local_ocr.py` 共用 MinerU PP-OCRv6 ONNX 实例和识别锁，使用 CPU；模型文件随运行环境预置，识别中不下载。姓名预检、印刷题框和得分标注的本地识别不等于完整试题解析；模型缺失时按对应业务保留远程兜底或待核对状态。Word、PDF 转换与资源准备见打包文档。

Word 导入共用 `question_bank/importers/docx_importer.py`。旧 MathType 公式在独立子进程转换为 Word 原生公式；同一文件内相同输入只转换一次，失败保留原图与核对提示。转换与富文本解析返回独立副本，不修改原文件或冻结资料。

## 领域代码入口

| 领域 | 主要入口 |
|---|---|
| 考试评分与执行 | `backend/scan_grading/`、`backend/repositories/results.py` |
| 样卷题框 | `backend/answer_regions/` |
| 已有成绩与作答诊断 | `backend/score_import/`；原成绩、候选核对分和诊断分别保存 |
| 考试与题库关联 | `integration/`、`backend/question_id_contract.py` |
| 班级分析与关键步骤诊断 | `backend/analytics/service.py`、`backend/class_analysis.py`、`backend/step_diagnosis.py` |
| 知识目录与发布 | `question_bank/taxonomy/curriculum_catalog.py`、`question_bank/knowledge_graph_release/loader.py` |
| 题库读取与派生投影 | `question_bank/services/question_read_service.py`、`question_projection.py`、`question_skill_index.py` |
| 分析接收与判定点 | `question_bank/training_criteria/`、`question_bank/solution_evidence/` |
| 章节题型提案与分类储备 | `question_bank/services/chapter_type_service.py`、`question_bank/services/pool_type_service.py`；`classification_reserve.py` 组织各字段储备，`classification_publish.py` 复用知识标准与逐点关联事务完成教师确认发布 |
| 技能缺口与候选 | `question_bank/services/skill_gaps.py`、`question_bank/services/skill_candidates.py` |
| 中考参照与趋势 | `question_bank/services/exam_reference.py`、`question_bank/services/entrance_trends.py` |
| 推荐、冻结与训练导出 | `question_bank/personalized_papers/module.py`、`question_bank/recommendation/` |
| 普通 Word / PDF 导出 | `backend/jobs/assembly_export.py`、`question_bank/exporters/` |
| 讲义与错题本 | `backend/jobs/training_handout.py`、`backend/jobs/wrong_question_export.py` |
| 原卷清理与页面存档 | `backend/files/session_originals.py`、`backend/files/page_archive.py` |
| 备份、去重与恢复 | `backend/ops/`、`update_tools/backup_core.py` |

兼容输入只在相应加载边界转换；它不是新建入口，也不授权自动改写真实数据。算法内部的批大小、缓存预算和迭代参数以所属代码为准，文档只保留跨模块必须遵守的契约。
