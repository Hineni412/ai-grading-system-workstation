# 班级选择控件调查与统一建议

用途：保留统一前的调查与选型依据。调查日期：2026-11-09。班级控件统一已接入，当前交互以[样式文档](../ui/STYLE.md)为准；未分班的独立筛选契约尚未调整。下方现状与源码行号对应统一前的调查快照。

对照题库「按标签」与「班级组卷」可打开[桌面交互原型](tag-dimensions-prototype-20261118/index.html)。单选的「全部」是查看范围，多选的「全选」是批量勾选动作。组卷仅剩一个班时，该班保留选中，勾选另一个班后就能取消原来的班。原型用示例数据比较两处控件，也可切换三种标签维度样式。三种维度样式尚未接入正式页面。

## 建议

**单班或全部范围，统一使用共用班级筛选组件。常用的少量班级直接排成一行分段按钮。**

例如：`班级　[全部] [9班] [10班]`。同时只能选中一项，点一次就切换范围。

需要同时选择多个班级时，使用带勾选框的班级列表，并提供“全选”动作。成绩导入中的班级对应继续使用下拉框。

推荐统一三件事：同一种操作使用同一种外观；班名与排序一致；单选、多选、导入对应各自表达清楚。

## 已核实的实现位置

范围为当前 `frontend/src/` 的正式页面和组件。共定位到 12 处班级选择实现：9 处单班或全部范围、2 处多班选择、1 处成绩表对应。一个组件在多个视图复用或按工作表重复显示，只计一个实现位置。班级文字输入、学生搜索、学生归属匹配和只读班级说明不计入。

| 位置 | 当前控件 | 操作含义 | 源码依据 |
|---|---|---|---|
| 成绩中心 · 考情总览 | 自绘圆角按钮 | 全部或单班 | [ResultsOverviewPanel.vue](../../frontend/src/components/results-center/ResultsOverviewPanel.vue#L966) |
| 成绩中心 · 成绩明细 | 共用下拉框 | 全部或单班；另能表达未填写班级 | [ResultsCenterView.vue](../../frontend/src/views/ResultsCenterView.vue#L1043) |
| 成绩中心 · 试题诊断 | 共用下拉框 | 全部合并或单班 | [ClassAnalysisPanel.vue](../../frontend/src/components/results-center/ClassAnalysisPanel.vue#L671) |
| 成绩中心 · 错因分析 | 共用下拉框 | 全部或单班 | [CauseAnalysisPanel.vue](../../frontend/src/components/results-center/CauseAnalysisPanel.vue#L135) |
| 成绩中心 · 编排讲评 | 共用下拉框 | 切换全部或单班的讲评稿 | [ReviewLessonWorkspace.vue](../../frontend/src/components/results-center/ReviewLessonWorkspace.vue#L87) |
| 教研提升 · 试卷评价 | 自绘分段按钮 | 切换题卡与逐题表的得分率范围 | `TeachingResearchView.vue`（已并入成绩中心） |
| 学情 | 自绘横排按钮 | 全部学生或单班；学情子视图共用 | [OverviewScopeBar.vue](../../frontend/src/components/knowledge-overview/OverviewScopeBar.vue#L20) |
| 出训练 · 学生名单 | 自绘标签按钮 | 筛选全部或单班；学生勾选另行处理 | [StudentPicker.vue](../../frontend/src/components/knowledge-training/StudentPicker.vue#L121) |
| 设置 · 学生名单 | 共用分段样式 | 全部或单班 | [StudentRosterTable.vue](../../frontend/src/components/students/StudentRosterTable.vue#L68) |
| 班级组卷 | 自绘标签按钮 | 同时选多个班；至少保留一个班 | [AssemblyAssistantPanel.vue](../../frontend/src/components/question-assembly/AssemblyAssistantPanel.vue#L214)、[选择区](../../frontend/src/components/question-assembly/AssemblyAssistantPanel.vue#L271) |
| 导出个人报告 · 按班级 | TDesign 勾选框 | 同时选多个班 | [PersonalReportExportDialog.vue](../../frontend/src/components/results-center/PersonalReportExportDialog.vue#L78) |
| 导入成绩 · 工作表对应 | 共用下拉框 | 自动对应或指定一个班 | [ImportScoresView.vue](../../frontend/src/views/ImportScoresView.vue#L672) |

## 不一致在哪里

### 外观没有共用到同一层

9 处单选范围中，5 处直接显示按钮，4 处使用下拉框。5 处按钮分别使用页面自己的样式或共用分段样式。

目前可见的样式规则包括：考情总览的圆角标签、学情的浅色选中块、训练名单的 28px 标签、学生名单的共用分段、试卷评价的自绘分段。班级组卷又单独维护一套多选标签。

高度也有差异：训练名单固定 28px，考情总览与学生名单使用共用小号 32px，学情使用默认 36px。以上尺寸来自当前源码，不是现场测量。

依据：[总览样式](../../frontend/src/styles/results-center.css#L670)、[学情样式](../../frontend/src/styles/knowledge-overview.css#L30)、[训练样式](../../frontend/src/components/knowledge-training/StudentPicker.vue#L166)、[共用分段样式](../../frontend/src/styles/base.css#L216)、[评价样式](../../frontend/src/components/paper-review/paper-review.css#L21)、[组卷样式](../../frontend/src/styles/class-assembly.css#L7)。

### 相似外观承载了不同操作

训练名单的班级按钮是单选筛选。班级组卷的班级按钮允许多选。两处都用独立标签按钮表达选择，用户需要先试一次才容易确认能否同时选两个班。

训练名单还另有学生勾选。“切换到9班”和“勾选9班学生”是两个动作。统一班级控件时，需要保留筛选人数与已选人数的区别。

### 班名和范围文字不一致

同一类数字班名存在原值 `9`、`9班`、`9 班` 三种显示写法。“全部”也有“全部学生”“全部班级”“全部班级（合并）”几种写法。

这些文字有一部分来自页面语境。筛选组件可统一显示“班级：全部”，统计范围说明继续放在页面原有位置。

班名格式化目前分散在各页面。例如：[总览](../../frontend/src/components/results-center/results-overview.ts#L140)、[学生名单](../../frontend/src/components/students/StudentRosterTable.vue#L19)、[训练名单](../../frontend/src/components/knowledge-training/StudentPicker.vue#L69)、[错因分析](../../frontend/src/components/results-center/CauseAnalysisPanel.vue#L107)、[导入](../../frontend/src/views/ImportScoresView.vue#L346)。

## 三种统一方式的取舍

| 方式 | 少量班级切换 | 单选与多选表达 | 占用空间 | 复用成本 |
|---|---|---|---|---|
| 所有位置都用下拉框 | 通常先展开再选，班级藏在列表内 | 单选、多选需看展开状态 | 最省横向空间 | 直接复用 AppSelect，较低 |
| 所有位置都用一排按钮 | 班级常显，一次点击切换 | 需要额外区分单选与多选 | 班级多或名称长时占行 | 需处理多选和表格对应，较高 |
| 按操作统一：单选分段、多选勾选、对应下拉 | 常用的全部、9班、10班直接切换 | 控件外观说明能否多选 | 少量常显，大量收进下拉 | 复用现有基础控件，增加薄的班级筛选组件 |

推荐第三种。它适合教师在几个常用班级间反复查看的操作，也保留导出与组卷已有的多班能力。

## 建议采用的具体规则

- 单选范围使用“班级”常驻标签，选项为“全部、9班、10班”。同一时刻只高亮一项。
- 初始展示规则建议为：1–4 个班且一行能完整放下时使用分段；5 个及以上、长班名或工作表窄列使用共用下拉框。这个阈值是设计建议。
- 分段复用现有 `app-segmented`：小号 32px、14px 文字、共用 6px 外圆角。选中项沿用共用白底、加重文字，键盘焦点使用主题色轮廓。
- 多班选择使用现有 TDesign 勾选框。标题注明“班级（可多选）”；“全选”作为批量动作，按全选、部分选中、未选中显示状态。
- 班级组卷至少保留一个班。最后一个已选班应有明确的不可取消状态，替代当前点击后无变化的反馈。
- 纯数字班名显示为“9班”。已有非数字名称按原名显示。显示名称与保存值分别处理，原班级标识保持原值。
- 数字班级按数值顺序排列，如2班、9班、10班。“全部”排第一；当前入口已支持的“未分班”排最后。
- “全部”表示当前页面既有数据来源内不限制班级。考试、教学学期、成绩状态和其他筛选条件继续生效。
- 初始选择、返回恢复、切换后的读取和保存继续由页面处理。编排讲评切班前已有的保存动作继续生效。

“未分班”需要单独核对接口含义。成绩明细已区分全部范围与空班名；班级分析接口用空字符串表示合并全部，总览也沿用这个请求。相关依据为[明细选项](../../frontend/src/views/ResultsCenterView.vue#L1048)、[总览范围请求](../../frontend/src/components/results-center/ResultsOverviewPanel.vue#L164)和[班级分析接口](../../backend/api/routers/reports.py#L458)。

## 现有复用候选与实施边界

| 候选 | 可以复用什么 | 还缺什么 |
|---|---|---|
| 学生名单的共用分段 | 既有外观、尺寸与选中态 | 页面内模板未抽成共用班级组件 |
| AppSelect | 单选、多选下拉、主题、浮层与键盘确认 | 少量班级需要展开后才能看见 |
| TDesign 勾选框 | 多选语义与选中状态 | 班级名称与选项排序仍由各页面生成 |
| 各页自绘班级按钮 | 已有页面数据和变更处理 | 样式分散；单选与多选外观相似 |

现有[AppClassFilter](../../frontend/src/components/design-system/AppClassFilter.vue)已接入9处单选范围。它接收页面已经提供的班级选项，只负责显示和发出选择事件；不请求名单，不管理业务状态。

两处多班选择复用现有勾选框。导入对应复用 AppSelect。班名显示和数字排序由[class-label.ts](../../frontend/src/utils/class-label.ts)共用，避免每页再次定义。

首轮涉及成绩中心、教研提升、学情与训练、班级组卷和设置页。班级筛选跨这些模块重复出现，因此共用组件适合放在现有 `components/design-system/`，各模块保留自己的班级来源与操作处理。

单选入口共用组件，多选入口共用勾选外观。「题库 → 按标签」经学情范围栏复用了同一个单选组件，但侧栏的按钮规则仍把班名改为 13px、左右内边距改为 7px，共用分段分别为 14px 和 12px。[题库样式](../../frontend/src/styles/question-bank.css)、[共用分段样式](../../frontend/src/styles/base.css)

未分班筛选沿用原有接口含义。正式交互见[样式规则](../ui/STYLE.md)，班级组卷的多选边界见[产品规则](../product/KNOWLEDGE_AND_TRAINING.md#班级组卷)。

## 验证范围

调查阶段核对了正式前端源码、共用控件、页面样式、相关范围处理与项目样式规则。该阶段未改动业务代码或测试，未调用模型，未写入真实数据。

调查时本地8035服务未响应，浏览器连接也不可用。本次没有完成桌面窗口的现场视觉与点击验证。后续实施应在教师实际桌面窗口核对班级显示、切换结果、返回恢复、训练筛选与勾选区别，以及讲评稿切班保存。
