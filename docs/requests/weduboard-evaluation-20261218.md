# WeduBoard 与阅知的出题、题库和排版

**先做按关键步骤出变式，再做印前分页预览。题库沿用阅知，优先补上母题和变式之间的联系。** WeduBoard 最有用的地方，是让老师从正在看的题继续命题，随时修改、核对和选用。阅知已经知道学生在哪一步遇到困难，可以把这一步直接交给命题工具。

2026 年 12 月 18 日核对了 [WeduBoard 源码版本 7cdebf2](https://github.com/wy51ai/weduboard/tree/7cdebf2685fe8971cad4a403a05532166745bc2a)、[官网演示](https://weduboard.com/)和阅知当前工作区。下文区分现有实现和建议。未运行第三方程序、调用真实模型或试印，无法据此比较出题准确率、费用、速度和纸面清晰度。

## 三项功能怎么取舍

| 功能 | WeduBoard 做得好的地方 | 阅知建议 |
| --- | --- | --- |
| AI 生题 | [按知识点或多题命题](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/server/src/schemas.ts#L88-L112)，从一道题继续[换情境、逆向设问、分步拆解、改变难度](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/web/src/cards/branchPresets.ts#L18-L129)，可沿[题目树](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/web/src/cards/TreePanel.tsx)回看 | 优先做。让老师指定“必须练到哪一步”和“哪些条件可以改”。保留原题、草稿和每次采用的版本。 |
| 题库 | [原题优先，AI 补缺](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/web/src/bank/bankOps.ts#L175-L254)，也能[从文件夹导入、中断后继续和按批撤销](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/web/src/bank/BankFolderImport.tsx) | 借鉴补题入口和批量整理。沿用阅知已有教材范围、关键步骤、难度、考情和学生覆盖判断。 |
| 排版 | [题源、大纲、纸面联动](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/web/src/exam/Workspace.tsx)，能点题定位、调整分值和留白，提供[八种纸型与分栏组合](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/web/src/export/paperFormat.ts#L31-L43)，可成套导出学生卷、答题卡和教师卷 | 先做实际 PDF 分页预览和逐题留白，保留可修改的 Word。双栏和答题卡随后做，最后对接扫描阅卷。 |

## 一道题怎样变成针对性练习

[官网的演示题](https://weduboard.com/)从二次函数的配方、顶点和对称轴延伸到求与横轴的交点。如果本班的问题是配方时漏减常数，先看学生能不能独立完成这一步。以下为自拟示例。

| 练习 | 给学生的题 | 老师核对什么 |
| --- | --- | --- |
| 基础 | 补全 `x² − 6x + 5 = (x − 3)² + □` | 应填 `−4`。这一步单独检查常数补偿。 |
| 同难度 | 把 `y = x² + 8x + 11` 化为顶点式，写出顶点 | `y = (x + 4)² − 5`，顶点 `(−4, −5)`。把配方和读坐标分开判。 |
| 迁移 | `y = x² − 6x + m` 的最小值为 2，用配方法求 `m` | `m − 9 = 2`，所以 `m = 11`。要求写出配方过程，否则只看答案无法判断这一步。 |

第一题填对只能说明这次填空正确。要确认学生已经能独立配方，应看后两题中的完整过程。组卷时应优先看加入这道题能让多少**此前没被这张卷覆盖的学生**练到自己的薄弱步骤，避免三题全给同一批人。

## 哪些实现要改

1. **先解题，再比较答案。** WeduBoard 的[复核请求](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/server/src/harness/verifiers.ts#L123-L166)同时提供了参考答案和最多 600 个字符的解析。模型即使被要求先独立推导，仍能看到答案。[复核、修题和配图](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/server/src/harness/questionLoop.ts#L173-L283)还可能增加调用。建议先只发学生可见的题面与题图，取得独立解答后再比对。答案冲突、无法复核、缺必要条件都交给老师明确处理。修题前列出原因和新增请求数。
2. **保留数学符号。** 按[生成阶段的题干查重规则](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/server/src/harness/verifiers.ts#L68-L107)离线推演了三组自拟输入。给题干加上相同的完整中文描述后，`2(x+3)=10` 与 `2x+3=10` 会因去括号而相同，边长 `1.5` 与 `15` 也会因去小数点而相同。完全相同的短题 `解方程x+2=3` 又因不足 12 个字符跳过。此处只影响生成时的雷同判断，不能据此推断入库时会误删。阅知应分别提示原题重复、只换数、解法相近。
3. **把评分点和图一起核对。** 它的[解答题分值写在解析中](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/server/src/shared/subjects.ts#L44-L57)，[生成结果](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/server/src/schemas.ts#L247-L259)缺少阅知逐小问的结构化判定点。新题要单独核对可接受的解法、判定点和分值合计。值得借鉴的是[本机根据几何关系绘图和校验](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/docs/AI-FIGURES.md#L43-L57)，以及[复用母题图前核对条件](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/web/src/figures/FigureAttach.tsx#L315-L344)。改条件后重新核对图上标注。只在解法里用到的辅助线留给教师版。
4. **用实际导出文件做印前预览。** WeduBoard 的[预览](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/web/src/exam/PaperPane.tsx)和[导出](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/web/src/export/paperPdf.ts#L272-L386)共享排版逻辑，但 PDF 整页写成 JPEG，不能直接选取原始公式文字。[长题分页](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/web/src/export/paperLayout.ts#L40-L85)优先找空白行，找不到就切开。阅知可以继续用本机 LaTeX 生成 PDF，在预览中定位跨页题和图表。Word 由打开它的软件重新分页，不能承诺与 PDF 逐页相同。
5. **学生卷导出前核对草稿。** WeduBoard 的[未审题确认](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/web/src/exam/Workspace.tsx#L1037-L1065)只在导出内容包含教师卷时触发。建议阅知在学生卷和答题卡导出前也检查未审 AI 题、必要配图缺失、题号和分值不一致等问题，点提示直接回到对应题目。

## 阅知现在能复用什么

### 从失分步骤找题

[班级组卷](../product/KNOWLEDGE_AND_TRAINING.md#班级组卷)能按小问失分、关键步骤和难度配题，找不到直接匹配时会列出同一训练目标的参考题。快速起草也只选已有题。讲评里的[变式候选](../../backend/review_lessons/variants.py)按同主题型或同关键步骤从题库查找。[变式送入试卷篮](../../frontend/src/components/results-center/ReviewLessonWorkspace.vue)把已选题带到组卷页，不生成新题，也不新增题库记录。

### 把新题收进题库

题库[上传试卷](../../frontend/src/components/question-bank/QuestionImportJobs.vue)可多选 `.docx` 和 `.pdf`，每份最多 200 MB。[扫描件识别后仍需对照原卷](open-items.md#功能与资料)。已有的[导入查重](../product/KNOWLEDGE_AND_TRAINING.md#题库题型与组卷)会关联相同题，改过数字的变式保留核对。AI 能给缺答案的题[补答案和解析草稿](../../question_bank/services/answer_draft_service.py)。[命题训练方案](item-writing-implementation-20261012/README.md)曾提出作品单独保存、教师确认后入库，这项功能[尚未实现](open-items.md#功能与资料)。

### 保留现有排版和导出

[卷面预览](../../frontend/src/components/question-assembly/AssemblyPaperSheet.vue)能切换学生版和教师版，拖动题号调序。当时的整理与出卷页面能改标题、按题型归组或手动分节。讲义可导出 Word 或 PDF，是否附答案由单独的勾选项决定。导出记录还能恢复原卷，方便下次换题。PDF 导出时才[测量分页](../../question_bank/exporters/paper_pdf_exporter.py)。建议让老师在下载前看清实际分页，能逐题加减作答留白，尤其方便核对带图的解答题。

### 把练习和考情分开

[章节考情](../../question_bank/services/chapter_exam_profile.py)统计本册期中、期末卷，阶段练习不计入。[深圳中考参照](../../question_bank/services/exam_reference.py)取去重后年份明确、最近的三套星标深圳中考卷。导入时会[从文件名推断考试类型](../../question_bank/importers/batch_importer.py)，把 AI 练习误归为期末卷就可能影响章节考情。建议独立标记 AI 题来源，审核通过后可供组卷，默认不计入历年考频。

## 迁移顺序与验收建议

以下是建议范围，本次没有开发或迁移。

1. **先让一道原题能出新题。** 老师在题库点“出变式”，或在讲评中选中失分步骤。给出已有候选，同时允许老师直接指定要新编的题。带入已学范围、目标步骤和难度，由老师补充希望改动的条件。只提交必要的题目材料和匿名训练目标，先展示调用范围与费用。左侧看原题，右侧核对新题，突出改变的条件、答案、解析、分值和图。未采用的只留草稿，确认后保存为独立练习，可加入试卷篮。修改题面后重新核对，历史考试和母题保持原样。
2. **再让整张卷补得准。** WeduBoard 的[抽题算法](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/server/src/storage/repo.ts#L1875-L1968)从按条件筛出的最近 300 条记录中选参考题，年级和难度影响排序。阅知应在现有教学进度和适合难度筛选之后才计算缺口，分清“题库没有题”“题有了但没练到这一步”和“题目资料还不全”。例如需要 5 题，库里已有 4 题合适，就只提议生成 1 题。全部满足时不调用模型。失败后保留已有 4 题，不自动重发。
3. **最后打通印卷和收卷。** 先用 A4 单栏验证，再加 A3 双栏。用同一份含长公式、表格、几何图和跨页解答题的合成卷检查分页、题号与留白。学生卷和答题卡不能出现答案或解析图。借鉴[答题卡版式](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/web/src/export/answerSheetPdf.ts#L211-L252)，另存每题的页码和实际作答框，送入阅知的[样卷标定](../product/GRADING.md#样卷与答题区)供老师检查。重新排版后让旧框失效。印出来能写和扫描回来能准确定位，需要分别验收。

合成题和模型替身能验证流程、保存、失败恢复和导出。真实生题效果应另行授权后，用相同母题与相同模型做匿名对照，记录**老师无需改动就能用的比例、命中指定步骤的比例、答案或图形错误、每道可用题的费用和核对时间**。只增加生成数量无法证明教学价值。

## 是否要搬代码或题库

- 阅知用 [Vue 和 FastAPI](../../ARCHITECTURE.md)，WeduBoard 用 [React 和 Fastify](https://github.com/wy51ai/weduboard/tree/7cdebf2685fe8971cad4a403a05532166745bc2a)。优先在阅知现有页面独立实现，保留现有模型、费用、任务和题库管理。白板、投屏和桌面更新功能不纳入这次建议。
- 仓库的[示例题库](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/web/src/bank/seed.ts)只有 6 道示例，其中数学 2 道。若已有 WeduBoard 资料，[题库 JSON](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/web/src/bank/bankOps.ts#L440-L448)里的[图片引用](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/web/src/ai/types.ts#L147-L194)不等于图片文件。[完整备份](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/server/src/storage/backup.ts#L5-L34)包含图片数据和其他教学资料。将来确需搬题时，先在本机用合成副本核对题图、解析图、来源和查重结果，再单独授权读取或写入真实数据，保留备份和回退办法。
- 上游提供 [AGPL-3.0](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/LICENSE#L540-L550) 和[商业许可](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/COMMERCIAL-LICENSE.md)。如果直接改用其代码并通过网络提供修改版，须留意向远程交互用户提供相应源码的义务。若计划闭源集成并且不能遵守开源许可，应先向作者确认商业授权。本次只分析功能与行为，未引入上游代码。

## 补充实测 · 导入 Word 和 PDF

**借鉴文件夹整理和断点重试，保留阅知的整卷拆题、答案对应和数学内容处理。** 一份试卷导入后，老师首先要知道有没有少页、少题、错配答案或改变数学条件。文件处理完毕只能说明这次任务结束。

本节是前述静态调研之后另做的隔离试验。沿用同一版本，在 Windows 上运行 WeduBoard 的文件夹扫描、解析、导入调度和 SQLite 读写，用固定回执替代模型。阅知调用[题库导入入口](../../question_bank/importers/batch_importer.py)，关闭真实 OCR 和模型调用，写入独立测试库后重开检查。测试只用合成资料。可比较程序给 AI 的输入、分页和保存结果，无法比较真实 AI 的分题、补解或识图准确率。

### 试题有没有在导入时变样

| 合成样本 | WeduBoard | 阅知 |
| --- | --- | --- |
| 5 题 Word，自动编号、公式、表格、两张图、卷尾答案 | [送给 AI 的文字](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/server/src/bankImport/parsers/docx.ts#L226-L259)保留了嵌套分式、根号和公式内的平方，提取了两张图的编号。正文的自动题号丢失，表格变成逐行文字。绝对值符号变圆括号，普通文字设置的上标变成同行数字。 | 重开后 5 题都对应了答案，保留题号、绝对值、上标和表格行列，第 5 题关联两张图。参见 [Word 读取](../../question_bank/importers/docx_importer.py)。 |
| 60 题 Word，答案全部放在卷末 | [按约 4,200 字符分段](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/server/src/bankImport/parsers/text.ts#L87-L153)，本卷前 50 题在第一段，后 10 题和所有答案在第二段。[每段独立提交](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/server/src/bankImport/runner.ts#L549-L609)，第一段模型看不到原答案。 | 重开后 60 题都找到了对应答案，逐题核对两项预设数值均相符。 |
| 3 页中文文字 PDF，第 2 题横跨前两页，末页集中答案 | 本机备用解析得到 3 段乱码，仍按文字送出。即使正确提取文字，[每页也是单独提交](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/server/src/bankImport/runner.ts#L820-L927)，没有把跨页小问和末页答案放在一起。 | 重开后 3 题均对应了答案，第 2 题保留两问。 |
| 3 页纯扫描 PDF、3 页文字与扫描混排 PDF | 本机备用解析分别只安排 1 页、2 页。开启强制识图后数量仍相同。 | 只核对源文件都能读出 3 页。未运行 OCR，不能据此判断扫描内容识别效果。 |

- 公式差异会改变答案。当 x = 1 时，x − 3 的绝对值为 2，去掉绝对值后是 −2。不能指望后续 AI 总能还原丢失的条件。
- **PDF 页数结论有环境限制。** 本机有用于渲染的 pdftoppm，找不到用于提取文字的 pdftotext。该版本在 Windows 会退到[内置简易解析](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/server/src/bankImport/parsers/pdf.ts#L97-L230)，把找到的非空文字流当作页面，没有文字流时只返回一页。英文文字对照页可读。这个结果不能外推到装有 pdftotext 的电脑或 macOS。
- 另用一张带三角形的合成页面测试裁图。即便提供了合法且覆盖图形的矩形，Windows 仍得到 0 张图，题目标为需配图。该版本[批量裁图函数](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/server/src/bankImport/imageUtils.ts#L485-L496)在非 macOS 直接返回空结果。Word 内嵌图片走另一条路径。

### 批量导入有哪些经验

1. **值得学的断点重试。** 让长卷第二段失败，同批其余文件仍完成。关闭并重开测试库，重试只提交第二段，先前保存的第一段仍在。参见[提交进度与题目](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/server/src/storage/repo.ts#L2338-L2396)。阅知已有[失败重试和导入明细](../../frontend/src/components/question-bank/QuestionImportJobs.vue)，可以增加按页恢复，恢复后再按整卷题号核对答案。
2. **目录可以帮老师少填信息。** 它能[递归扫描并推断年级和标签](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/server/src/bankImport/scan.ts)，界面可[跳过历史文件、按文件预览和重试](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/web/src/bank/BankFolderImport.tsx#L937-L1128)。阅知可以让老师先看整批清单，只改推断错的册别和来源。目录名只供参考，避免直接发布成教材知识点。
3. **需要区分原答案和 AI 补解。** [该版本的整理提示](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/server/src/bankImport/aiArrange.ts#L95-L105)要求缺答案时求解，并记录答案来源。若答案在另一段，当前段容易被视为没有答案。阅知应先找整卷答案，再对确实缺答案的题单独提议补解，保留教师核对。
4. **谨慎处理撤销。** 测试替身给同一题干返回不同图和答案，默认[按题干与选项查重](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/server/src/storage/sqlite.ts#L489-L503)会跳过后一条。另在隔离库显式启用默认关闭的后端覆盖选项，覆盖后[撤销该批](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/server/src/storage/repo.ts#L2421-L2440)，重开后原记录未恢复。此项测试针对后端选项，不能推断正常界面会默认覆盖。建议沿用阅知的[冲突核对](../product/KNOWLEDGE_AND_TRAINING.md#题库题型与组卷)，只允许明确撤回本批新增且未被其他试卷使用的内容。

**建议先加一个整卷核对视图。** 每份卷常显原页数、已处理页数、题号范围、已对应原答案数和待核对数。点异常直接并排看原页与提取结果，能单独重识漏页。先核对完整性，再考虑自动补答案。
