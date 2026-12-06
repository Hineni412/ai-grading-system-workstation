# 调查与待办索引

当前产品、架构、存储、测试和样式统一从[项目 README](../../README.md)进入。本目录保留仍有参考价值的研究、来源、词表和原型；历史测量只适用于原文注明的日期与输入，方案中的“尚未实现”不自动成为当前待办。

## 当前入口

| 需要查什么 | 入口 | 使用范围 |
|---|---|---|
| 系统架构治理 | [工作记录与优化任务池](architecture-governance.md)、[决策与行为基线](architecture-governance-decisions.md)、[技术与重复实现清单](architecture-governance-inventory.md) | 查模块所有权、已选方案和下一批验证范围 |
| 代理指令审计 | [文件清单、检查与消融结果](agent-instructions-audit-20261204.md) | 查已落实的自动检查、九次试验评分和最终取舍 |
| 尚未完成的功能与验证 | [待办](open-items.md) | 当前未完成事项的集中入口 |
| 桌面阅卷体验 | [逐页走查、实测结果与改进顺序](desktop-ux-audit-20261202.md) | 查工作台、弹窗和空状态的改动，以及成绩导入、总览、组卷和训练的后续验收 |
| AI 提示词与调用链路优化 | [三轮实验诊断与分批方案](ai-prompt-experiment-diagnosis-and-plan-20261130.md)、[Terra high 全部 70 份首返对照](terra-high-70-case-comparison-20261130.md) | 比较交付、评分与复核、选词、耗时和费用，区分实验改动与正式设置 |
| AI 服务商配置与严格 JSON | [开源项目做法与本项目建议](ai-provider-structured-output-research-20261202.md) | 对照服务商预置、自定义地址和带图阅卷的格式限制，评估可复用的调用方式与接入顺序 |
| 解答题按小问分类 | [实施路线与验收场景](essay-task-classification-plan-20261125.md) | 区分整题纯计算、实际应用等类别与含作图、含证明的小问，列出分类口径、旧题试标结果、隔离验收记录与正式库采用结果 |
| 隐式状态机初始盘点 | [网页清单](implicit-state-machines-20261113.html)、[调查原稿](implicit-state-machines-20261113.md) | 保留实施前 71 组有状态流程的状态、触发条件和代码定位；后续结果见完成清单 |
| 状态流程改进完成清单 | [使用者完整清单](state-machine-improvements-20261113.html)、[文字清单](state-machine-improvements-20261113.md) | 42 项已按 13 批实施验收，29 项保留；逐项列明实际结果与验证范围 |
| AI 自动化开发 | [公开案例与本项目建议](ai-automation-primary-sources-20261110.md) | 郭宇与 yetone 的公开流程、现有复用基础及先从实际问题形成候选的建议；尚未启用自动开发或定时任务 |
| 班级选择控件 | [12处入口与复用依据](class-selector-unification-investigation-20261109.md) | 9处单选共用班级筛选，两处多选共用勾选外观，导入保留对应下拉；当前界面规则见样式文档，未分班的独立筛选契约沿用原状 |
| 折叠入口 | [全站排查与改法](disclosure-ui-audit.md) | 逐页记录折叠入口的内容、去留与排版建议 |
| 通知样式 | [可切换原型](notification-layout-prototype-20261117/index.html)、[出现位置与样式建议](notification-layout-prototype-20261117/README.md) | 使用合成数据比较 12 个典型场景的现状与备选 |
| 扫描图像增强 | [算法调查与匿名实验](scan-image-enhancement-research-20261105.md) | 比较黑笔、打印题干、铅笔作图的对比度、细线与噪声；候选算法尚未接入，实际选择规则见考试阅卷文档 |
| 试卷删除与共用题保留 | [删除优化设计与验证](paper-delete-optimization-design-20261105.md) | 按现有引用关系删除独有题，保留共用题及资料；实现约定和标明输入范围的性能验证，当前行为以题库产品文档为准 |
| 作答要求与评分标准 | [题面任务与判定点对应方案](answer-requirements-and-rubric-plan-20261105.md) | 区分题面要求与参考解析，说明混合小问、结果判定、整数赋分和既有代码修复的验证边界；不代表全题库已经核查完成 |
| 解答题局部失分与克制补练 | [逐点证据调查、最小方案与六人隔离实验](grading-evidence-dimensions-investigation-20261107.md) | 保存匿名实验与实现依据；影响标记、谨慎掌握度、错题本局部分流及具体任务硬门槛已接入，历史未标记记录不重写，当前行为见阅卷及知识训练产品规则 |
| 考试和普通题库的入库重试 | [首批缺项、修复与续发方案](exam-intake-analysis-retry-plan-20261119.md) · [考试首次分析的回执耗时](exam-intake-first-analysis-receipts-20261119.md) | 两组 10 题的发送与恢复、考试费用与赋分的归属、重复写入的耗时 |
| 考试准备四项改进 | [合成验收与 Word 排版实测](exam-preparation-verification-20261203.md) | 赋分和补分类并行、已有成绩导入、同题费用、精简答复和浮动图归属 |
| 分析入库自动补打 | [六册缺失字段补打实施方案](analysis-intake-six-volumes-20261104.md) | 教师一次确认、缺失字段跨册匹配和进入分类储备的条件，以及隔离验收场景 |
| 学生个人知识图谱（已放弃） | 原资料见 Git 历史 `docs/requests/student-knowledge-map-prototype-20261031/` | 2026-11 评估后不做：知识点没有掌握度可着色；按失分小问追溯七年级时几乎所有学生得到同一份清单；按失分步骤追溯时 5 场考试只有 2 场有逐步结果，只找到 6 名学生、2 个七年级项目。未启用的关系批次、导入代码与原型已删除 |
| 考后讲评 | [v3 原型](review-lesson-v3-prototype-20261109/README.md)、[重设计原型](review-lesson-redo-20261102/README.md)、[旧版原型](post-exam-review-prototype-20261031/README.md) | v3 规则（题库解析内容、按小问分层与默认展开、精简步骤）已接入成绩中心正式实现，规则以阅卷产品文档为准；原型目录留作验证记录；重设计与旧版原型已被替代，仅留作对比 |
| 中考题跨学期候选 | [调整前调查](entrance-cross-term-source-20261027.md)、[当前规则](../product/KNOWLEDGE_AND_TRAINING.md#深圳中考参照) | 调查中的参照硬门槛已改为排序与提示；实际选题仍受资料、已学范围、目标、难度和原题排除限制 |
| 题型与知识标准 | [其他册题型来源与草稿](other-volume-question-types-20261020/README.md)、[九年级目录核查](g9-bnu2024-source-check-20261015.md)、[标签与自动题型方案](question-bank-labels-and-auto-types-plan-20261008.md) | 来源与候选保留；已实现部分以产品文档为准，标准发布与真实重打另行授权 |
| 关键步骤词表 | [词表与修订资料](key-step-vocabulary-20261020/README.md)、[八下候选](g8-lower-key-step-seed-research-20261011.md)、[八上审查](g8-upper-key-step-audit-20261011.md) | 保留定义、来源和教师审阅依据；历史版本号不表示当前活动标准 |
| 关键步骤诊断取舍 | [设计交接](key-step-diagnosis-handoff-20261009.md) | 题型章的失分诊断与技能目标兼容边界；当前行为见产品文档 |
| 命题训练 | [设计](teacher-item-writing-training-design-20261012.md)、[实施资料](item-writing-implementation-20261012/README.md)、[中考要求](teacher-item-writing-research-20261012/zhongkao-standards.md)、[比赛调研](teacher-item-writing-research-20261012/competitions.md) | 独立命题训练页面与评价流程尚未实现，原型与研究不代表已接入 |
| PDF、Word 排版 | [调查](question-bank-latex-layout-evaluation-20261002.md)、[一手来源](latex-question-bank-primary-sources-20261002.md) | 保留排版选型与实排依据；当前资源与交付条件见维护文档 |
| 八下试卷批量处理 | [问题清单](baxia-paper-processing-issues-20261031.md)、[确认方案](baxia-ab-e-repair-proposal-20261031.md)、[程序交付](baxia-ab-e-implementation-20261031.md)、[527 道原因核查](baxia-527-cause-review-20261031.md)、[误拦与结果简化](baxia-guard-and-results-20261031.md)、[分析入库规则与实施交接](analysis-intake-20261031/README.md) | 误拦、难度接收和处理结果展示已修复；两步分析、一次定向修复、截边界、渠道暂停、前置技能回退及费用上限已实现。候选共享和紧凑格式保留，已按新授权移除 B 本地估算拦截，保存故障不再触发付费修复，主任务保留未发送原因。[24 题续验](analysis-intake-20261031/b-followup-comparison-20261101.md)完成，实际 25 次请求；合并两份 40 题后为完成 33、完成·待归类 7、需处理 0，数学依据仍有待核对。正式两题答案曾按前次授权修正，本轮正式题库不改。426 题补关联与 32 题修复、词表及跨学期移动、考试路径拆分仍待另行授权，均未执行 |
| 试卷提取与导入样本 | [提取评估](paper-extraction-evaluation-20261024.md)、[提取验证](paper-extraction-implementation-20261024.md)、[月考复验](monthly-flow-reverification-20261024.md)、[期中卷与纯图片对照](midterm-pdf-intake-review-20261122.md) | 记录不同格式和排版的实测结果、逐题核对方法及尚待改善的情况。当前导入流程见阅卷文档 |
| 推荐算法与向量实验 | [方法调查](training-recommendation-performance-options-20261004.md)、[向量实验](vector-similarity-experiment-20261001.md) | 尚未接入的候选方法；不代表默认推荐已使用向量模型 |
| 个性化训练怎样选题 | [新规则](personalized-training-rules-20261202.md)、[八上考试与题库对照](personalized-training-replay-20261202.md) | 对照错题巩固、新练、每人一卷与共用一卷，复核难度及回收能更新的目标。供讨论，尚未接入 |
| 性能剩余空间 | [网页报告](first-refresh-backend-plan-20261031.html)、[报告原稿](first-refresh-backend-plan-20261031.md)、[首次刷新口径](backend-first-refresh-performance-investigation-20261003.md)、[学期重复计算调查](semester-mastery-s4-investigation-20261025.md)、[增量更新取舍](incremental-updates-3-5-20261025.md) | 第三轮首刷走查结束，性能未全部达半秒。A页评估半秒目标与后续投入顺序，建议尚未改变验收标准；G页列初始记录变化百分比，注明条件差异与缺失值，变化不等同纯代码收益 |
| 性能研究背景 | [提速调研](training-speed-research-20261018.md)、[候选方案](backend-next-performance-plan-20261018.md)、[热点试验](training-two-hotspots-evaluation-20261010.md) | 历史建议与撤回试验供比较；不作为当前实现说明或性能承诺 |
| 学情内存与原卷空间 | [归档与内存设计](learning-memory-and-answer-page-archive-20261029.md)、[空间调查](settings-space-investigation-20261011.md)、[备份清理依据](older-backup-inventory-20261011.md) | 包含只读测量与尚未实施的复核后压缩方案；当前保留、备份与清理规则见存储策略 |
| 原型与视觉取舍 | [组卷](assembly-workbench-prototype-20261012/README.md)、[已有成绩导入](existing-exam-import-prototype-20261022/README.md)、[导入流程重设计](import-flow-redesign-prototype-20261102/README.md)、[中考统一版](entrance-profile-unified-20261026/README.md)、[错因分析](cause-analysis-redesign-prototype-20261027/README.md)、[题库待处理与 AI 入口](question-bank-todo-redesign-20261029/README.md)、[出训练重设计](training-page-redesign-prototype-20261028/README.md)、[成绩中心标签与入口](results-center-tabs-prototype-20261110/README.md)、[界面选型](ui-visual-directions-20261027.md) | 使用合成或示例数据，不接真实业务；正式界面以样式文档和当前代码为准 |
| 已放弃的分数段页面 | [原型结论](knowledge-band-prototype-20261027/README.md) | 不做正式版；训练页的分数范围筛选已覆盖对应选人需求 |

## 历史记录

已由正式实现取代的后端交接、分段验收、任务中心、知识与训练合并、按标签筛选和便携交付实施记录不再作为当前入口。原内容保留在 Git 历史中；其他调查对旧测量的引用已指向固定历史版本，不把原始结论替换成今天的实现。

查旧文件可使用 `git log --all -- <原文件路径>`。词表、公开来源和仍需比较的匿名测量保留原文；当前功能与未完成事项分别只在权威文档和上方待办入口维护。
