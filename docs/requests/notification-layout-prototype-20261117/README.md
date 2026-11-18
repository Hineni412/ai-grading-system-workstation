# 通知样式原型

打开 [通知样式原型](index.html) 即可查看。左侧选场景，底部切换现状和三种备选。左右方向键也可切换样式。通知里的操作可模拟，右上角可重置当前场景。原型使用合成学生、题目、考试和备份记录，无需启动系统。

## 逐处比较

| 典型场景 | 现状 | 本场景推荐 |
| --- | --- | --- |
| 学情后台计算 | 学期范围与筛选之间的蓝灰全宽条 | 学期范围旁的状态标签。展开看刷新说明 |
| 班级组卷考试依据读取失败 | 配题区先显示蓝灰全宽条，然后还出现无合适题目说明。重试入口在上方范围栏 | 在候选题区就地提示并提供重试。读取成功且候选题为零时显示无题说明 |
| 班级组卷加入试卷篮 | 候选题列表上方的蓝灰全宽条 | 在该题的操作处显示已加入，试卷篮同步显示题数。按内容宽方案展示右下角的短提示 |
| 训练回收判定待确认 | 判定点台账正文顶部的提醒条 | 把原因放到受影响的台账视图内，确认入口留在本份答卷标题旁 |
| 题库移出题目后可恢复 | 题库工作区顶部的警告条带恢复动作 | 把“立即恢复”放到题目列表标题旁，在恢复前持续显示 |
| 试卷篮部分题不可用 | 试卷篮抽屉内的警告条 | 在相应题目上显示原因，底部入口可去整理与出卷 |
| 考试配置文件格式不支持 | 上传表单底部的错误条 | 错误紧跟所选文件，重新选择后可在原处继续 |
| 扫描批改新增答卷待预检 | 预检汇总上方的全宽警告条带重新预检动作 | 按内容取宽的短卡，注明重新预检保留原匹配决定，预检入口持续显示 |
| 模板划区草稿保存失败 | 画布上方的全宽错误条带保存动作 | 草稿状态旁的短卡，注明画框仍在本页、需要保留当前页面，重试入口持续显示 |
| 成绩中心试卷评价人数较少 | 试卷评价正文上方的全宽警告条 | “参考人数”旁的短提示，区分度等指标仅供参考的说明持续可见 |
| 导入成绩完成 | 导入面板顶部的成功条及下方两个查看入口 | 在完成区保留人数、评分项数和查看入口 |
| 数据与备份提交结果未知 | 备份操作下方的全宽错误条带刷新状态动作 | 按内容取宽的短卡，刷新状态和避免重复提交的说明持续可见 |

「现状全宽条」记录选型前的位置和文案。正式页面已采用学情的状态标签和班级组卷的就地读取错误，规则见[界面样式](../../ui/STYLE.md#页面中的应用)。其余备选用于比较。原型里的重试、恢复、保存、重新预检、重新选择文件和刷新备份只演示界面变化。

## 现状的代码定位

两张截图使用同一个 [FeedbackBanner](../../../frontend/src/components/design-system/FeedbackBanner.vue) 组件。它随所在容器展开，配色由消息类型决定。配题区域的无题说明使用另一个 [StatePanel](../../../frontend/src/components/design-system/StatePanel.vue) 组件。

2026 年 11 月 17 日选型前静态检索，前端业务界面共 38 个 Vue 文件、107 处直接使用 `FeedbackBanner` 的模板位置。数量按模板标签计，一个位置可能按条件显示不同消息，也可能在列表里重复渲染。组件样例中的用法不计。

- **学情与出训练** [学情](../../../frontend/src/views/KnowledgeOverviewView.vue)、[学情范围栏](../../../frontend/src/components/knowledge-overview/OverviewScopeBar.vue)、[出训练](../../../frontend/src/views/TrainingRecommendationsView.vue)、[同质小组](../../../frontend/src/components/knowledge-training/TrainingGroupRecommendations.vue)、[个性化训练草稿](../../../frontend/src/components/training/PersonalizedRecommendationDraft.vue)。
- **题库与组卷** [题库](../../../frontend/src/views/QuestionBankView.vue)、[题目列表](../../../frontend/src/components/question-bank/QuestionLedger.vue)、[标签浏览](../../../frontend/src/components/question-bank/QuestionTagBrowser.vue)、[题目详情](../../../frontend/src/components/question-bank/QuestionAnnotationPanel.vue)、[试卷库](../../../frontend/src/components/question-bank/PaperLibrary.vue)、[导入任务](../../../frontend/src/components/question-bank/QuestionImportJobs.vue)、[题型候选](../../../frontend/src/components/question-bank/TaxonomyCandidateReview.vue)、[训练判定点](../../../frontend/src/components/question-bank/TrainingCriterionReview.vue)、[班级组卷](../../../frontend/src/components/question-assembly/AssemblyAssistantPanel.vue)、[试卷篮](../../../frontend/src/components/question-bank/QuestionBasketDrawer.vue)。
- **考试准备与批改** [当前考试切换](../../../frontend/src/components/shell/ExamContextSwitcher.vue)、[考试工作台](../../../frontend/src/views/WorkbenchView.vue)、[考试配置草稿](../../../frontend/src/components/config/SessionDraftPanel.vue)、[上传与拆题](../../../frontend/src/components/config/ConfigSourceUpload.vue)、[模板划区](../../../frontend/src/views/TemplateRegionView.vue)、[扫描批改](../../../frontend/src/views/ScanGradingView.vue)、[扫描预检](../../../frontend/src/components/scan-grading/ScanPreflightStage.vue)、[复核队列](../../../frontend/src/views/ReviewQueueView.vue)。
- **成绩与报告** [导入成绩](../../../frontend/src/views/ImportScoresView.vue)、[成绩中心](../../../frontend/src/views/ResultsCenterView.vue)、[试卷评价](../../../frontend/src/components/paper-review/PaperReviewPanel.vue)、[试卷分配工具](../../../frontend/src/components/results-center/PaperAssignmentTools.vue)、[个人报告](../../../frontend/src/components/results-center/PersonalReportReader.vue)。
- **训练回收** [扫描训练答卷](../../../frontend/src/components/training/TrainingScanBatchPanel.vue)、[判定点台账](../../../frontend/src/components/training/TrainingPointLedger.vue)。
- **设置与维护** [AI 服务](../../../frontend/src/views/ModelProfilesView.vue)、[AI 诊断](../../../frontend/src/components/settings/AiDiagnosticsPanel.vue)、[数据与备份](../../../frontend/src/components/settings/SettingsDataPanel.vue)、[空间清理](../../../frontend/src/components/settings/StorageCleanupDialog.vue)、[学生名册](../../../frontend/src/components/settings/SettingsStudentsPanel.vue)、[学生导入](../../../frontend/src/components/students/StudentImportDesk.vue)、[学生详情](../../../frontend/src/components/students/StudentInspector.vue)、[考试记录](../../../frontend/src/components/sessions/SessionManager.vue)。

短提示已有可参考的正式用法。[复核结果提示](../../../frontend/src/components/review/ReviewFeedbackToast.vue) 显示在页面角落，其中成功提示约 4 秒后关闭。原型的试卷篮短提示可手动关闭，方便比较。
