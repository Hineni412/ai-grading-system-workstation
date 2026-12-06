# 商业 AI 批改产品怎样复核

调查日期为 2026-12-05。以厂商公开的操作手册、产品说明和发布资料为准。重点比较纸笔数学的步骤给分，以及学生何时看到结果。

## 判断

**普通结果可以免逐条确认。学校纸笔考试仍适合查异常、抽看正常卷，并允许老师改分。** 有明确答案的题可以自动判分，有产品也会把手写数学的步骤分自动计入高校作业。和本项目更接近的正式纸笔考试案例里，有厂商让 AI 给分建议、老师确认，也有厂商支持按组或按异常处理。把“AI 自动判分”“老师核对部分答卷”“最后发布成绩”当成三个操作，才能比较具体做法。

## 产品公开流程

| 产品和场景 | AI 批完后谁来处理 |
| --- | --- |
| 腾讯云教育智能批改，K12 单元测验、月考及期中期末纸卷 | 识别手写理科解题步骤并分步批改。官网明确写明，阅卷大题由 AI 给出打分建议、老师复核确认。客观题可以自动判分。官网给出的是方案流程，逐条确认和批量确认的范围未说明。[腾讯云纸质试卷批改方案](https://cloud.tencent.com/product/iem) |
| 光大阅卷，学校网上阅卷 | 数学填空等按预设答案自动批改，支持按答案分组查看和改分。难以识别的答卷转老师批阅，调度后以教师分为准。老师完成其余主观题后生成成绩。手册还明确，设置了步骤给分的作文不能用自动分作终评。[AI 阅卷使用手册](https://zhxy.starlightedu.cn/xghelp/yjczsc/93.jhtml) |
| Turnitin Gradescope，固定版式纸卷和涂卡 | 部分题型由 AI 建议相似答案分组，老师核对分组后按评分标准给分。涂卡上传即自动判分，老师处理不确定的涂痕，批改完成后可发布成绩。[AI 答案分组](https://guides.gradescope.com/hc/en-us/articles/24838908062093-AI-assisted-grading-and-answer-groups) · [涂卡批改](https://guides.gradescope.com/hc/en-us/articles/22065675043341-Grading-a-Bubble-Sheet-Assignment) |
| Inspera Graide，高校主观题 | 从老师已有的给分和反馈中学习，每条 AI 建议都经人工核对后才会发给学生。高置信建议快速确认或修改，低置信建议仔细核对。原 Graide 也支持把手写数学照片转成可编辑的文本与公式。[AI 确认流程](https://inspera.com/generative-ai-vs-classification-ai-in-marking/) · [手写数学录入](https://www.graide.co.uk/blog/how-to-use-an-advanced-stem-editor-for-assessment) |
| Gradebird，纸笔考试解答题 | 多个 AI 判分一致时可自动暂存，老师可以批量批准。计入总分的解答题都须有经批准的分数，学生报告才可发布。[AI 一致时的处理](https://gradebird.ai/help/ai-configuration/) · [批阅](https://gradebird.ai/help/grading/) · [发布成绩报告](https://gradebird.ai/help/reports-and-exports/) |
| MathGPT.ai，高校数学课程作业 | 2026 年 7 月有限发布的功能可处理上传的手写解法和证明，按步骤给部分分，自动计入作业成绩。学生能即时看到反馈，也可以申请重评。厂商发布稿说明的是高校作业。[厂商发布稿](https://www.prnewswire.com/news-releases/mathgptai-automates-grading-for-handwritten-higher-education-math-assignments-302838255.html) · [学生手册](https://www.mathgpt.ai/support/students) |
| Panorama Class Companion，普通作业 | 教师可让学生逐题提交后看到分数、文字反馈或两者，也可设为作业关闭后显示或由教师发布。手册给出了按评分标准算分的自由作答示例。[学生操作手册](https://academy.panoramaed.com/articles/5484479275-how-to-complete-assignments-in-class-companion-for-students) |

正式考试也有按评分维度安排人工的做法。Pearson PTE Academic 是机考英语，所有答复都有机器评分，七种题型的内容维度由人工和 AI 双评。[PTE 评分说明](https://www.pearsonpte.com/help-center/general-faqs/pte-academic/) · [双评范围](https://www.pearsonpte.com/articles/pte-changes-2025-everything-you-need-to-know/)

## 科大讯飞智学网

- **正式考试有老师阅卷的实地案例。** 科大讯飞 2023 年发布的普洱市民族中学案例中，初二期末客观题扫完即批，其余主观题按任务分给老师。湖南师大附中 2026 年的智学网校内指引也说明了老师阅卷、提交问题卷、回评改分，以及按任务三评或仲裁。[普洱案例](https://edu.iflytek.com/about-us/news/regional-consultation/181.html) · [湖南师大附中操作指引](https://www.hnsdfz.org/zhxy1/szxyczsm/content_5796)
- **有数学智批改入口的公开记录。** 讯飞面向教师的产品页把数学填空列入智批改。智学网答题卡制作页的搜索快照列出数学专用智批改模式，帮助中心索引列出「智能批改边界(数学学科)」，本次未能打开细则。智学网正式考试数学解答题的启用条件、可免核的结果和确认方式尚未核实。[讯飞教师产品页](https://edu.iflytek.com/customer/teacher) · [智学网答题卡制作](https://www.zhixue.com/freshanswersheet/2700/views/outer/index.html?isTemplate=true&method=create) · [智学网帮助中心](https://help.zhixue.com/help/)
- **星火智能批阅机已展示数学作业分步骤批改。** 讯飞 2025 年的发布案例里，机器扫描中学数学作业，定位失分步骤，反馈错因和订正建议，打印时保留原卷笔迹。智学网教师 App 和网页端可以查看星火批阅机的作业报告。公开说明的联动范围是作业批阅和报告查看。[分步骤批改发布案例](https://edu.iflytek.com/about-us/news/company-news/2541) · [作业批阅与报告流程](https://edu.iflytek.com/about-us/news/special-column/1577)

## 本项目的取舍

- **日常练习**可以先采用自动反馈，老师能改分，学生能指出争议。**正式考试**沿用高置信且无冲突的正常项免逐条确认，集中处理看不清、步骤或分数有冲突、缺评分的答卷，并保留抽查和改分入口。现在已经有待处理、分档抽查和教师最终分优先这几项能力。[本项目评分和复核规则](../product/GRADING.md#复核)
- 再削减抽查前，从系统判为正常的未确认答卷中按题型和得分段随机抽取，老师看原卷和本场评分标准独立判分，再看有多少份改分、差多少分，以及同一小问是否反复出现同一种误判。现有 Excel 的“AI与人工分对比”只收教师打过分或确认过的题，无法估计正常项里有多少误判漏过了提醒。[本项目 Excel 口径](../product/GRADING.md#成绩与导出)
