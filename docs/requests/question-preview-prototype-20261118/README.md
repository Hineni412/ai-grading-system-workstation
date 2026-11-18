# 题目预览的三种读法

本次用于比较桌面上的题目预览方式。打开[交互原型](index.html)，底部可切换三案，也可以按左右方向键。三案默认打开第一道题的答案，可切换候选题、返回题面、试着加入试卷篮。示例只保存在本页内存中。下方排查表记录选型前的界面。正式页面采用统一的宽屏答案弹窗，涵盖下列 13 个组件及两处评分参考入口。教师版的全卷答案按卷面题序通读，答案冲突可在同一弹窗对照两份来源。当前阅读方式见[界面样式](../../ui/STYLE.md#数据表与证据)。

也可以直接看桌面效果图。[A 侧栏伴读](preview-A.png) · [B 卡内切页](preview-B.png) · [C 双栏对照](preview-C.png)

| 方案 | 查看答案时 | 适合用在 | 取舍 |
|---|---|---|---|
| A 侧栏伴读 | 左边保留候选列表，右边跟随所选题；侧栏可以看完整题面、翻题、加入试卷篮 | 班级组卷、逐题评价等需要连续选题的列表 | 看答案时仍能扫到其他候选；预留右栏会减少题面的可用宽度 |
| B 卡内切页 | 点击卡内的“答案与解析”，在同一块区域替换题面。题号、加入按钮和下一张卡保持原位 | 已有单题抽屉、详情栏，以及希望留在原卡的场景 | 不增加一层窗口；长答案在卡内滚动，对照需要来回切页 |
| C 双栏对照 | 打开一扇大窗口，左边是完整题面，右边是答案。两栏可分别滚动，底部可翻题 | 带图解答题、多小问、需要同时核对题面和解法的典型题 | 读图时可一直保留原题；看候选名单要先关闭窗口 |

第一道是参照所给截图重绘的网格题。标出的坐标和解法按示例图计算。第二道的答案原文又抄了一遍题面。三案默认只呈现连续的解答，点“看含题面的原文”可在同一阅读区核对完整内容。第三道演示暂未录入答案。三案的数据相同。

截图对应的正式候选卡直接交给图文渲染器显示答案块或答案文本；仅靠代码不能断定截图这道题的答案里是否重复了完整题干。第二题的题干与解答边界在示例里预先标明。正式接入时，只在来源明确区分两者时提供“只看解答”；整页扫描图、无法可靠分开的图文按原样阅读。第一题按小问排版同样依赖已有材料，不从原文推测小问或生成答案。

原型聚焦当前配题区，班级筛选和“要补的点”列表简化为顶部的当前配题说明。A 正式接入时尤其需要在原页面保留这两处操作，并用实际剩余宽度检查左右阅读区。

## 项目排查

按当前 Vue 页面及组件的实际引用追踪，检索了按钮、可折叠区、表格行、题面渲染、答案字段和评分参考入口，另核对个人报告网页的生成与打开逻辑。下表按**直接承载题面或答案预览的 13 个组件**计数。一个组件从多个页面进入只计一次；同一比对窗口左右两栏也只计一次。评分依据阅读、报告及只展开题干的相邻交互另列。历史原型、测试演示和导出的纸面不计入组件数。

| 在哪里 | 选型前点开后看到什么 | 源码定位 |
|---|---|---|
| 1. 组卷工作台 → 班级组卷 → 候选题 | 同一个“展开”解除题干三行限制，并在按钮和“适合”说明之间插入答案。每张卡可独立展开，后面的候选随之下移 | [班级组卷候选卡](../../../frontend/src/components/question-assembly/AssemblyAssistantPanel.vue) |
| 2. 整理与出卷、题库及班级组卷的试卷篮 → 教师版 | 每题可从短答案进入“看解析”，或把折叠的图文展开。还有整卷“全部展开”。学生版无这个答案区 | [共用卷面](../../../frontend/src/components/question-assembly/AssemblyPaperSheet.vue) |
| 3. 题库 → 按标签、按试卷、章节题卡及待处理人工核对 | 题卡的“展开标注”进入标注区，里面再点“答案与解析”。缺少原卷独立答案时，有条件地显示判定资料的参考答案及来源说明 | [标注区](../../../frontend/src/components/question-bank/QuestionAnnotationPanel.vue)、[题卡](../../../frontend/src/components/question-bank/QuestionCard.vue)、[待处理](../../../frontend/src/components/question-bank/QuestionBankTodo.vue) |
| 4. 章节考情 → 典型题放大 | 已经在典型题窗口中，点“答案与解析”会在题图下追加答案；窗口还支持切难度档、翻题、加入试卷篮 | [典型题阅读窗口](../../../frontend/src/components/question-bank/ChapterExamTypicalViewer.vue) |
| 5. 中考参照 → 题目详情 | 当前参照原题或切换到的题库题，下方可展开答案，详情后续内容顺延 | [参照题详情](../../../frontend/src/components/question-bank/EntranceQuestionDetail.vue) |
| 6. 中考趋势 → 查看题目依据 | 在证据抽屉中先显示报告保存的引用，再显示题库当前原题。有答案时可继续向下展开 | [趋势依据抽屉](../../../frontend/src/components/question-bank/EntranceTrendEvidence.vue) |
| 7. 题库 → 标签治理 → 关联题目预览 | 在题目侧栏内，原题号、试卷和题面之后另有“展开答案与解析” | [治理中的题目预览](../../../frontend/src/components/question-bank/TaxonomyCandidateReview.vue) |
| 8. 出训练 → 推荐题或作答原题预览；题库导入任务 → 恢复待核对题目 | 共用一扇单题侧栏。题干常显，答案在其下方再展开 | [共用预览](../../../frontend/src/components/training/QuestionPreviewDialog.vue)、[推荐草稿](../../../frontend/src/components/training/PersonalizedRecommendationDraft.vue)、[导入任务](../../../frontend/src/components/question-bank/QuestionImportJobs.vue) |
| 9. 学生作答证据、学生卡点 → 题库原题 | 原题侧栏中，答案展开在题干和原卷预览之间 | [原题侧栏](../../../frontend/src/components/students/BankQuestionSheet.vue)、[作答证据](../../../frontend/src/views/StudentEvidenceView.vue)、[学生卡点](../../../frontend/src/components/students/StudentStuckChainDialog.vue) |
| 10. 考试配置 → 题目与答案核对 | 在答案区“展开”放开高度；旁边“查看完整答案”已能单独打开。答案图片还可拖动归位 | [题块核对](../../../frontend/src/components/config/QuestionBlockReview.vue) |
| 11. 考试配置 → 重复题比对 | 本卷、题库分别占一栏，各自在题面下展开答案；答案冲突时另有双方答案对照和选择操作 | [重复题比对](../../../frontend/src/components/config/DuplicateCompareDialog.vue) |
| 12. 训练回收 → 判定点台账 | 有答案图文块时，题干下面可以展开“参考答案”，会推开教师正在核对的判定点 | [训练判定点台账](../../../frontend/src/components/training/TrainingPointLedger.vue) |
| 13. 成绩中心 → 试卷评价 → 逐题评价 | 点具体题或小问的表格行，会在下一行插入题干、已有参考答案及统计；点整题分组行只开合小问 | [逐题评价表](../../../frontend/src/components/paper-review/PaperTable.vue) |

## 相近入口与复用取舍

- **评分依据也有行内展开。** 单题与连续复核、班级分析、错因抽屉和逐卷讲评等入口复用评分参考面板。其“参考解答与小问规则”包含给分所需上下文。成绩中心学生答卷另有逐题的“参考解答”，可含等价答案。错因抽屉还可以整体折叠题面与评分依据。可借用 B 的固定阅读区，保留给分要点、学生作答和教师操作各自的位置与含义。[评分参考面板](../../../frontend/src/components/review/ReviewAnswerPanel.vue)、[错因抽屉](../../../frontend/src/components/results-center/CauseDetailDrawer.vue)、[学生答卷](../../../frontend/src/components/results-center/StudentPaperPanel.vue)
- **个人报告已有独立逐题阅读。** 屏幕上点题号会打开可翻题的浮层，打开时会显示题目、作答和解法，关闭时还原页面滚动位置。生成模板虽含“看题目、作答和解法”的按钮，逐题浮层隐藏了它。打印附录另有详解排版。[个人报告生成与阅读](../../../backend/reporting/analysis_report_exporter.py)
- **只展开题干或其他候选。** 班级组卷的“展开原题／题干”“相似题 · 查看”、学情总览典型题的“展开全文”都可能增加页面高度；这些操作本身不显示答案。题库的“展开标注”还承载标注编辑。它们与候选卡的“展开答案”需要分别处理。[班级组卷](../../../frontend/src/components/question-assembly/AssemblyAssistantPanel.vue)、[学情总览](../../../frontend/src/views/KnowledgeOverviewView.vue)、[题库题卡](../../../frontend/src/components/question-bank/QuestionCard.vue)
- **可以直接沿用的部分。** 题库已有图文渲染、公式、配图放大和纯文字回退。单题侧栏已有加载、错误、重试、关闭等状态，典型题窗口已有翻题操作。若选择 A，可复用题目正文与侧栏样式；现有模态侧栏会挡住背景操作，连续挑题需要页面内可交互的右栏。B 可放进现有侧栏。C 可复用已有对话框和图文渲染。试卷篮已占有自己的侧栏，采用 A 时需给打开试卷篮留出位置。[题目图文](../../../frontend/src/components/question-bank/QuestionContentRenderer.vue)、[单题侧栏](../../../frontend/src/components/training/QuestionPreviewDialog.vue)、[典型题窗口](../../../frontend/src/components/question-bank/ChapterExamTypicalViewer.vue)、[试卷篮](../../../frontend/src/components/question-bank/QuestionBasketDrawer.vue)
