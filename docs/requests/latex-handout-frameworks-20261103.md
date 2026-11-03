# 中文数学讲义的 LaTeX 框架调查

用途：为学生错题本、训练讲义和组卷 PDF 选择可复用的排版组件。
核查日期：2026-11-03。本文是调查、建议和本机实验记录；候选模板尚未接入本项目，也未完成本机兼容性验证。两条 PDF 生成路线的实测见下文。

## 建议

优先评估 **exam-zh 的中文试卷样式和文字选项组件**。它与中小学数学讲义的版式最接近。需要在 LaTeX 内管理题目与答案的配对、按组打印答案时，再评估 **ctexart + xsim**。**exam + ctex** 作为通用、文档完整的备选。三者不需要同时采用。

本项目已有学生筛选、题序、原题与完整答案读取、逐生分页和班级 ZIP 流程。模板接入应复用这些能力，只替换需要改进的排版部分。当前 PDF 正文使用 `article`、`xeCJK` 等宏包，题干和答案由已有 Word 富文本解析器转入 LaTeX；入口为 [PDF 导出器](../../question_bank/exporters/paper_pdf_exporter.py) 和 [现有排版引擎封装](../../question_bank/personalized_papers/latex_render.py)。

## 按相同需求比较

| 候选 | 中文数学与选项 | 完整答案放末尾 | 小问、留白与图片 | 接入判断 |
|---|---|---|---|---|
| exam-zh | 为中文试卷设计；`choices` 会按选项宽度决定列数，适合普通文字选项 | `solution/show-solution=show-move` 保存完整 `solution` 内容，在文档结束时输出参考答案 | 有题目、解答题、填空和解答环境；隐藏解答时可配置留白；末尾答案模式仍需应用安排作答空间；公式与配图需由现有解析器提供 | 最接近所需外观；可单独评估选项组件，避免先替换整份文档类 |
| ctexart + xsim | CTeX 负责中文字体、标点与章节；xsim 负责题目、解答及模板；选项可另用 `tasks` 列表 | `\printallsolutions*` 按题目出现顺序打印已打印题目的完整解答；也可按集合打印 | 可定义题目属性、标签与样式，提供空白命令；原图与公式作为内容交给 LaTeX | 配对与集合能力强，但本系统已有选题和分组，不宜再建一份独立题库 |
| exam + ctex | exam 提供 `choices` 纵向列表和 `oneparchoices` 行内列表；中文支持需另配 CTeX | `\printanswers` 控制就地显示解答；末尾统一答案仍需应用组织或另配收集方式 | 原生支持题、小问、多级小问、空白与横线；解答可插入原图 | 通用备选，中文讲义样式需要较多配置 |

上表依据：[exam-zh 官方示例](https://github.com/xkwxdyy/exam-zh/blob/main/example-single.tex)、[选项组件源码](https://github.com/xkwxdyy/exam-zh/blob/main/exam-zh-choices.sty)、[解答组件源码](https://github.com/xkwxdyy/exam-zh/blob/main/exam-zh-question.sty)、[xsim 官方手册](https://ctan.math.washington.edu/tex-archive/macros/latex/contrib/xsim/xsim-manual.pdf)、[exam 官方手册](https://tug.ctan.org/macros/latex/contrib/exam/examdoc.pdf)、[CTeX 官方条目](https://ctan.org/pkg/ctex)。

`tasks` 是横向编号的分列列表组件，可用于文字选项或计算小题；它不是完整讲义模板，也不管理答案。[tasks 官方说明](https://ctan.org/pkg/tasks)

## 版本与维护状态

- **exam-zh**：官方 GitHub 最新发行版为 **v0.3.8，2026-08-21**；CTAN 当前列出 **0.3.6，2026-08-01**。仓库 README 仍保留“2024 年停止维护”的告示，但之后存在实际发行记录及排版修复。因此不能只凭旧告示断言项目当前无人维护；接入时应选定具体发行版，并复核版本差异。[GitHub 发行记录](https://github.com/xkwxdyy/exam-zh/releases)、[更新记录](https://github.com/xkwxdyy/exam-zh/blob/main/CHANGELOG.md)、[README](https://github.com/xkwxdyy/exam-zh#readme)、[CTAN 版本](https://ctan.org/pkg/exam-zh)
- **xsim**：CTAN 列出 **0.21，2022-02-12**；它是 exsheets 的正式后继包。官方手册包含题目与解答配对、集合、打印顺序和样式模板。较早的发行日期不能单独证明不适用，也不能当作持续维护的保证。[xsim 官方条目](https://ctan.org/pkg/xsim)
- **exam**：CTAN 列出 **2.704**，官方手册日期为 **2023-07-09**；文档覆盖多级小问、选项、作答空间与解答排版。[exam 官方条目](https://ctan.org/pkg/exam)、[手册](https://tug.ctan.org/macros/latex/contrib/exam/examdoc.pdf)

## 不能直接照搬的部分

**按学生分开答案。** exam-zh 的 `show-move` 在整个文档结束时输出答案。将全班学生合成一个文档再拆分时，若直接使用这个默认行为，答案会聚到整批文件末尾。需要沿用应用现有的逐生答案末尾流程，或为每名学生明确限定收集与打印范围。xsim 的集合可限定解答范围，但也需要保证学生间的题号和集合身份不混用。这是根据上述源码和手册作出的接入判断，尚未本机验证。

**完整答案属于内容来源。** 这些框架排版已有解答，不会自动恢复缺少的原答案，也不会自动把 Word 公式和题图转换成 LaTeX。系统仍需传入原题配套的完整答案、原图与公式，并核对题号关系。不能为了套模板，把完整解答替换成结果摘要。

**模板不等于提速承诺。** exam-zh 当前文档类要求 XeLaTeX，源码还检查 LaTeX 内核和 CTeX 版本。Tectonic 基于 XeTeX 和 TeX Live，因此方向上可以复用这类宏包，但本机离线资源、宏包版本、字体和附属文件写入仍需实测；不能仅凭引擎同源声称兼容。[exam-zh 文档类源码](https://github.com/xkwxdyy/exam-zh/blob/main/exam-zh.cls)、[Tectonic 官方说明](https://tectonic-typesetting.github.io/en-US/)

**KaTeX 的位置不同。** KaTeX API 把数学表达式渲染为网页元素或 HTML 字符串。若用它导出讲义，还需要浏览器打印与整页排版流程。它不是 exam-zh、xsim 或 exam 的 PDF 编译引擎，不能把网页公式渲染速度直接当作整批讲义导出速度。[KaTeX 官方 API](https://katex.org/docs/api.html)、[浏览器用法](https://katex.org/docs/browser.html)

## 成品 PDF 与中间转换路线

最终交付始终可以是 PDF；是否先生成 Word，是系统内部的实现选择，与是否采用 LaTeX 模板是两项选择。

- **LaTeX 直接生成 PDF**：可复用上述模板组件，但仍需转换现有题面、公式和配图。
- **先生成 Word，再本地转 PDF**：LibreOffice 官方支持 `--convert-to` 批量转换及 `writer_pdf_Export`；微软 Word 提供 `Document.ExportAsFixedFormat` 导出 PDF。这条路线可复用现有 Word 排版，但依赖本机实际可用的转换程序，不能仅凭接口存在声称已经兼容。[LibreOffice 启动与批量转换参数](https://help.libreoffice.org/latest/en-GB/text/shared/guide/start_parameters.html)、[PDF 导出参数](https://help.libreoffice.org/latest/en-GB/text/shared/guide/pdf_params.html)、[Word 官方导出接口](https://learn.microsoft.com/en-us/office/vba/api/word.document.exportasfixedformat)

两条路线应使用相同学生、题目、完整答案及留白设置。记录端到端耗时、峰值内存、成功文件数和页数；Word 路线的耗时必须包含生成 Word 和转换 PDF。还需检查选项、公式、几何图、完整解答与跨页。本次未安装转换程序，使用本机已有 WPS 及项目现有的批量转换能力；Word 转 PDF 仅作备选实验，未接入错题本格式选择。

## 本机同等输入的性能记录

实验日期：2026-11-03。统计范围为同一批 91 名学生、5 次考试、相同章节及留白设置。两条路线均生成 89 份文件、2 人无符合条件的错题、0 人失败，合计 2,787 个学生题目位、78 道不同原题。本机实验不调用真实模型；内容与真实数据库只读，副本在实验结束后清理，只保留匿名汇总。

| 路线 | 从开始生成到 ZIP 就绪 | PDF 页数合计 | PDF 原文件大小合计 | ZIP 大小 |
|---|---:|---:|---:|---:|
| LaTeX，首轮也写 PDF 且引擎自动重排 | 266.332 秒 | 1,847 页 | 未单独记录 | 未单独记录 |
| LaTeX，首轮只测版面、由应用控制重排 | 151.961 秒 | 1,847 页 | 80.62 MiB | 76.43 MiB |
| 先生成 Word，再由 WPS 批量转 PDF | 365.960 秒 | 1,601 页 | 160.69 MiB | 144.64 MiB |

WPS 路线分阶段耗时：Word 生成 53.010 秒、Office 会话启动及逐份转换 302.294 秒、PDF 打包 10.265 秒；端到端另含少量中间文件读写。复用同一个 WPS 会话，接口身份为 `kwps.Application`。这不是 Microsoft Word 或 LibreOffice 的速度测试，不能据此推断它们的表现。

LaTeX 调整后的端到端耗时减少约 43%。其中两轮引擎处理合计由 205.384 秒降至 93.307 秒，生成 LaTeX 正文约 50 秒，读取与选题约 1.8 秒。首轮只生成版面测量所需的 XDV 和位置记录，最后一轮才写 PDF；应用继续检查分页稳定、学生页界、缺字与溢出。

内存统计分开记录：同一组 16 名学生、16 份文件、482 个学生题目位的补测中，LaTeX 调整前后 Python 峰值工作内存为 222.86 / 222.69 MiB，没有明显变化；耗时为 52.441 / 34.012 秒。完整 91 人 WPS 实验的 Python 峰值为 293.25 MiB，新增 Office 转换进程各自的峰值工作内存之和为 344.64 MiB；该和不是同一时刻的总峰值。完整 LaTeX 基线的内存采集失败，不给出整批内存改善结论。

完整性核对：从题库已有答案中提取的 470 段连续中文，在两条路线的最终 PDF 中全部保留；实际页面已核对文字或图片选项、公式、几何图、长答案与跨页。此检查不能证明题库原答案本身齐全：78 道原题中有 20 道未保存配套原答案，需由双文件导入专项排查，不能用评分简答补作原答案。原资料自身写“略”的地方仍按原文保留。

基于本机此次结果，建议继续使用已修正的 LaTeX 路线；需要 Word 版式兼容时再考虑 WPS 转 PDF。WPS 页数较少，但耗时和文件体积更大。候选模板的接入不能直接沿用这些速度结论，仍需重新比较相同输入。

## 建议的验收范围

下一步仅建议先选定一套候选，在隔离数据中验证：短选项与长选项均用文字排布；带图选择题、公式和数据表完整；计算小问与答案相配；几何大题保留上下文；原始详细解答全部保留；每名学生的答案在本人文件末尾。通过后再以相同整批输入比较性能，决定是否正式替换当前排版部分。
