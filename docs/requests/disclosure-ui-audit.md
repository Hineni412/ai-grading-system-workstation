# 全站折叠入口排查

题库「处理结果」的「统计与分类说明」已删除。去重题总数和三类题数直接显示，待归类题的具体理由可在原题对照中查看，新增分类的门槛在整理确认前显示。

按正式网页的页面入口检查 Vue 模板，目前可到达 75 处原生折叠区。按源码位置计数，列表中重复出现的同一个控件计一次。排查也覆盖自行绘制箭头或由脚本开合的按钮，以及教师下载的网页报告。

## 已调整的入口

| 位置 | 当前做法 | 依据 |
|---|---|---|
| 成绩中心 → 试卷评价 | 得分率、区分度、预估难度和替换依据在相关标题或列名旁通过问号查看。完整判定规则在对应维度详情中。班级适用范围和小样本提醒直接显示。 | [试卷评价](../../frontend/src/components/paper-review/PaperReviewPanel.vue#L47)、[替换依据](../../frontend/src/components/paper-review/PaperCoverage.vue#L50) |
| 导入已有成绩 → 答题卡（可选） | 直接显示「添加答题卡」、已上传张数与失败状态。 | [答题卡入口](../../frontend/src/views/ImportScoresView.vue#L832) |
| 题库 → 中考考情 → 三年趋势分析 | 图标题旁的问号说明缺失值与年度均值。「查看逐题难度」在图下展开按年份排列的数据表。 | [趋势难度曲线](../../frontend/src/components/question-bank/EntranceTrendDifficulty.vue#L43) |
| 题库 → 处理结果 → 原题对照 | 一条简短的理由直接显示在对应项目下。多条或较长的理由通过「查看完整理由」展开。 | [原题对照](../../frontend/src/components/question-bank/ClassificationReserveComparison.vue#L127) |
| 知识与训练 → 出训练 | 「选题细则」和「题目来源」使用同级展开行，在同一设置区内滚动。收起时能看到解答题上限和已选来源。 | [出卷设置](../../frontend/src/components/knowledge-training/PaperSettingsPanel.vue#L164) |
| 训练回收 → 判定点台账 | 快捷键常显在标题旁。已记录的模型请求次数和异常放到判定状态或恢复、重试操作旁。模型用量可通过问号查看。 | [训练回收台账](../../frontend/src/components/training/TrainingPointLedger.vue#L111) |
| 题库 → 处理结果 → 找回分类整理任务 | 弹出面板分组显示待找回的确认和已找到的原任务。打开原任务会显示已保存返回的接收状态。 | [任务入口](../../frontend/src/components/question-bank/QuestionBankTodo.vue#L321)、[原任务弹窗](../../frontend/src/components/question-bank/ClassificationReserveDialog.vue#L249) |
| 知识与训练 → 出卷草稿 → 调整原因 | 原因输入框在当前学生的题目列表上方，滚动时保持可见。锁定、解锁、替换和排除时保存当前原因，清空时使用输入框显示的默认原因。 | [个人草稿](../../frontend/src/components/training/PersonalizedRecommendationDraft.vue#L1033) |

## 仍值得改的入口

| 位置与入口 | 去留与建议 | 依据 |
|---|---|---|
| 题库 → 按标签 → 常涉及的知识点 | 保留。它显示当前主题型实际关联的知识点及题数。入口贴近主题型，展开用「知识点／关联题数」两列，标题旁写明当前主题型总题数。 | [标签筛选](../../frontend/src/components/question-bank/QuestionTagBrowser.vue#L270) |

## 其余原生折叠区

| 页面 | 现有入口与建议 | 依据 |
|---|---|---|
| 工作台 | 「查看步骤」保留。考试完成后仍能回到配置、批改等步骤。将手写三角换成共用展开按钮，继续在未完成时直接显示步骤。 | [当前考试](../../frontend/src/components/workbench/WorkbenchCurrentExam.vue#L43) |
| 考试配置 · 分析结果 | 「已返回的判定点」和章内题型整理结果保留。分别在错误题和整理批次下按小问、章节显示，收起时保留题数和问题。 | [失败题对照](../../frontend/src/components/config/ConfigAnalysisFailureReview.vue#L250)、[章节题型结果](../../frontend/src/components/config/ConfigGenerationPanel.vue#L946) |
| 考试配置 · 评分依据 | 「N 项请核对」保留。数量与是否影响保存放在标题行，展开按题号排列并能定位到问题。 | [评分依据表](../../frontend/src/components/config/RubricEditorTable.vue#L756) |
| 导入已有成绩 · 成绩表 | 「查看原表前几行」「已手动处理，可撤销」「无有效成绩，查看名单」保留。原表是核对表头的依据。校正和无有效成绩收起时保留总数，展开用表格清楚列出行号、班级、学生与操作。无有效成绩的处理方式放在人数旁。 | [表头映射](../../frontend/src/components/config/ScoreSheetMapping.vue#L32)、[导入校正](../../frontend/src/views/ImportScoresView.vue#L735) |
| 导入已有成绩 · 答题卡 | 保留「添加答题卡」及「N 个文件上传失败」。添加方式用现有选择控件呈现，失败折叠区只列文件与原因，重试或重新添加入口在失败数旁。 | [答题卡上传](../../frontend/src/components/config/ImportAnswerCards.vue#L256) |
| 题库 · 章节考情 | 保留题型或关键步骤定义。将独立的小三角改为名称旁带可读名称的问号，较长定义在当前详情内分成定义、纳入、排除。 | [章节典型题](../../frontend/src/components/question-bank/ChapterExamSection.vue#L306) |
| 题库 · 中考考情与参照 | 「相近题」「持续要求」「依据与边界」「三年完整对照」和参照角标的三种展开状态都保留。短结论留在原处，展开按年份或任务分组。参照角标可统一为「查看参照」一行，详情分列原卷题位、难度与对应理由。 | [相近题](../../frontend/src/components/question-bank/EntranceQuestionDetail.vue#L180)、[趋势报告](../../frontend/src/components/question-bank/EntranceTrendReport.vue#L131)、[参照角标](../../frontend/src/components/question-bank/ExamReferenceBadge.vue#L69) |
| 题库 · 按标签、按试卷 | 「解答任务」「来源」「更多」和「更多筛选」都保留，其中有实际筛选项。让收起态显示已选条件数或具体来源，把「更多」写成「更多筛选」，展开沿用现有筛选控件。 | [解答任务筛选](../../frontend/src/components/question-bank/EssayTaskFilter.vue#L105)、[按标签筛选](../../frontend/src/components/question-bank/QuestionTagBrowser.vue#L295)、[按试卷筛选](../../frontend/src/components/question-bank/PaperLibrary.vue#L1054) |
| 题库 · 题卡与题目详情 | 「题目更多操作」「另有 N 道相同题」「逐问解答任务」保留。更多操作用共用菜单，去掉相同题入口文字中额外写入的三角。相同题按原卷和题号列清单，解答任务按小问显示依据与待核对状态。 | [题卡](../../frontend/src/components/question-bank/QuestionCard.vue#L102)、[题目标注](../../frontend/src/components/question-bank/QuestionAnnotationPanel.vue#L628) |
| 题库 · 上传试卷任务 | 「查看任务记录」、章节整理结果、同题比对结果、「尚未恢复的原因」保留。任务状态与剩余失败题数可直接看到。展开分别按批次、章节或题号呈现，保留原任务的恢复入口。 | [入库任务](../../frontend/src/components/question-bank/QuestionImportJobs.vue#L399) |
| 题库 · 分类建议 | 「查看任务题目范围」、按原因归组的题目、「已发布的关键步骤」保留。先显示当前批次与数量，展开用定宽列显示原卷、题号和依据。两条治理操作「归并到已有规范词」「批准为新规范词」保留为不同的决定入口，影响题数与词表写入范围放在对应确认处。 | [任务范围](../../frontend/src/components/question-bank/ClassificationReserveDialog.vue#L225)、[归组题目](../../frontend/src/components/question-bank/PoolTypeDialog.vue#L252)、[已发布关键步骤](../../frontend/src/components/question-bank/SkillCandidateReview.vue#L245)、[分类审核](../../frontend/src/components/question-bank/TaxonomyCandidateReview.vue#L940) |
| 题库 · 资料审核 | 「查看原分析的整题并集」与「等价写法与反例」保留。整题并集作为逐点修订时的对照，按直接关联和支撑前置分组。等价写法和反例是可编辑规则，放在对应判定点下面。 | [解题证据](../../frontend/src/components/question-bank/SolutionEvidenceReview.vue#L167)、[训练判定点](../../frontend/src/components/question-bank/TrainingCriterionReview.vue#L411) |
| 班级组卷、整理与出卷 | 「更多」中实际是失分原题门槛，改为「失分原题门槛」并显示当前值。「更多操作」保留换题和移出，用共用菜单。「更多设置」「出卷设置」里有预览、排版、答案和选题参数，按实际用途命名，修改后的题数规则保留在收起态。 | [班级组卷筛选](../../frontend/src/components/question-assembly/AssemblyAssistantPanel.vue#L418)、[卷内操作](../../frontend/src/components/question-assembly/AssemblyPaperSheet.vue#L323)、[编辑与出卷设置](../../frontend/src/components/question-bank/AssemblyEditorWorkspace.vue#L235) |
| 成绩中心 · 试卷评价 | 「另有 N 个低频题型」保留。收起态只写「查看其余 N 个题型」，本卷最低频次跟在旁边，展开沿用现有题型列表的对齐方式。 | [高频题型覆盖](../../frontend/src/components/paper-review/PaperCoverage.vue#L70) |
| 成绩中心 · 错因分析 | 两种场景的「原题与评分依据」保留，统一一个名称和对照位置。长题干、配图和评分依据在现有抽屉的内容区滚动。 | [错因详情抽屉](../../frontend/src/components/results-center/CauseDetailDrawer.vue#L460) |
| 成绩中心 · 试题诊断 | 旧错因归组、典型错法、按错误类别的人数、「错因待明确」和「未归为错因的批语」保留。组头显示题号与人数，具体作答和批语在当前组或现有的作答详情中阅读，少用内层折叠。 | [试题诊断](../../frontend/src/components/results-center/ClassAnalysisPanel.vue#L1046) |
| 成绩中心 · 成绩明细与答卷认领 | 「判定要点／评分要点」与「原批改结果」保留。分别放在小问和待认领答卷下，题号、得分和是否教师确认容易扫读，长原文按需查看。 | [学生成绩](../../frontend/src/components/results-center/StudentPaperPanel.vue#L854)、[答卷认领](../../frontend/src/components/results-center/PaperAssignmentTools.vue#L361) |
| 复核 | 「查看本次模型原候选」、判定点层级、「扣分例外」、两级「AI 依据」和「快捷键」都保留。默认露出当前题与步骤的状态、得分和待处理项。长证据在对应步骤内阅读，快捷键按现有按键表显示。 | [导入成绩诊断](../../frontend/src/components/review/ImportDiagnosisWorkspace.vue#L156)、[逐点评分依据](../../frontend/src/components/review/ReviewAnswerPanel.vue#L301)、[复核评分](../../frontend/src/components/review/ReviewScoringInspector.vue#L564)、[快捷键](../../frontend/src/components/review/ReviewShortcutGuide.vue#L8) |
| 学情 · 学习范围 | 「尚未考查的 N 章」「往届内容」保留，按章和项目成列表。往届项的统计范围直接写在数量旁。 | [知识范围](../../frontend/src/views/KnowledgeOverviewView.vue#L371) |
| 知识与训练 · 错题本 | 「不安排重做的原因」「缺少题库原题」「未生成学生」保留。摘要分别写清题数、小问数或学生数，展开按学生和原卷分组，显示原因。 | [错题本导出结果](../../frontend/src/components/knowledge-training/WrongQuestionBookExport.vue#L49) |
| 知识与训练 · 出卷草稿 | 「训练设置」保留，收起时显示当前范围。未覆盖目标、缺题详情保留，摘要分别写明题量上限和题库无合适题这样的具体原因。「推荐依据与来源」保留，按目标、原卷、作答证据分行，优先复用已有原题预览。「其他导出与重新出卷」保留，动作沿用可见菜单或现有导出区。 | [草稿设置和选题证据](../../frontend/src/components/training/PersonalizedRecommendationDraft.vue#L999)、[其他导出](../../frontend/src/components/training/PersonalizedRecommendationDraft.vue#L1084) |
| 训练列表与训练回收 | 历史训练卷组、逐点判定的「更多操作」、训练前后变化、「其他相关变化」和「更正」保留。卷组与变化组显示数量和结果，更多操作用共用菜单。撤回证据的影响在确认处显示。 | [历史训练卷](../../frontend/src/components/training/TrainingPaperList.vue#L97)、[判定点操作](../../frontend/src/components/training/TrainingPointLedger.vue#L139)、[训练反馈](../../frontend/src/components/training/TrainingFeedbackSheet.vue#L64) |
| 设置 → AI 与数据 | 「高级」保留，这里能调整请求速度、重试和超时。用更具体的「请求速度与重试」作为标题，字段纵向对齐，当前运行异常显示在操作处。 | [模型设置](../../frontend/src/views/ModelProfilesView.vue) |

## 同类按钮

| 用途 | 建议 | 依据 |
|---|---|---|
| 标题旁的统计口径 | 章节出卷率、成绩总览班级对比、题库标签覆盖已使用就近的问号。保留可影响解读的统计范围、分母和缺失数据含义。只解释当前指标的短说明可沿用这种排法。 | [章节出卷率](../../frontend/src/components/question-bank/ChapterExamOverview.vue#L286)、[班级对比](../../frontend/src/components/results-center/ResultsOverviewPanel.vue#L985)、[题库标签覆盖](../../frontend/src/views/QuestionBankView.vue#L291) |
| 设置中的「记录范围」、空间目录 | 都保留。「记录范围」已有浮层，可以把当前条数上限写在记录汇总旁，日志内容与排除范围放入原浮层。空间目录需要查看组成明细，用「名称／占用／操作」稳定对齐，展开在对应分类下。 | [调用记录](../../frontend/src/components/settings/AiDiagnosticsPanel.vue)、[空间目录](../../frontend/src/components/settings/StorageSpacePanel.vue#L96) |
| 数据行展开 | 试卷评价的逐题表、错因主题、失分分档、学生卡点和题库考情详情继续保留。收起态要看到对象与数量，展开要能回到对应行。可统一共用箭头、键盘聚焦和点击范围，避免文字中另画一个三角。 | [逐题表](../../frontend/src/components/paper-review/PaperTable.vue#L77)、[错因主题](../../frontend/src/components/results-center/CauseAnalysisPanel.vue#L197)、[失分分档](../../frontend/src/components/results-center/ClassAnalysisPanel.vue#L1187)、[学生卡点](../../frontend/src/components/students/StudentStuckChainDialog.vue#L202)、[题库考情](../../frontend/src/components/question-bank/QuestionInsights.vue#L107) |
| 余项、目录和选项 | 长名单、余下标签、历史记录、章节树、试卷文件夹、更多学期、讲评素材和试卷篮都承担导航或实际操作。保留可见的对象与数量，原位展开使用共用交互，打开抽屉或菜单使用对应的按钮。 | [多余标签](../../frontend/src/components/question-bank/QuestionTagBar.vue#L125)、[章节树](../../frontend/src/components/question-bank/QuestionChapterTree.vue#L76)、[试卷文件夹](../../frontend/src/components/question-bank/PaperLibrary.vue#L1152)、[讲评编排](../../frontend/src/components/results-center/ReviewLessonWorkspace.vue#L93)、[试卷篮](../../frontend/src/views/QuestionBankView.vue) |
| 材料对照与手工校正 | 配置时的原卷图片与待发材料对照、导入时的表格校正、训练回收的学生范围「调整」都是实际操作。按对象命名，打开后把相应材料和操作放在同一处。 | [材料对照](../../frontend/src/components/config/QuestionBlockReview.vue#L630)、[成绩表校正](../../frontend/src/views/ImportScoresView.vue#L679)、[训练回收范围](../../frontend/src/components/training/TrainingReturnStart.vue#L26) |

个人报告和个人学情肖像的独立网页还有 5 处原生折叠模板，包括完整解法、分析依据、逐题题面、全部失分题详解和全对项目。它们适用于先读摘要、再逐题查证的阅读方式。建议保持原有阅读顺序，长报告内容按题号或小问排版，标题注明题数或项目数。若修改导出页，需分别核对屏幕和打印阅读。 [分析报告](../../backend/reporting/analysis_report_exporter.py#L1619)、[学情肖像](../../backend/reporting/personal_portrait.py#L360)

另有 6 处折叠模板在入口引用链中未连到正式页面，分别是旧同质小组推荐的 4 处、「历次版本」和「查看逐条判定点」。 [旧同质小组](../../frontend/src/components/knowledge-training/TrainingGroupRecommendations.vue#L359)、[知识标准摘要](../../frontend/src/components/question-bank/QuestionBankStandardSummary.vue#L79)、[旧关键步骤整理](../../frontend/src/components/question-bank/SkillCandidateRunDialog.vue#L279)
