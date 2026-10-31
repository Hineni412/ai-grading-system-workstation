# 调查与待办索引

当前产品、架构、存储、测试和样式统一从[项目 README](../../README.md)进入。本目录保留仍有参考价值的研究、来源、词表和原型；历史测量只适用于原文注明的日期与输入，方案中的“尚未实现”不自动成为当前待办。

## 当前入口

| 需要查什么 | 入口 | 使用范围 |
|---|---|---|
| 尚未完成的功能与验证 | [待办](open-items.md) | 当前未完成事项的集中入口 |
| 中考题跨学期候选 | [调整前调查](entrance-cross-term-source-20261027.md)、[当前规则](../product/KNOWLEDGE_AND_TRAINING.md#深圳中考参照) | 调查中的参照硬门槛已改为排序与提示；实际选题仍受资料、已学范围、目标、难度和原题排除限制 |
| 题型与知识标准 | [其他册题型来源与草稿](other-volume-question-types-20261020/README.md)、[九年级目录核查](g9-bnu2024-source-check-20261015.md)、[标签与自动题型方案](question-bank-labels-and-auto-types-plan-20261008.md) | 来源与候选保留；已实现部分以产品文档为准，标准发布与真实重打另行授权 |
| 关键步骤词表 | [词表与修订资料](key-step-vocabulary-20261020/README.md)、[八下候选](g8-lower-key-step-seed-research-20261011.md)、[八上审查](g8-upper-key-step-audit-20261011.md) | 保留定义、来源和教师审阅依据；历史版本号不表示当前活动标准 |
| 关键步骤诊断取舍 | [设计交接](key-step-diagnosis-handoff-20261009.md) | 题型章的失分诊断与技能目标兼容边界；当前行为见产品文档 |
| 命题训练 | [设计](teacher-item-writing-training-design-20261012.md)、[实施资料](item-writing-implementation-20261012/README.md)、[中考要求](teacher-item-writing-research-20261012/zhongkao-standards.md)、[比赛调研](teacher-item-writing-research-20261012/competitions.md) | 独立命题训练页面与评价流程尚未实现，原型与研究不代表已接入 |
| PDF、Word 排版 | [调查](question-bank-latex-layout-evaluation-20261002.md)、[一手来源](latex-question-bank-primary-sources-20261002.md) | 保留排版选型与实排依据；当前资源与交付条件见维护文档 |
| 八下试卷批量处理 | [问题清单](baxia-paper-processing-issues-20261031.md)、[确认方案](baxia-ab-e-repair-proposal-20261031.md)、[程序交付](baxia-ab-e-implementation-20261031.md)、[527 道原因核查](baxia-527-cause-review-20261031.md)、[误拦与结果简化](baxia-guard-and-results-20261031.md)、[分析入库规则与实施交接](analysis-intake-20261031/README.md) | A/B/E、两类误拦和难度报错已修复；结果按完成、完成·待归类、需处理展示，前置技能不列为入库必补缺项。真实两题答案已按前次授权修正，其余正式题目数据保持原样。细项知识点必出、每步技能结论、A/B 两步分析、一次定向修复、截边界、渠道暂停、诊断前置回退及界面费用上限已实现。两份 40 题[真实对比已执行](analysis-intake-20261031/real-model-comparison-20261031.md)，当时 B 上下文过大未通过；现已完成候选共享、紧凑格式和预算检查，单独授权的 [8 题 B 真实复验](analysis-intake-20261031/b-context-fix-20261031.md)通过，实际 1 次请求；之后[完整 40 题复验](analysis-intake-20261031/real-model-comparison-after-b-fix-20261031.md)已执行，新 B 第三批被本地预算拦截，24 题未发送，整体仍未通过。426 题补关联与 32 题修复、技能词表及跨学期移动、考试路径拆分仍待另行授权，均未执行 |
| 试卷提取与导入样本 | [提取评估](paper-extraction-evaluation-20261024.md)、[提取验证](paper-extraction-implementation-20261024.md)、[月考复验](monthly-flow-reverification-20261024.md) | 保留格式样本和验证边界；当前导入流程见阅卷文档 |
| 推荐算法与向量实验 | [方法调查](training-recommendation-performance-options-20261004.md)、[向量实验](vector-similarity-experiment-20261001.md) | 尚未接入的候选方法；不代表默认推荐已使用向量模型 |
| 性能剩余空间 | [首次刷新口径](backend-first-refresh-performance-investigation-20261003.md)、[学期重复计算调查](semester-mastery-s4-investigation-20261025.md)、[增量更新取舍](incremental-updates-3-5-20261025.md) | 按相同输入复测；区分已实施规则、旧测量和未实施选项 |
| 性能研究背景 | [提速调研](training-speed-research-20261018.md)、[候选方案](backend-next-performance-plan-20261018.md)、[热点试验](training-two-hotspots-evaluation-20261010.md) | 历史建议与撤回试验供比较；不作为当前实现说明或性能承诺 |
| 学情内存与原卷空间 | [归档与内存设计](learning-memory-and-answer-page-archive-20261029.md)、[空间调查](settings-space-investigation-20261011.md)、[备份清理依据](older-backup-inventory-20261011.md) | 包含只读测量与尚未实施的复核后压缩方案；当前保留、备份与清理规则见存储策略 |
| 原型与视觉取舍 | [组卷](assembly-workbench-prototype-20261012/README.md)、[已有成绩导入](existing-exam-import-prototype-20261022/README.md)、[中考统一版](entrance-profile-unified-20261026/README.md)、[错因分析](cause-analysis-redesign-prototype-20261027/README.md)、[题库待处理与 AI 入口](question-bank-todo-redesign-20261029/README.md)、[出训练重设计](training-page-redesign-prototype-20261028/README.md)、[界面选型](ui-visual-directions-20261027.md) | 使用合成或示例数据，不接真实业务；正式界面以样式文档和当前代码为准 |
| 已放弃的分数段页面 | [原型结论](knowledge-band-prototype-20261027/README.md) | 不做正式版；训练页的分数范围筛选已覆盖对应选人需求 |

## 历史记录

已由正式实现取代的后端交接、分段验收、任务中心、知识与训练合并、按标签筛选和便携交付实施记录不再作为当前入口。原内容保留在 Git 历史中；其他调查对旧测量的引用已指向固定历史版本，不把原始结论替换成今天的实现。

查旧文件可使用 `git log --all -- <原文件路径>`。词表、公开来源和仍需比较的匿名测量保留原文；当前功能与未完成事项分别只在权威文档和上方待办入口维护。
