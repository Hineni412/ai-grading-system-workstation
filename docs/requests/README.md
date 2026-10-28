# 调查与待办索引

本目录保留仍可用于讨论的调查、实验和待办。产品行为以根目录 README 索引的权威文档为准。历史测量只适用于原文注明的输入和日期。

| 主题 | 保留入口 | 用途与未完成范围 |
|---|---|---|
| 便携交付与外部助手操作 | [交付方案](portable-release-and-assistant-workflow-20261028.md) | 已确认浏览器界面、对话式助手操作、私有包携带 API 配置及 2.0.0 版本；本次准备工具和验证，不生成真实交付包 |
| 旧标签指纹兼容失败 | [调查与最小修复建议](tag-compatibility-fingerprint-investigation-20261028.md) | 已定位为 10 月 25 日新增候选范围字段进入旧格式计算；固定历史字段的内存实验及原失败用例通过，业务修复尚未实施 |
| 题库增量更新与学情重复保存 | [第 3—5 项实现与后续范围](incremental-updates-3-5-20261025.md) | 已实现 5、4A、3A：共享章节考情与考频准备、保留拟合复用后的数值、补题号索引。35 项现有回归及合成完整任务对照通过；当前规模单题刷新未见明确提速。3B 全局变更序号与 4B 局部页面组装未实施 |
| 全系统版本与重复计算 | [本轮调查与证据](system-redundancy-audit-20261025.md) | 8 项修复已正式启用；运行代码净减 8 行，局部耗时、内存与保存一致性见报告。已衔接学期改造，三项升级完成且原有业务记录逐项一致；1 项回归失败在修改前也可复现 |
| S4 学期学情重复重算 | [详细调查与 AI 交接](semester-mastery-s4-investigation-20261025.md)、[可视化概览](semester-mastery-s4-investigation-20261025.html) | 只调查，未实施：核对全册失效链路、数值与推荐依赖、隔离样本 204.1 秒及 15 次推荐请求的 160.8 秒；区分已证实事实和待验证推断，列出按学期更新的边界与对照方法 |
| 试卷提取通用性与耗时 | [评估报告](paper-extraction-evaluation-20261024.md)、[实施与验证](paper-extraction-implementation-20261024.md) | 已修复题号、Word 答案表与冲突提示、PDF 题干答案分离，并实施原文件内公式去重和候选请求精简；6 份原文件本地解析与保存重开通过。其中月考样本已完成真实 Gemini 入库，证据见下方月考复验；其余样本的真实模型、真实扫描件及复杂版式尚未验收 |
| 已有成绩导入界面原型 | [三版交互原型与故障说明](existing-exam-import-prototype-20261022/README.md)、[打开原型](existing-exam-import-prototype-20261022/index.html) | 保留普通批改考试结构，比较导入分支的三种布局；正式前端尚未改造。Word 重复配图导致接收失败的共用解析修复已通过隔离验证 |
| 已有考试导入与原卷诊断 | [详细方案](existing-exam-import-plan-20261021/README.md)、[流程图](existing-exam-import-plan-20261021/index.html)、[交付说明](existing-exam-import-plan-20261021/delivery.md)、[月考真实流程复验与修复](monthly-flow-reverification-20261024.md) | 月考样本已完成 20 题 Gemini 入库、84 份原成绩及 168 张答题卡保存重进，分数与 Excel 导出逐项一致；原卷读取、批注 PDF、小问提示及合并组显示合计已修复并通过合成页面与回归验证，新分析增加标题层级约束；未重跑真实模型或真实学生作答诊断 |
| 中考考情统一版与深圳同型 | [方案与已确认决定](entrance-profile-unified-20261026/README.md)、[交互原型](entrance-profile-unified-20261026/index.html) | 已确认：按主题型标“深圳同型”并显示难度差，覆盖所有试卷，推荐规则不变；单卷与多卷同一页面结构（重点题型、卷面地图、变化趋势）。标注与统一版页面均已实现；多卷情形只有 1 套参照卷未实测 |
| 中考考情重设计 | [设计方案](entrance-profile-redesign-20261020/README.md)、[交互预览](entrance-profile-redesign-20261020/index.html) | 已实现：最近三年深圳卷的卷面结构、题位对照、按学期累计的考点延续与变化、外地卷三档对应（A 档进入自动候选）与同页看题；隔离库首次加载约 1 秒。未实现：试卷库按覆盖题位排序、题卡“深圳 N 年中 M 年考此考点”、按题位专项组卷、仿深圳卷 |
| 出训练提速 | [调研与方案](training-speed-research-20261018.md)、[实施交接](training-speed-handoff-20261018.md) | 学期发布时保存全部学生与各班的学情页面、默认已学范围及各已学单章的推荐小组；真实题库已升至 054，真实环境学情页约 0.03 秒、默认与单章小组推荐约 0.2 秒。组卷候选约 3–4.4 秒、改设置后的小组推荐约 8–18 秒未达目标；商用式快速分组对照后用户决定保留现有分组，保持结果不变的完整重写已对照并停止 |
| 后端下一轮改进 | [调查方案](backend-next-performance-plan-20261018.md)、[可视化报告](backend-next-performance-plan-20261018.html) | 调查时真实库为 053（现为 054）；91 人两章的新 9 题条件首回 28.14 秒、重复约 0.23 秒；深度缓存比较已在 `78f8ee17` 删除，后续提速及实测见“出训练提速” |
| 后端五阶段 | [效果页](backend-five-stages-results-20261018.html)、[效果文字](backend-five-stages-results-20261018.md)、[阶段 1 交接](backend-read-model-stage1-handoff-20261017.md)、[阶段 1 交接网页](backend-read-model-stage1-handoff-20261017.html)、[路线图复核](backend-roadmap-review-20261018.md)、[复核网页](backend-roadmap-review-20261018.html)、[实施约束](backend-stages2-5-execution-20261018.md)、[阶段 2 交接](backend-stage2-handoff-20261018.md)、[阶段 2 验收](backend-stage2-coordinator-acceptance-20261018.md)、[阶段 3 交接](backend-stage3-handoff-20261018.md)、[阶段 3 验收](backend-stage3-coordinator-acceptance-20261018.md)、[阶段 4 交接](backend-stage4-handoff-20261018.md)、[阶段 4 验收](backend-stage4-coordinator-acceptance-20261018.md)、[阶段 5 交接](backend-stage5-handoff-20261018.md)、[阶段 5 复验](backend-stage5-coordinator-acceptance-20261018.md) | 代码与本轮合成正确性、恢复验收结束；全部速度目标未通过；真实库此后已经受保护升级至 054；真实答卷压缩和历史清理未执行；旧标准迁出仅提供引用清单 |
| 待办 | [未完成事项](open-items.md) | 汇总仍未完成或待核实的候选，不充当已实现功能说明 |
| 题库待处理分流 | [三版交互原型](question-bank-todo-prototype-20261015/README.md) | 已选择 B 的流程结构并实现题库待处理页；原型保留三种布局供对照，使用合成题目，当前规则见题库产品文档 |
| 后端读取与存储 | [只读调查](backend-storage-readonly-investigation-20261015.md)、[优化验证](backend-storage-optimization-20261015.md) | 缓存定位、已授权存储整理与旧指纹精简；记录正常权限读取对照、历史兼容边界及未达成的 1 秒目标 |
| 空学期读取 | [七项优化与验证](backend-empty-semester-performance-20261015.md) | 七项已实现，记录同输入冷读、命中、新进程与五个页面的只读对照；空范围、延迟资料和按册失效已核实，整页首次一秒目标仍未达成 |
| 八上首次读取 | [实现复核与优化方向](backend-g8-upper-performance-review-20261015.md)、[四处实现与整页验证](backend-g8-upper-performance-implementation-20261015.md)、[概览刷新专项](backend-g8-overview-performance-20261015.md) | 知识资料准备已精简，补回精简读取中的教师复核批次号；含实际写盘的八上首次整页 1.45 秒、完整刷新 1.10 秒，仍未稳定低于 1 秒；完整掌握度无稳定提速的实验已撤回 |
| 九下与深圳中考备考 | [讨论方案](g9-shenzhen-exam-prep-design-20261015.html)、[九下来源核查](g9-bnu2024-source-check-20261015.md) | 共用参照功能已启用，题库已备份并升级，正式页面与只读接口检查通过；星标联动、筛选和标灰已通过合成验证，真实试卷筛选效果与年份系数尚待校准；已从用户保存的组卷网页面核验北师大版（2024）九下完整细分树，146 个节点（含 128 个细分知识点）已接入六册目录和正式题库活动标准，原题目与训练数据保留 |
| 后端架构与性能 | [四项改进与验证](backend-architecture-performance-review-20261013.html) | 四项已按顺序实现；记录共享刷新、组卷难度、考试分析与掌握度的前后对比及合成验证边界，正式页面耗时未测 |
| 合并后性能与业务审查 | [九项修复与证据](backend-business-performance-audit-20261013.md) | 8 项问题与第 9 项掌握度优化已实现；16 万条合成观测的完整拟合中位耗时减少 18.1%，记录验证范围与限制 |
| 设置布局与本机空间 | [调查与改进建议](settings-space-investigation-20261011.md)、[备份与试验副本清理结果](older-backup-inventory-20261011.md) | 设置布局调整与已授权清理依据；仅保留一份当前数据库备份，完整业务备份限制、快照保留及推荐正文压缩仍待处理 |
| 页面与性能巡检 | [问题与根因记录](ui-performance-audit-20261007.md)、[概览](ui-performance-audit-20261007.html) | 九项修复完成，8035 三种桌面尺寸复测及同输入核心、实际接口核验通过；模型、改分、生成与恢复流程未执行 |
| 首次分组与推荐计算 | [优化与调查记录](training-first-compute-audit-20261009.md)、[测量概览](training-first-compute-audit-20261009.html) | 进一步四步优化已实施；91 人两章同输入各 5 次完整重算，分组与掌握度精确一致，首次重算仍未达到 5 秒 |
| 首次重算剩余空间 | [完整评价与实施交接](training-performance-remaining-handoff-20261009.md)、[实施与自测交接](training-performance-implementation-handoff-20261009.md)、[独立验收](training-performance-independent-acceptance-20261010.md) | 保留原 22 项评价与失败守护；实施 7 项，独立复跑 297 项测试及完整响应、掌握度和三范围组卷对照通过。独立同条件中位数降低 26.39%，当前单版本五次完整重算中位数 73.27 秒，首次 5 秒目标未达成；正式 HTTP、页面和真实改分后刷新未验收 |
| 完整资料与题目素材复用 | [实施试验和取舍](training-two-hotspots-evaluation-20261010.md) | 四个候选均已比较，每个局部步骤各五次；完整匹配、素材快照和检查键一致，未证明稳定净收益，候选全部撤回。记录内存压力、失败样本与未验证范围；首次 5 秒目标未达成 |
| 训练进入与切班性能 | [实施与验证](training-entry-performance-20261008.md)、[概览](training-entry-performance-20261008.html) | 正文复用、指定题读取、有限预取和显示精简已实施；同输入测量、页面检查与真实生成的验证范围分别说明 |
| 题库结构简化 | [简化设计](question-bank-simplification-design-20261007.md) | 统一当前判定依据、内容摘要与升级协调已实现；保留设计取舍、兼容边界，以及未执行的真实转换、物理删表和实际旧机验收 |
| 首次刷新 | [性能调查](backend-first-refresh-performance-investigation-20261003.md) | 合并首次刷新与两秒目标的证据边界；真实更新后的完整页面耗时待验收 |
| 后端性能复审 | [实施与验证报告](backend-performance-reaudit-20261005.html) | 六项基础优化及完整分组三项已落实；首次耗时补充独立进程比较，缩减匹配范围尚未证明大幅提速。轻量计算表、批量试组和现有预热顺序调整为待验证方案。匿名规模与耗时经用户授权保存 |
| 训练推荐 | [实现与测量交接](training-recommendation-backend-handoff-20261004.md) | 定位当前相关入口与比较条件；实现规则仍以架构和产品文档为准 |
| 推荐优化候选 | [方法调查](training-recommendation-performance-options-20261004.md)、[方案图](training-recommendation-performance-options-20261004.html) | 比较可复用方法及未实施的适用条件 |
| 掌握度模型 | [模型调查](mastery-model-v3-plan-20261001.md) | 保留模型与参数选择依据；原型代码不用于当前运行 |
| 排版 | [排版调查](question-bank-latex-layout-evaluation-20261002.md)、[一手来源](latex-question-bank-primary-sources-20261002.md) | 已有合成实排依据，以及高中、断网新工作机和纸面验收的限制 |
| 相似题向量 | [实验](vector-similarity-experiment-20261001.md) | 只读实验依据；正式持久化、增量更新和模型接入尚未实现 |
| 外观审查 | [历史组件审查](frontend-component-audit-20261001.html) | 保留视觉比较材料；历史快照与旧数量不代表当前状态 |
| 页面文字与阅读层次 | [Impeccable 只读检查](impeccable-ui-audit-20261012.md)、[家长报告逐题整合评估](personal-report-question-detail-evaluation-20261012.md) | 学情与题库说明折叠、报告考查点折叠和手机正文字号已实现；报告原有页面顺序保留。逐题直接展示截图与完整内容，屏幕取消重复附录，打印保留全部失分题 |
| 题型改版 | [方案](question-type-redesign-plan-20261006.md)、[交接](question-type-redesign-handoff-20261007.md)、[进度网页](question-type-redesign-status-20261007.html) | 八上按题型诊断与配题；页面已人工验收，新导入、报告和权威文档已补齐。真实 v9 已获授权并启用；57 道预存失效题全部恢复，2 道歧义文字按用户确认修正。1292 道已标题型题均纳入；3 道低置信度题型抽查及实际训练收益仍待验证 |
| 其他册题型表与中考题归册 | [做法与进度](other-volume-question-types-20261020/README.md)、[九上第四章草稿](other-volume-question-types-20261020/g9-upper-c04-projection-and-views.md) | 题型表以学科网细项和网上公开目录为底稿逐章起草、老师审核；中考题按单一册或所涉最后一册归册；九上第四章已审定、其余 5 章草稿待审，发布、AI 归类入口和归册统一均尚未实现 |
| 题库标签与新册自动题型 | [方案](question-bank-labels-and-auto-types-plan-20261008.md) | 已确认的标签分层、知识点恢复可写、新册按章自动整理题型、按章切换训练目标与各模块影响；全部尚未实现，模型调用、数据库迁移与真实重打需逐次授权 |
| 关键步骤诊断 | [交接](key-step-diagnosis-handoff-20261009.md) | 技能改作失分步骤诊断的已确认决定、统计口径、只读原型与复用入口；试题诊断热点、学生作答证据与学情肖像的“反复卡点”、题型详情“卡在哪一步”和训练草稿“对应卡点”标签已实现，当前规则见阅卷与知识训练产品文档；跨考试同章复测的卡点追踪尚无数据 |
| 按标签多维筛选 | [重设计方案](question-bank-tag-filter-redesign-plan-20261008.md)、[交互原型](question-bank-tag-filter-prototype-20261008.html) | 已实施章节树与多维标签组合筛选、知识点精确匹配、旧地址兼容和本页技能入口退役；保留设计依据，当前规则见题库产品文档，原型只用合成数据 |
| 教研提升·试卷评价 | [实施方案](paper-review-implementation-plan-20261011.md)、本机原型 `paper-review-prototype-20261011/` | 已实现并通过正式 8035 的只读页面验收；阈值校准尚未实现。方案和本机原型保留取舍依据，当前规则见阅卷产品文档 |
| 教研提升·命题训练 | [设计方案](teacher-item-writing-training-design-20261012.md)、[实施交接](item-writing-implementation-20261012/README.md)、[中考官方要求](teacher-item-writing-research-20261012/zhongkao-standards.md)、[比赛与遴选调研](teacher-item-writing-research-20261012/competitions.md) | 单人按给定材料命一道题：八步分维度作答、上传识别核对、AI 评价与九维量表；本机原型 `item-writing-prototype-20261012/` 只用合成材料与示例评价。已确认复用 authoring 表并由 AI 从题库抽取原生情境作材料；迁移已授权、情境抽取已试运行 10 道；实施交接已写好，代码全部尚未实现，批量抽取与真实 AI 评价需另行授权 |
| 知识与训练页合并 | [合并方案](knowledge-training-merge-plan-20261009.md)、[交互原型](knowledge-training-merge-prototype-20261009.html) | 学情总览与知识结构合并为学情页，按章节与按学生合并为出训练页，去掉综合／专项并增加批量选人；已确认方向，原型只用合成数据，正式页面全部尚未实现 |
| 八下关键步骤种子词表 | [调查候选](g8-lower-key-step-seed-research-20261011.md) | 北师大版（2024）八下 113 条关键步骤候选与跨册前置、排除项清单；仅供老师审阅，系统不读取，判定点覆盖筛选与正式标准发布尚未进行 |
| 八上关键步骤词表审查 | [只读审查](g8-upper-key-step-audit-20261011.md) | 已启用 111 条关键步骤逐条处理意见（保留 81／仅客观题 13／改名 6／合并 5／退役 5／拆分 1）、473 个未挂判定点归类与多挂点主技能规则；仅调查建议，未改任何数据，执行须发布新知识标准并另行授权 |
| 任务中心改版 | [实施方案](task-center-redesign-plan-20261012.md)、本机原型 `task-center-prototype-20261012/` | 已实现方案一：右下角进度圆环、浮层列表、带倒计时条的结果卡片、开始提示、已查看任务 10 分钟后自动移出、进度弹框只留“转到后台”；合成数据原型保留作取舍依据 |
| 关键步骤新标准 v11 | [决定与发布步骤](key-step-release-20261012.md) | 用户对八上审查的决定、七上七下关键步骤词表、逐点判定资料、代码规则与副本演练结果；真实题库尚未发布，须单独授权 |
| 已保存数据直接读取 | [统一规则与验收](saved-data-read-retention-unified-plan-20261009.md) | 每项结果一份、有保存内容就直接读取、需要更新只提醒；读取与保存规则已实施，旧报告与整理预估的只读验收通过 |
| 重复检验与重算删减 | [排查与删减计划](system-read-redundancy-removal-plan-20261010.md) | 2026-10-10 全系统源码审计的当前行为与删减计划；写作时计划尚未实施，后续实施情况未回填本文，当前行为以架构文档为准 |
| 页面改版原型 | [组卷工作台](assembly-workbench-prototype-20261012/README.md)、本机原型 `exam-design-prototype-20261012/`（命题训练）、`question-card-redesign-prototype-20261012/`（题目卡片）、`settings-redesign-prototype-20261012/`（设置页）、`workbench-home-prototype-20261013/`（工作台首页） | 静态原型，只用虚构或合成数据，不接后端；保留取舍依据，是否已实现以对应产品文档为准 |
| 知识点 × 分数段 | [原型说明](knowledge-band-prototype-20261027/README.md)、[打开原型](knowledge-band-prototype-20261027/index.html) | 三种呈现方式对照，只用合成数据；已决定不做正式版，出训练页按考试得分率筛选学生已覆盖“某段学生先补什么” |
| 错因分析重设计 | [原型说明](cause-analysis-redesign-prototype-20261027/README.md)、[打开原型](cause-analysis-redesign-prototype-20261027/index.html) | 三种版式对照，只用合成数据；已按版式 A 实现为成绩中心“错因分析”页签，原型保留作取舍依据 |

已被正式页面与权威文档取代的实施方案、验收流水和原型不继续占用当前目录。需要回看时，在 Git 历史中定位原文件；实际操作入口从 [项目 README](../../README.md) 查找。
