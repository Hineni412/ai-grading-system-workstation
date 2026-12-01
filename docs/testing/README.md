# 当前测试与人工验收

自动测试使用合成数据和模型替身。贯通批改的流程测试只替换模型和 OCR 的返回，实际执行上传、扫描预检、批改计划、批处理和保存，不调用真实模型，不产生真实模型费用。测试保护分数与排名、保存与重新进入、恢复与回退、教师最终分锁、模型调用次数与费用以及数据边界。

## 选择验证范围

- 改变 Python 模块依赖后运行 `python tools/check_architecture.py`。CI 检查应用、集成及更新工具运行模块中，模块体直接声明的本仓库导入是否成环。用 `--dot top-level` 导出该图，或用 `--dot all` 加入条件分支、函数体和类型注解专用导入。箭头从调用模块指向导入目标。CI 同时检查题库模块的全部静态导入，发现直接依赖后台任务、HTTP 路由层或阅卷存储时失败。同一检查覆盖函数内导入。考试 Word 入口、Word 段落读取与图文归属模块、MinerU 解析器都不能反向导入批量导入器，批量导入器与考试分题模块不能互相导入，整卷文本、答案和可见文字从题库解析层读取。后台维护调度不能反向导入题库写服务。复核仓储不能反向依赖复核服务。学期诊断通过考试错因读取入口取结果，不直接依赖考试内部的学生数据组装模块。动态导入与实际调用时序需单独核对。

- 安装项目依赖后，同一命令在合成环境实际导入文件台账、空间维护调度和题库补齐预览，核对包初始化或按需导出是否提前加载后台任务、阅卷存储或 API。按场次汇总和实际处理任务时可以在函数内加载相应模块。同一合成进程还用仓内 PDF 样例和单独的参考答案完成考试分题，检查该入口能否独立于题库批量导入器运行。
- 调查跨文件重复时运行 `python tools/check_architecture.py --duplicate-functions`。输出同一批运行包中至少 32 个语法节点的相同函数体及行号，供核对真实调用与语义。
- 前端 `npm run lint` 同时检查应用 TypeScript 与 Vue 脚本之间的静态运行时导入环。在 `frontend/` 执行 `node scripts/check-import-graph.mjs --dot` 可导出依赖图。
- 文档和设置只检查内容、格式与引用，入口为 `tools/check_documentation.py`。仓库文件链接使用相对路径，不依赖本机盘符或目录。提交云端前，在仅含 Git 已跟踪文件的隔离副本中复查同一入口，避免本机临时文件掩盖失效引用；历史记录可以写临时脚本名，不能把它当作随源码分发的链接。
- 文案与布局检查相关页面和受影响操作，窗口尺寸按下文“界面验收范围”选择，不新增自动测试。
- 功能修复先重现原操作，再运行覆盖实际故障的现有用例。新增条件见 `AGENTS.md` 收尾一节。
- 评分、推荐和保存使用独立预期结果；保存后检查重新进入。
- 性能、缓存和内部重构使用相同输入比较输出。四个常用页面的耗时和内存用下文的性能入口测量，功能结果用现有测试核对。
- 通过相关检查后，只有新修改、失败或具体未解决问题才扩大范围。下面的入口按需要选择，不是逐级关卡。

模型替身不代表真实模型的判断质量。合成回归不代替真实旧机升级、完整安装包验收和纸面排版核对。数据库生成定义用 `tools/generate_schema_baseline.py --check` 核对。正式服务和真实数据操作按 `AGENTS.md` 授权。

## 界面验收范围

- 本项目面向桌面电脑。界面改动默认只在用户实际使用的桌面窗口检查受影响操作，不主动缩小窗口或增加尺寸矩阵。
- 逐页修改按[单页修改时怎么取舍](../ui/STYLE.md#单页修改时怎么取舍)验收。改前记下入口、操作和可见问题；改后在浏览器用相同窗口、同类内容重走该操作。按改动选择有代表性的内容，例如用长中文题干和公式查换行、遮挡，用一行成绩查表头和数值是否对齐，用键盘打开再关闭“更多操作”查焦点。交付时写明触发条件、预期、实测和未验证项。截图可展示布局，保存、切换和返回等行为以实际操作结果为准。
- 只有用户明确要求时，才验收窄屏、手机或平板；不默认切换手机视口、拍摄窄屏截图、检查响应式断点或开展移动端适配。
- 修改共享布局、长标题、弹窗、抽屉或宽表格，以及以后打包为 Windows 程序或部署为网页，都不自动增加窄屏验收。文档中的既有自适应布局说明不构成验收要求，也不因本规则删除现有样式。
- 用户报告特定桌面窗口尺寸或系统缩放下的故障时，只按该条件复现和验证，不延伸为其他尺寸的遍历检查。

## 测试数量约束

项目根目录的 `tools/run_test_suite.py --inventory` 检查所有现存测试文件，包含未跟踪的新文件。统计范围为 `tests/`、`frontend/src/`、`frontend/e2e/`、`frontend/demo/` 和 `components/`。临时副本、依赖和运行产物不计入源码测试。

统一入口限制测试文件不超过 19 个，测试函数不超过 95 个；`--inventory` 还收集全部后端测试，限制参数化展开后不超过 85 个用例。CI 执行完整数量检查，统一测试入口在运行前检查文件与函数数量；pytest 收集时也检查展开用例数量。`quick`、`full` 等分组不改变统计范围。

默认新增文件数为零。按业务流程复用现有文件，不按生产模块、页面或修复记录拆文件。需要补充检查时，先扩展已有输入或断言，再考虑同文件中的独立测试函数。提高总量上限需要用户明确授权，代理不能自行提高。

## 测试写什么

- 比较完整输出、保存后的数据或页面状态。预期值独立于被测实现。
- 同一行为只在一处测。上层完整流程已覆盖时，删除底层重复测试及专用准备代码。
- 参数只保留不同业务分支。独立故障保持独立用例，不塞进一条大循环。
- 缓存比较更新后的结果与重新计算的结果，不锁定内部键、命中次数或耗时。
- 调用次数仅在影响模型费用、重复提交或取消后是否发送时断言。
- 兼容输入只为实际仍存在的格式保留。实验工具默认不保留专用回归测试。
- 源码字符串、固定颜色像素、简单转发、阶段完成和内部实现不作为回归条件。
- 精简时实际删除废弃文件和断言；不用跳过、改名、排除收集或搬到测试副本降低数量。

### PDF 拆题样卷

[合成样卷的逐题预期](../../tests/fixtures/pdf_layout/expected.json)列出了四道数学题在原页上的归属。坐标以原页左上角为起点，单位为 PDF 点，每个区域依次写页码、左、上、右、下。区域的边缘可以落在空白中，分数线、分子、分母、几何图、选项和评分文字应完整归入对应题目。

| 可以打开的例子 | 核对内容 |
|---|---|
| [紧排试卷](../../tests/fixtures/pdf_layout/compact.pdf)、[横排答案](../../tests/fixtures/pdf_layout/row-key.pdf) | 第 1 题的分母 37 靠近第 2 题。第 2 题的答案 12/7 在横排中间。第 4 题的评分文字续到答案第 2 页。 |
| [跨页试卷](../../tests/fixtures/pdf_layout/continued.pdf)、[竖排答案](../../tests/fixtures/pdf_layout/vertical-key.pdf) | 同样四道题换页宽、留白和题号位置。第 3 题题干在前页，带边长标注的图在后页；第 4 题的 3 分靠近右页边。 |
| [双栏试卷](../../tests/fixtures/pdf_layout/columns.pdf) | 左栏第 3 题的图伸出题干文字右端；右栏从第 4 题开始。两题应各自收全。 |
| [末选项带分数的试卷](../../tests/fixtures/pdf_layout/last-option.pdf)、[共享答案表](../../tests/fixtures/pdf_layout/table-key.pdf) | D 选项中的 17/37 应完整保留。答案第 1、2 题共用一张表，两份裁图都应包含题号、37、12/7 和整个表框。 |
| [缺末页](../../tests/fixtures/pdf_layout/missing-last-page.pdf)、[卷面未印总数且漏题](../../tests/fixtures/pdf_layout/missing-without-count.pdf)、[两题之间有连线](../../tests/fixtures/pdf_layout/joined-questions.pdf)、[两行答案之间有连线](../../tests/fixtures/pdf_layout/joined-answers.pdf) | 分别检查印刷题数、试卷题号与答案题号以及原页分隔。有疑点时，分析请求返回原因和页码，进入付费队列的次数为零。 |

遇到新错例时，先按原页圈出每题应有的内容，保留最小的合成样卷和人工标注。把它加入上面的预期，用当前程序重现遗漏或混入，再改变页边距、行距、分页或分栏中的一个条件，检查同一内容的归属。修复后重新运行配置来源测试。测试逐题比对原页笔画，解码待发送的图片，最后从隔离题库重新打开题面和答案。新试卷没有人工标注时，仍需用拆题预览对照原页检查题面、配图、答案和分值。

单独运行这组检查：

~~~powershell
& .\runtime\python\python.exe tools/run_project_module.py pytest -q tests/test_api_config_editor.py::test_put_saves_once_preserves_source_and_rejects_stale_revision
~~~

## 自动测试入口

在项目根目录使用 PowerShell 7 运行：

```powershell
& .\runtime\python\python.exe tools\run_test_suite.py --inventory
& .\runtime\python\python.exe tools\run_test_suite.py quick
& .\runtime\python\python.exe tools\run_test_suite.py full
& .\runtime\python\python.exe tools\run_test_suite.py serial
& .\runtime\python\python.exe tools\run_test_suite.py release
& .\runtime\python\python.exe tools\run_test_suite.py review
& .\runtime\python\python.exe tools\run_test_suite.py browser
```

| 入口 | 当前内容 |
|---|---|
| `quick` | 配置保存、批改控制、复核评分、推荐采用、模型请求与报告保存，配合相关页面、题框编辑器及正常批改、失败补批、刷新重进三个真实浏览器场景 |
| `full` | 当前业务后端与隔离组、前端规范检查、全部单元测试、类型检查、独立目录构建及全部保留的真实 API 浏览器流程 |
| `serial` | Windows 文件与进程状态相关的批改流程和备份恢复检查 |
| `release` | `full` 加数据库版本、升级备份和失败回退检查；不代表完整历史升级或安装包验收 |
| `review` | 复核保存与最终分锁、页面草稿，配合配置到批改、改分、刷新、重新进入、冲突保护与成绩表下载的浏览器流程 |
| `browser` | 配置保存到批改、失败补批、运行中刷新重进、复核与导入诊断、题库保存与删除；可用 `--browser-files` 选择现有浏览器文件 |

前端规范检查沿用 `npm run lint`。[ESLint 配置](../../frontend/eslint.config.ts) 对页面中用 Tailwind 类覆盖共用按钮、下拉框样式或写死尺寸，以及基础组件中无法识别的 Tailwind 类名给出警告。

分组以 `tools/test_suite_manifest.py` 为准。后端按文件并行，默认最多 6 个进程，可用 `--workers` 指定；前端最多 4 个进程。`--durations` 默认显示 10 个慢用例，0 关闭明细。`--skip-frontend` 只适用于后端排查；`review` 不能跳过前端。

`quick` 和 `review` 复用完整用例。`release` 包含 `full`；数据库升级检查只在发布入口执行。`tools/smoke_check.py` 的后端检查委托给 `full --skip-frontend`，它还检查文档、静态编译和数据库副本初始化。普通测试命令的超时设为 900 秒；浏览器整轮设为 300 秒，外层命令设为 330 秒。

GitHub 的 [CI 工作流](../../.github/workflows/ci.yml) 在同一个 Windows 任务中安装依赖，检查 Python 未定义名称、测试数量、文档和仓库数据边界，再运行 `release`。真实批改与恢复、复核、题库浏览器流程均在该入口执行。仓库数据与密钥路径检查的合成回归位于 `tests/test_llm_gateway.py`。CI 不配置真实模型密钥。

Python 静态检查只启用 Ruff 的 `F821`，定位到使用未定义或未导入名称的行。安装 `requirements-test.txt` 后，可在项目根目录对受影响的文件运行同一规则。

```powershell
& .\runtime\python\python.exe -m ruff check --isolated --target-version py312 --select F821 backend/media/service.py
```

## 浏览器验收

浏览器入口通过 `tests/api_e2e/harness.py` 建立合成考试，用真实页面、API 和临时数据库保存分数，不拦截业务响应。复核场景的初始成绩也由正式批改流程生成。`session-config.spec.ts` 覆盖配置保存、上传 PDF、预检、批改、教师确认与下载，以及失败补批和运行中刷新重进。草稿冲突与晚响应的细分输入保留在现有前端单元测试中。

后端与前端使用独立动态端口，浏览器直接运行当前源码，不重建共享 `frontend/dist`。类型检查不写共享的增量编译文件。统一入口直接持有两个临时服务的进程句柄，运行结束后释放本轮服务；不用浏览器去查找并关闭服务进程树。截图、日志和追踪保存在本次新建的 `output/TEST-browser-*` 目录。

在 `frontend/` 目录运行其他保留入口：

| 操作 | 命令 | 环境 |
|---|---|---|
| 全部保留的浏览器流程 | `npm run e2e` | 委托统一入口的 `browser`，真实 API、合成数据、动态端口 |
| 题库标签查看、解答任务筛选、重新进入、整卷列表与删除 | `npm run e2e:question-bank` | 委托同一入口，只选择题库浏览器文件 |

浏览器需要已安装的 Playwright Chromium。`npm run demo:review-batch` 可单独启动演示服务；正式复核保存验收使用 `review`。

题库专项使用跨过分页边界的小规模合成试卷，不验证大题库的响应时间。布局尺寸、焦点顺序和缓存请求次数不属于保留的浏览器回归条件。

## 性能测量

使用 [页面性能入口](../../tools/run_performance.py) 测量工作台、成绩中心、考试配置和首次进入考试批改。需要 Windows、项目 Python、已安装的前端依赖和 Playwright Chromium。优化前后在同一台电脑上运行，使用相同参数，保留每次命令显示的报告路径。

```powershell
& .\runtime\python\python.exe -B tools\run_performance.py measure --label before
# 完成改动后在同一目录再次运行
& .\runtime\python\python.exe -B tools\run_performance.py measure --label after
# 将示例中的路径换成两次实际生成的 report.json
& .\runtime\python\python.exe -B tools\run_performance.py compare "<修改前报告路径>" "<修改后报告路径>"
```

默认每轮使用一场已有成绩的合成考试和一个新浏览器。工具在准备考试后启动新的测量服务，以当前源码在临时目录构建前端。先从新浏览器打开工作台，再从工作台进入考试批改，然后测量工作台、成绩中心和考试配置的重开与刷新。成绩中心和考试配置的首次进入也从工作台开始。启动、建卷和构建不计入页面等待。服务和浏览器轮次独立，操作系统的文件缓存可以延续。

| 指标 | 测量方式 |
|---|---|
| 内容就绪 | 从发出点击或导航指令开始，到页面可见的关键内容就绪并完成绘制。工作台看当前和最近考试，成绩中心看班级对比与题目得分率，考试配置看可展开的评分点，考试批改看复核摘要 |
| 请求稳定 | 记录内容就绪和本轮最后一个 API 请求结束中较晚的时间。任务通知长连接以收到响应头为连接就绪时间。连续 300 毫秒没有待完成请求后确认，观察窗口本身不计入耗时 |
| 内存 | 后端读取 Windows 工作集和私有内存。浏览器读取页面脚本的 JS 堆。两端约每 50 毫秒采样，记录每项操作的起始、峰值和结束。短暂峰值可能落在两次采样之间，JS 堆也不包含浏览器的全部内存 |
| 请求 | 使用浏览器网络计时，保留 API 的路径模板、状态、耗时和响应大小。任务通知长连接记录建立耗时，响应大小留空。取消时如缺少网络计时，用收到请求事件的时间估计 |

默认使用当前工作机的桌面视口 1432 × 683 CSS 像素和缩放系数 2，独立运行 3 轮。用 `--samples 1` 快速试跑。用 `--revisits 5` 观察同轮反复打开时的内存变化。实际桌面尺寸变化时，可用 `--viewport 1432x683 --device-scale 2` 指定前后两次的同一条件。

另开对话继续优化时，从 `output/performance/latest/report.md` 读取最近一次成功测量。需要原始数据时读同目录的 `report.json`。每次成功测量会覆盖这两个文件，并在独立目录保留一份，以便固定前后基线。比较命令核对测试条件，成功后更新 `output/performance/latest/comparison.md`。比较标题显示对应的两次测量标记。测量和比较各自更新，运行失败时沿用最近一次成功结果。

用 `--actions all --target-ms 500` 核对四页和已登记的按钮。报告按每项操作各次测量的请求稳定时间判定，所有样本都不超过 500 毫秒才算达标。JSON 记录样本规模、软件版本、Git 版本、未提交改动摘要和各轮数据。小幅差异应结合波动范围判断，性能比较独立于功能测试结果。

慢请求先看报告中的耗时排序。需要核对后端处理时间和数据库查询次数时，用同一入口另跑诊断。

```powershell
& .\runtime\python\python.exe -B tools\run_performance.py measure --label diagnose --samples 1 --diagnose
```

诊断复用应用已有的请求计数，仅统计接入计数的数据库连接。由于查询跟踪会增加耗时，比较时使用同一种模式。需要检查函数调用时，可用现有[后端采样脚本](../../tools/scale_experiment/profile.py)在隔离数据副本上重放对应请求。题库、学情和知识图查询等已有[合成数据接口基准](../../tools/benchmark_api_db.py)继续适用。

### 用真实考试测量

选择一场已有评分和复核摘要的扫描考试。在该场考试的批改页地址 `/sessions/<编号>/grading-run` 查看考试编号。等正在运行的任务结束后，在项目根目录运行：

```powershell
$examNumber = Read-Host '输入考试编号'
& .\runtime\python\python.exe -B tools\run_performance.py measure --real-session $examNumber --label real-before --actions all --target-ms 500
```

从隔离工作树启动时，测量前端、合成考试准备程序和两个测量服务都使用该工作树的源码。

真实模式从只读连接备份阅卷库和题库，复制页面所需的评分依据、答卷、报告、题库文件及已保存的展示资料到 `.test-runs/`。报告资料包含保存的错因、个人报告和旧版报告索引。采集、构建和准备副本都在页面计时之前完成。各轮从本次采集的同一份资料启动，使用独立端口和新的浏览器。测量服务只接收页面读取请求，数据库连接和文件写入限定在临时目录内。后台任务未注册，页面请求限定在本机测量地址。正式服务可以继续运行。

真实测量的报告保存考试规模、资料修订摘要和请求路径模板。学生姓名、答卷正文和请求参数留在临时副本及测量进程中，测量结束后清理。优化后用同一考试编号和参数再次运行，比较命令会核对资料修订摘要。

副本的数据库位置和标识会改变学情修订号。默认测量停用后台发布，训练概览按原公式现场计算。排查正常浏览时，在副本最终位置运行现有[学期学情发布任务](../../integration/semester_mastery_updates.py)，发布同一册，再确认概览读到当前修订的发布结果。重建副本后需重新发布。报告注明学情来源，两种口径分别做前后对比。本机磁盘缓存也可能影响首次读取。

### 测页内按钮

`--actions` 在四页测量之后增加指定的点击操作。每个操作在对应页面就绪后开始计时，以表内的目标内容作为完成条件。需要顺带测全部已配置的按钮时，用 `--actions all`。场次内容不足时，选择该场有对应入口的操作。例如“按关键步骤”需要有可汇总的关键步骤。每份报告记录配置页以可展开评分点为就绪条件。比较命令会区分以往等待编辑控件的报告，包含只测四页的运行。

| 参数 | 点击 | 完成条件 |
|---|---|---|
| `workbench-results` | 工作台最近考试的“看成绩” | 当前考试的成绩总览就绪 |
| `results-diagnosis` | 成绩中心“试题诊断” | 默认题的诊断和原题读取状态就绪 |
| `results-steps` | 试题诊断“按关键步骤” | 关键步骤列表出现 |
| `results-details` | 成绩中心“成绩明细” | 首行学生成绩出现 |
| `results-report` | 成绩中心“AI 整理” | 整理范围和用量预估读取完成 |
| `config-jump` | 滚到大纲底部后，最靠后的可点击题目 | 目标题标题滚到可见范围 |
| `config-expand` | 目标题的第一个评分点 | 所选评分点已展开，详情区显示该评分点 |
| `grading-question` | 考试批改的第一张题号卡 | 单题复核首份答卷的图片加载完成，或页面已明确提示原卷已清理；图片加载失败会使该次测量失败 |

```powershell
& .\runtime\python\python.exe -B tools\run_performance.py measure --real-session $examNumber --label real-diagnose --samples 1 --actions results-diagnosis config-expand grading-question --diagnose
```

维护人员可在 [浏览器测量脚本](../../frontend/scripts/measure-pages.mjs) 增加进入页面、点击和等待目标内容的步骤，并在[报告名称](../../tools/performance/page_report.py)登记该操作。耗时、内存、请求和比较共用现有采集方式。保存、改分或提交模型任务的流程用合成环境的相应测试验证。

## 隔离规则

主目录使用 `.\runtime\python\python.exe`。直接位于项目 `.test-runs/` 下的 worktree 可使用 `..\..\runtime\python\python.exe tools/run_test_suite.py browser`。在该 worktree 通过 npm 运行浏览器测试时，先在工作树根目录设置 `$env:AI_GRADING_REVIEW_PYTHON = (Resolve-Path ..\..\runtime\python\python.exe).Path`。

统一入口通过当前检出的 `tools/run_project_module.py` 启动 pytest、浏览器测试 API、成绩表校验与合成诊断准备。在 Git worktree 共用主目录的便携 Python 时，子进程仍从本次 worktree 导入源码。位于项目 `.test-runs/` 下的 worktree 将各次合成运行放在该目录内独立命名，缩短 Windows 临时文件路径。

- 统一入口移除模型密钥环境变量，把数据、配置、分类状态和运维状态指向本次 `.test-runs/` 临时目录。
- 直接运行 pytest 也隔离路径管理器和临时目录；显式 `--basetemp` 由调用者负责选择。
- 每个用例获得独立数据库副本，测试写入不进入基础库。业务文件可用清单中的当前结构基础库；历史版本、升级、恢复和真实 API 启动沿用生产初始化。
- `SERIAL_TEST_PATHS` 在并行组结束后运行；`PROCESS_ISOLATED_TEST_PATHS` 另用独立 pytest 进程。
- 用例结束释放数据库观察连接；运行结束清理本轮数据、基础库和日志，恢复原有环境。强制终止或文件占用时可能残留本轮临时目录。
- 隔离边界由 `tests/test_llm_gateway.py` 检查。修改测试分组后运行受影响的统一入口，确认用例全部收集并执行。

掌握度和训练卷只读维护实验不属于自动测试，用法见 [训练维护实验](../maintenance/training-experiments.md)。
