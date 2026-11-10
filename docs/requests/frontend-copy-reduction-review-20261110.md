---
title: 前端说明文字精简建议
subtitle: 2026 年 11 月 10 日 · Impeccable distill 与 clarify 检查
file: frontend-copy-review
lang: zh
template: doc
theme: paper
---

## A 建议先改哪里

优先处理教研提升、出训练和题库处理结果。
保留现有视觉风格，集中处理重复说明与常驻长段解释。

本次列出 13 项建议：删除 4 项、精简 4 项、按需展开 5 项。
同一位置的多句文案合为一项。
以下 13 项为已确认的文案调整范围。
当前界面说明方式见[界面样式](../ui/STYLE.md)。

## B 按需展开 5 项

| 编号与位置 | 当前情况 | 建议 | 核对依据 |
| --- | --- | --- | --- |
| 01 教研提升首屏 | “基础题得分率低于 40%……”等原因，同时出现在问题摘要与六项检查卡片中。 | 摘要保留原因和题号；卡片显示简短指标。完整解释放入现有维度详情。 | 页面与[源码](../../frontend/src/components/paper-review/PaperHero.vue#L32) |
| 02 教研提升的表格与页尾 | 常驻说明包括加权得分率、区分度算法、小问关联及 `part-n` 回退规则。 | 合并到“计算口径”折叠区。当前考试、参考学生范围，以及切换班级后哪些指标仍按全场计算，继续直接显示。 | 页面与[表格源码](../../frontend/src/components/paper-review/PaperTable.vue#L88)、[页尾源码](../../frontend/src/views/TeachingResearchView.vue#L86) |
| 03 高频题型覆盖 | 模块开头集中解释同名额、难度 ±1、考前掌握差 10 个百分点和缺数据时的规则。 | 正文保留“同小节、同名额比较，逐条显示替换理由”。完整阈值放入“替换依据”。缺考前数据时只比较频次的提示仍随具体建议显示。 | 页面与[源码](../../frontend/src/components/paper-review/PaperCoverage.vue#L50) |
| 04 答卷预检的图像增强选项 | 选项名、灰度处理、底纹、浅线、透印和后续批次影响连续占用多行。 | 选项名改为“图像增强（可选）”。常驻提示保留“清晰扫描件建议关闭；浅线可能变弱。原卷保留，本批后续处理沿用此选择”。处理原理和完整适用情况按需展开。 | [源码分支](../../frontend/src/components/scan-grading/ScanPreflightStage.vue#L147) |
| 05 错题本的精简选项 | 勾选后，完整解释学情筛选、代表题、小问裁切、综合题材料和完整导出的关系。 | 常驻保留“跳过已学会、明显过难的小问，同类任务保留代表题”。裁切、材料保留与完整导出规则放入该选项的帮助说明。 | [源码分支](../../frontend/src/components/knowledge-training/WrongQuestionBookExport.vue#L33) |

01 能减少首屏重复。02 和 03 能减少整页阅读量。
长规则适合折叠区；短概念适合现有问号帮助。

## C 可以删除 4 项

| 编号与位置 | 当前文字 | 建议及理由 | 核对依据 |
| --- | --- | --- | --- |
| 06 新建导入成绩考试的表单 | “填写本次考试的名称、教学学期和日期。” | 删除。下方三个字段已经分别标明名称、教学学期和日期。材料格式与可选材料的说明保留。 | [源码分支](../../frontend/src/components/config/SessionDraftPanel.vue#L137) |
| 07 学生作答证据的反复卡点空状态 | “暂无反复卡点（需同一步骤在至少 2 道小问独立失分）” | 改为“暂无反复卡点”。卡片标题旁已经说明同一条件和本学期范围。 | [源码分支](../../frontend/src/components/students/StudentKeyStepRepeatsCard.vue#L91) |
| 08 训练草稿的学生试卷列表 | “已生成的试卷可分别查看和下载” | 删除。下方已有文件状态与下载按钮；公式需要打印前核对的提示保留。 | [源码分支](../../frontend/src/components/training/PersonalizedRecommendationDraft.vue#L918) |
| 09 教研提升的全部班级视图 | “回看已批改试卷，评价命题效果” | 删除。当前标签“试卷评价”已经说明用途。选择单班后显示的统计范围提醒继续保留。 | 页面与[源码](../../frontend/src/views/TeachingResearchView.vue#L64) |

## D 可以精简 4 项

| 编号与位置 | 当前文字或情况 | 建议文案 | 核对依据 |
| --- | --- | --- | --- |
| 10 出训练的错题本范围 | “勾满全册时收全部错题，包含未归属章节的原题；部分勾选时只收所选范围。” | “全册：全部错题（含未归属章节）；部分章节：仅所选范围。”保留这一范围差异。 | 页面与[源码](../../frontend/src/components/knowledge-training/KnowledgeRangeList.vue#L119) |
| 11 出训练的错题本用途 | “汇集所选考试的错题，每人一份，答案解析在末尾；多人下载按班级分文件夹。” | “每人一份，答案解析附后；多人下载按班级分文件夹。”标题和考试选择已经交代错题来源。 | 页面与[源码](../../frontend/src/components/knowledge-training/PaperSettingsPanel.vue#L45) |
| 12 题库完成待归类 | 分类储备为 0 时，仍显示整段“分析已有结果……这不算失败……”及空状态解释。 | 有储备时保留“已分析，待匹配分类；无需重复打标”。没有储备时只显示空状态。新分类的证据门槛放入现有“统计与分类说明”。 | 页面与[源码](../../frontend/src/components/question-bank/QuestionBankTodo.vue#L211) |
| 13 成绩中心的错因分析 | “按涉及人数排序 · 点主题展开具体表现，点题号或学生在侧边栏查看详情。” | 常驻只留“按涉及人数排序”。主题行已有展开箭头，题号也已做成按钮。查看方法可并入现有帮助。 | 页面与[源码](../../frontend/src/components/results-center/CauseAnalysisPanel.vue#L145) |

## E 保留哪些信息

影响教师操作决定的文字继续放在相关操作附近。

| 信息 | 直接保留的内容 | 现有位置 |
| --- | --- | --- |
| 费用与教师最终分 | 是否调用 AI、请求估算、后续自动整理另计费用、教师最终分优先。 | [批改计划](../../frontend/src/components/scan-grading/ScanGradeStage.vue#L518) |
| 学情与统计范围 | 考试、学期、班级、证据来源、人数分母，以及数据不足状态。 | [学情口径](../../frontend/src/components/knowledge-overview/OverviewScopeBar.vue#L27) |
| 保存与恢复 | 保存失败后如何处理、冲突时当前内容是否保留、覆盖或删除的实际后果。 | [题框保存提示](../../frontend/src/views/TemplateRegionView.vue#L220) |
| 评分与作答依据 | 评分标准、判定点、学生原始作答和教师核对需要的具体条件。 | [本场赋分](../../frontend/src/components/config/ScoringEvidenceEditor.vue) |

页头已经以标题、范围和操作为主。
文件中心的长描述主要用于悬停提示。
这两处可以沿用当前方式。

题库“统计与分类说明”和出训练“选题细则”已有折叠入口。
训练草稿“推荐依据与来源”也已折叠。
短文案可复用 [AppHelpTooltip](../../frontend/src/components/design-system/AppHelpTooltip.vue)。
长说明可沿用现有折叠区和维度详情。

## F 验收范围与实施边界

验收使用默认桌面窗口，检查受影响页面、折叠区和帮助入口。
表内“源码分支”保留初次调查时的核对范围，原文用于定位修改对象。
费用、教师最终分、统计人数与分母、评分依据、保存和恢复规则保持原有含义。
本次调整不新增模型请求，不改变筛选、评分、选题、导出或保存逻辑。
