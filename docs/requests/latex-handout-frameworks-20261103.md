# 中文数学讲义的 LaTeX 框架调查

用途：为学生错题本、训练讲义和组卷 PDF 选择可复用的排版组件。
核查日期：2026-11-03 至 2026-11-04。本文记录调查、建议和本机实验。整套候选试卷文档类尚未接入；needspace 分页组件已在本机离线验证并接入现有 PDF 导出。Word 转 PDF 已按用户决定弃用，早期对照数据仅作性能记录。

## 建议

当前复用 **needspace 的分页组件**，解决标题、来源说明和正文分离的问题。若继续调整整套中文试卷样式，可评估 **exam-zh**；需要在 LaTeX 内管理题目与答案的配对时，再评估 **ctexart + xsim**。**exam + ctex** 作为通用备选。三套文档类均尚未在本项目完成兼容验证。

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

错题本成品 PDF 由 LaTeX 直接生成。下面保留两条路线的调查依据，Word 转 PDF 不再作为本次实施或备选方案。

- **LaTeX 直接生成 PDF**：可复用上述模板组件，但仍需转换现有题面、公式和配图。
- **先生成 Word，再本地转 PDF**：LibreOffice 官方支持 `--convert-to` 批量转换及 `writer_pdf_Export`；微软 Word 提供 `Document.ExportAsFixedFormat` 导出 PDF。这条路线可复用现有 Word 排版，但依赖本机实际可用的转换程序，不能仅凭接口存在声称已经兼容。[LibreOffice 启动与批量转换参数](https://help.libreoffice.org/latest/en-GB/text/shared/guide/start_parameters.html)、[PDF 导出参数](https://help.libreoffice.org/latest/en-GB/text/shared/guide/pdf_params.html)、[Word 官方导出接口](https://learn.microsoft.com/en-us/office/vba/api/word.document.exportasfixedformat)

路线对照使用相同学生、题目、题库当时已有答案及留白设置。记录端到端耗时、峰值内存、成功文件数和页数；Word 路线包含生成 Word 和转换 PDF。本次未安装转换程序，实验使用本机已有 WPS；该路线已弃用，未接入错题本格式选择。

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

这组早期实验使用恢复答案前的题库：从当时已有答案中提取的 470 段连续中文，在两条路线的最终 PDF 中全部保留；实际页面核对了文字或图片选项、公式、几何图、长答案与跨页。当时 78 道原题中有 20 道未保存配套原答案，页数与耗时不能直接用于补齐答案后的比较。双文件导入专项后来恢复了这 20 道题的原答案文字与 9 张配图；旧归档没有保留的原生公式结构仍为线性文本。原资料自身写“略”的地方按原文保留。

本机实验中，WPS 页数较少，但耗时和文件体积更大。用户已决定弃用 Word 转 PDF，继续采用 LaTeX。分页组件与候选模板的性能需用同等输入另行测量。

## 建议的验收范围

后续若评估整套文档类，应在隔离数据中验证：短选项与长选项均用文字排布；带图选择题、公式和数据表完整；计算小问与答案相配；几何大题保留上下文；原始详细解答全部保留；每名学生的答案在本人文件末尾。分页组件的本次验证结果见下文，不代表整套文档类已经验收。

## 分页代码复用

针对标题或灰色来源说明单独留在一页、题目正文被推到下一页的问题，优先复用 **needspace** 的段前预留实现，不需要安装整套试卷文档类。CTAN 当前列出 1.3e（2025-03-13）；本次核对的官方仓库提交 `4ff0d665da005b8839bbd23707e8fdf185b54a9c` 中，`needspace/needspace.dtx` 标记为 **1.3f（2026-10-13）**。这里固定引用该提交，避免把开发分支与 CTAN 版本混用。[CTAN 条目](https://ctan.org/pkg/needspace)、[固定提交源码](https://github.com/LaTeX-Package-Repositories/herries-press/blob/4ff0d665da005b8839bbd23707e8fdf185b54a9c/needspace/needspace.dtx)

### 可以直接复用的实现

- `\needspace{长度}` 用伸缩胶和分页罚值预留近似高度，不捕获或排版正文。
- `\Needspace{长度}` 先处理上一段末尾间距并插入 `\penalty-100`，再比较 `\pagegoal-\pagetotal`。空间不足时才插入分页；非星号形式还按剩余空间设置页底填充。它与直接读取旧寄存器值后执行 `\newpage` 的顺序不同。
- 宏包使用普通 LaTeX2e 宏与 TeX 原语，不需要另找名为 `needspace.expl3` 的实现。接口只接收长度，不执行题干、图片或答案，所以不会仅为了测量高度而再次展开这些内容。

上述事实可直接在固定源码的两个公开宏及其内部实现中核对。其说明要求大写接口放在段落之间。代码只在水平模式分支检查 `\ifinner`，没有承诺在垂直盒内调用仍能正确处理整页分页。因此本项目包装层应在 inner mode 时跳过页面预留，避免测量盒内再次触发分页。

本机已用以下最小内容通过离线编译，并在实际错题本中调用该宏包。本机编译日志报告 **2010-09-12 v1.3d**，与上文调查的在线版本不同；本次未替换离线资源包：

```tex
\documentclass{article}
\usepackage{needspace}
\begin{document}
\Needspace{4\baselineskip}
TEST needspace
\end{document}
```

### 题目前缀与长题

只在灰色说明前预留几行仍可能不够：如果后面的手写整块保留逻辑再次强制移页，说明和章节标题仍会被留下。章节标题、来源说明与首题首段应作为同一个起始块处理；只保留起始部分，长题后续段落照常分页。图片、真正的数据表和完整解答仍由原内容与排版路径提供，不能靠裁掉正文消除空白页。

**exam-zh v0.3.8** 可复用的相关做法是普通列表自然排版，以及 `clubpenalty=10000`、`widowpenalty=10000`、`interlinepenalty=301`；题号与分值另起段时使用 `\par\nopagebreak`，避免只留下题号或分值。该版本没有用 needspace 或整题预先装箱来实现这些规则。固定版本对应提交为 `afffaeac068a2ba2b3bb39cc8c3878840f701ea0`。[题目组件源码](https://github.com/xkwxdyy/exam-zh/blob/afffaeac068a2ba2b3bb39cc8c3878840f701ea0/exam-zh-question.sty)

**xsim** 默认题目模板使用普通 `\subsection*` 标题，而不是整题测高。LaTeX 自带的 `\@afterheading` 保护的是标题后的首段；若首段恰好是灰色来源说明，这层保护不会自动延长到后续题干。因此不宜仅靠章节标题的默认行为解决本次问题。[xsim 默认模板源码](https://github.com/cgnieder/xsim/blob/master/code/xsim.sty)、[LaTeX 标题后处理源码](https://github.com/latex3/latex2e/blob/main/base/ltsect.dtx)

### 测量副作用与许可

装箱本身不是“只看高度”：正文在构造盒子时已经执行。若随后再次展开同一正文，计数、即时写入和资源处理就可能重复。反之，输出已经构造好的盒子不会重新展开原正文。应区分这两种写法，而不是把所有 `\setbox` 都当成执行了两次。[LaTeX 盒子命令源码](https://github.com/latex3/latex2e/blob/main/base/ltboxes.dtx)

needspace 的 README 允许按 **LPPL 1.3c 或后续版本**分发和修改；作者为 Donald Arseneau、Peter Wilson，现维护者为 LaTeX Project。本机仅通过 `\usepackage{needspace}` 调用已有宏包，不复制或改编其实现时，LPPL 第 1 条明确不限制运行，不需要因此把宏包源码复制进业务仓库。若以后另行分发宏包本体，应保留完整原包及其版权和许可说明；若复制改编代码，则需同时按第 6 条处理修改标识、说明和原始版本获取信息。[固定提交 README](https://github.com/LaTeX-Package-Repositories/herries-press/blob/4ff0d665da005b8839bbd23707e8fdf185b54a9c/needspace/README.md)、[LPPL 官方条款](https://www.latex-project.org/lppl/lppl-1-3c/)

## 实际导出包的分页问题

用户提供的原压缩包含 89 份 PDF、共 1,847 页。其中 70 份文件的 138 页只有章节标题或灰色说明，没有题干或题图；另有 9 份文件各有 1 页正文全空，仅页脚提示续答区。指定样例为 14 页，只有标题或说明的页面为第 3、5、13 页。这里区分错误分页与正常手写作答空间，不用页面墨迹占比直接判断空页。

实际复现表明，自写剩余高度判断遇到尚未处理的溢出页时，会再次强制换页；章节标题与灰色说明又在首段保护范围之外。现在复用 needspace，并把标题、说明和第一块正文一起传入保护区。没有数据表的短题按正文高度的 65% 判断能否整题保留，无图题与带图题使用相同规则；末段与全部作答空间按 85% 判断。超过阈值时自然分页，已有盒子之间保留合法分页位置，避免嵌套保护导致溢出。真正的数据表仍走原有长表流程。

原卷题号跨 Word 字符片段时，先使用现有富文本工具按完整前缀清理，再添加连续题号；公式与小问编号沿用原有处理。旧归档答案中的 Unicode 减号、点乘、省略号与三角形符号转用数学字形；没有原生公式结构的长算式允许在运算符后换行，避免缺字或超宽。完整原答案与配图继续使用已有读取流程，不用摘要替代。

## 补齐答案后的同等输入验证

2026-11-04 在隔离目录冻结同一批 91 名学生、5 次考试、78 道不同原题及完整答案。两次均为 89 份 PDF、2 人无符合范围的错题、0 人失败，共 2,787 个学生题目位。旧分页基线使用提交 `4ea939d3` 的分页策略，并应用相同的文字字形修正和原题号清理，使比较只改变分页。统计至 ZIP 就绪，不含之后的像素核对。

| 指标 | 旧分页 | needspace 与题块保护 |
|---|---:|---:|
| 端到端耗时 | 174.472 秒 | 174.905 秒 |
| 页数合计 | 2,335 页 | 2,286 页 |
| 仅标题或灰色说明的页数 | 132 页，涉及 70 份文件 | 0 页 |
| 正文全空的续答页 | 9 页，涉及 9 份文件 | 0 页 |
| 指定样例页数 | 19 页 | 17 页 |
| 指定样例的孤立标题或说明页 | 3 页 | 0 页 |

本次整批耗时相当，不据此声称进一步提速。总页数减少 49 页，约 2.1%；短题整体保留也会增加正常承载正文的页面，不能把消除的异常页数当作净减少页数。原压缩包的 14 页样例缺少后来补回的答案，不能直接与当前 17 页比较排版效率。

内存补测使用同一组 16 人、16 份文件、482 个学生题目位。Python 导出进程峰值工作内存为 162.15 / 162.00 MiB，未见明显变化；此值在图文核对之前读取，不包含排版引擎子进程。整批核对使用图片像素摘要，消耗的核验内存不作为导出内存前后比较。实现代码为两个现有导出文件增加 52 行、删除 24 行，净增 28 行；旧的手写剩余页高判断已删除。

完整性检查覆盖全部 89 份：忽略连续题号、换行空白和页脚后，完整提取正文逐字一致；图片像素内容、尺寸及出现次数逐份一致。每份 PDF 的正文空页、孤立标题或说明页均为零；本机编译检查未报告缺字或内容溢出。人工查看指定样例全部 17 页及另外三份文件的选定页面，核对题图、选项、长答案和跨页。未逐页目视检查整批 2,286 页，也未进行纸面打印验收。历史答案中没有保存的原生公式结构未凭空恢复，仍以完整线性文本排版。
