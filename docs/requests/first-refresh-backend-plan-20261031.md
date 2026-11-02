---
title: 首次完整刷新：最终观察与后续方案
subtitle: 2026-11-01 · 首刷走查已完成，性能未全部达到半秒目标
template: doc
theme: paper
lang: zh
---

本轮已完成每入口一次的首次完整刷新走查。
首页、成绩、标签分页和班级组卷仍有明显等待。
这次报告给出当前结果、证据和可选后续方案。
不需要用户现在处理数据，也不自动继续改代码。

## A 半秒目标是否合理，以及先改哪里

我的判断：常用翻页、筛选和切换以半秒为目标，合理。
所有页面首次完整刷新都必须少于半秒，不适合作为统一硬门槛。
应先减少反复发生的等待，再解决超过1秒的主要入口。
不能为少数页面省十几毫秒，投入与收益不相称的改造。

以下是建议，尚未修改原0.5秒验收目标。
本轮只作评估，没有重新启动优化或协调原五个窗口。

### 建议怎样保留速度要求

| 操作范围 | 建议目标 | 判断方式 |
|---|---|---|
| 点击后的操作反馈 | 约0.1–0.2秒内有明确回应 | 反馈仅说明系统已接收操作，不算资料刷新完成 |
| 常用翻页、筛选、页签切换 | 完整刷新争取不超过0.5秒 | 在固定考试、班级、数据量与窗口条件下复测 |
| 首页、组卷、复杂成绩汇总的首次进入 | 第一阶段完整刷新不超过1秒，再争取0.5秒 | 这是分步改进目标，不是承诺已经可达 |
| 只超出0.5秒几十毫秒的入口 | 先确认是否反复超限，再决定投入 | 不凭一次观察就启动大改 |

快速回应和完整刷新是两个指标。
加载提示出现后，最新资料仍未齐全，就继续计时。
保持数据正确、资料完整、原操作流程和评分规则。
不能靠显示旧结果、少显示内容或放宽计时终点达到数字。

NN/G将约0.1秒视作近乎即时的反馈。
约1秒仍有利于保持操作思路。
这为分层目标提供参考，不是本系统的验收规定。
见[NN/G响应时间说明](https://www.nngroup.com/articles/response-times-3-important-limits/)。

Google的INP衡量点击到下一次画面反馈。
它不包含此后全部资料读取与异步显示。
因此，不能把它的门槛直接套到本报告的完整刷新。
见[Google交互响应指标说明](https://web.dev/articles/inp)。

### 值得继续集中投入的清单

以下顺序按主要操作入口、重复等待和现有证据判断。
没有个人使用频次记录，不能声称这是按实际点击次数排序。
前5项建议作为下一轮重点，第6项随后处理。
第7项适合与首页的报告状态调查一起核实。

| 顺序 | 优化范围 | 当前完整刷新 | 为什么值得投入 | 下一步查什么 |
|---|---|---|---|---|
| 1 | 首页 | 2.453秒 | 进入系统的主要入口，单次等待明显；概况服务处理约2.014秒 | 首页只需数量和状态，检查为何仍组织完整复核资料、读取报告正文；先缩小读取范围 |
| 2 | 标签列表首页与连续翻页 | 首页0.955秒；94页中位0.652秒，最慢1.069秒 | 连续找题时会反复等待；93/94页超半秒，是一组共性问题 | 同时检查题目读取和数据返回后的显示工作；多数翻页请求已少于半秒，不能只改后台 |
| 3 | 班级组卷与候选题追加 | 首次2.125秒；追加0.679、0.555秒 | 影响选题的连续操作；候选准备的服务处理约0.995秒 | 核对候选、考试题目和已选题目的读取先后关系；确认哪些能共用、哪些必须等待 |
| 4 | 成绩总览与错因分析 | 总览1.391秒；错因0.829秒 | 都是查看考试结果的重要入口；两项服务处理分别约1.089、0.748秒 | 分别核对成绩读取、旧资料兼容和统计组织；试题诊断0.600秒同时查，保持各自规则 |
| 5 | 题库章节考情 | 1.442秒 | 进入题库仍超过1秒；比几项轻微超限更值得先处理 | 检查本页需要的资料范围及各读取的先后关系；内部耗时尚未拆清，不先认定某项是根因 |
| 6 | 考试草稿，兼顾本场赋分 | 草稿0.949秒；赋分0.700秒 | 草稿判重服务处理约0.563秒；页面也记录到较长连续工作 | 草稿同时检查重复题核对和页面组织；赋分复用相关显示改动，不能只重写后台 |
| 7 | 批改页的报告状态读取 | 0.976秒 | 打开页面接近1秒；本次报告状态请求约0.668秒 | 与首页状态读取一起调查；只有确认共用处理后才合并修改 |

这里的“值得投入”是优先级判断，不是节省时间的承诺。
已知读取慢的部分先减少读取和重复组织。
如需把统计改为保存时计算，要另定准备范围与一致性规则。
不预先为所有超限项增加新的存储或后台机制。

### 其余超限项怎样处理

| 范围 | 当前完整刷新 | 我的建议 |
|---|---|---|
| 分析并入库、学情看学生、答卷与预检 | 0.660、0.638、0.605秒 | 本次没有新必要请求，优先查页面切换、状态与显示；限定范围处理，不立大型后台专项 |
| 题库处理结果：需处理 | 0.675秒 | 随题库读取精简一并检查；现有证据不足以排到前5项 |
| 样卷题框 | 0.588秒 | 先确认重复测量表现；本次包含新文档初始化，不为0.088秒单独大改 |
| 调用记录 | 0.572秒 | 按非主要教学入口暂列后续；若日常频繁使用，再提高优先级 |
| 试卷列表首页、出训练 | 0.516、0.514秒 | 分别只比目标多约0.016、0.014秒，先复测，不单独安排大工程 |

候选追加纳入组卷，试题诊断纳入成绩，赋分纳入考试草稿。
这覆盖当前超半秒记录中的全部功能组。
112条超限记录中，93条来自同一个标签列表。
不能把它们按93个独立问题分配改造工作。

复测仍应使用当前实际桌面窗口和相同业务范围。
重启后首次与后续进入分开记录，记录每次完整耗时。
先对重点入口重复验证，再判断稳定性和偶发慢值。
已有数据只证明每入口一次的观察，不能保证每次都达标。

### 当前各模块观察值

原目标仍是点击后0.5秒内完整显示最新结果。
第三轮仍未全部达到目标。
下表按功能评价，不用分页数量代表模块表现。

| 当前入口 | 第三轮观察，秒 | 当前判断 |
|---|---|---|
| 首页 | 2.453 | 仍慢，主要请求尚需约2秒服务处理 |
| 考试配置 | 赋分0.700、草稿0.949、样卷0.588 | 首次显示仍超目标 |
| 考试批改 | 首次复核0.459、预检0.605、批改0.976 | 两项仍超目标 |
| 成绩中心 | 总览1.391、诊断0.600、错因0.829 | 三项仍超目标；明细0.146 |
| 题库管理 | 章节1.442；标签页间中位0.652 | 标签93/94页仍超目标 |
| 组卷工作台 | 班级组卷2.125；两次追加0.679、0.555 | 读取与完整显示仍慢 |
| 知识与训练 | 看学生0.638、出训练0.514 | 两项超目标；看题型0.074 |
| 教研提升 | 首次0.390 | 本次在目标内，不代表稳定上限 |
| 设置 | AI与数据0.377、调用记录0.572、学生名单0.126 | 调用记录仍超目标 |

标签第1页为0.955秒，最快第18页为0.477秒。
94个不同页的中位数为0.652秒，最慢为1.069秒。
这些不是同一页重复测量的稳定性指标。

正式统计为140条操作，112条超目标、28条在目标内。
其中94条是同一标签列表的不同分页。
140条操作不是140个独立页面，不计算整体通过率。
本轮没有未完成、请求错误、可见错误或隐藏窗口记录。

## B 测量范围与判断边界

两轮均使用可见内置浏览器，窗口为658×704像素。
这就是本轮实际桌面窗口，没有另做手机验收。
系统文件缓存未清空，已有资料与浏览器资源保留。
因此，这不是关机后或无缓存的首次启动。

计时从原生操作开始。
当页必要请求读完、加载状态消失后，继续等可见图片就绪与两帧。
另等250毫秒确认稳定，确认时间不加进显示耗时。
旧结果提示存在时，不能算最新结果已经完成。

E9只排除现场确认的空白按钮波纹变化。
正文、加载、图片、错误和数据请求条件保持。
旧约0.54秒试卷翻页值只保留为校正前历史。
校准的335.2毫秒不算代码提速收益。

本轮按每入口一次首次完整刷新判断覆盖。
未做各页5次重复，不构成首刷覆盖缺口。
长期稳定性、耗时分位数和极端上限尚未评估。

已明确的选择范围分别保留：

- 成绩中心首次为全部班级；题库章节为10班。
- 教研选择第七周月考；其他当前考试主要为第四周学情反馈。
- 不把这些记录统一写成同一考试或同一10班。
- 日志没有固定全部输入和资料版本，差值不能全部归于小改。

设置发生一次身份纠错。
主包142是AI与数据首次376.6毫秒。
主包144的200.8毫秒是复访，移出首刷统计。
学生名单采用同服务、同代码的新文档首次点击补测126毫秒。
该次名单为91人，无分页；没有借用第二轮旧值。

最终仍为140条首次操作记录，开始时间均唯一。
第二轮按开始时间去重，并从原始首次完成恢复22条。
第三轮使用校正后的完整记录，不用后续快复访补首测。
已完成样本首次与后续记录的请求数未发现增加。

覆盖止于本次可见操作：

- 标签第1–94页、试卷第1–9页已逐页记录。
- 候选题两次追加后，追加按钮消失。
- 学生名单无分页；调用记录未发现下一页或加载更多。
- 训练卷三个分类未发现分页。
- 教研5个栏目没有独立新样本，不另算5页。
- 样卷返回正面是复访，不用它补首次切换时间。

原始来源为两轮完整匿名包和学生名单补测包。
最终入口为ROOT-final-first-refresh-records.json。
逐项汇总和请求对应信息保留在同目录匿名JSON中。

## C 剩余等待：证据、推断与后续方案

以下是后续建议，均未在本次报告中实施。
先确认具体环节，再选择局部改动，不承诺节省多少毫秒。

### 首页：先减少不必要的资料组织

已核实：整页2.453秒，概况请求服务处理2014.3毫秒。
A的直接计数仍复用完整复核条目读取。
它只省去首页不用的逐题统计对象，没有消除所有读取。

此前后台分段显示复核数量、报告状态占主要时间。
这支持继续检查两项，但不是第三轮各阶段的精确分解。
建议先精简报告纳入资料，再缩小复核所需字段。
这些读取精简不需要准备新的真实数据。

若要在原保存时就记好统计，则是另一项方案。
它需要新增统计保存位置及指定考试的一次准备。
数据库调整和真实准备须单独明确授权、备份与回退。
该方案不能在零正文读取时即时发现应用外的文件损坏。
详见已有的首页复核数量与报告状态方案。

### 成绩：总览、诊断和错因分别处理

已核实：总览服务处理1088.8毫秒，整页1390.9毫秒。
错因服务处理748.2毫秒，整页829.1毫秒。
两者仍有明显的系统处理等待。

诊断的浏览器主要请求为521.8毫秒，服务记录为337.8毫秒。
这两个时间之间的差值尚未分解。
不能只因服务处理较短，就说整页已经改善。

建议分别核对成绩读取、旧输入兼容、步骤诊断和结果组织。
同一路径的两次成绩请求没有保存完整条件。
不能只凭路径相同就认定重复，也不能把耗时相加当收益。
纯读取精简不新增真实数据准备授权。
若另建持久汇总，则需另行确定写入和准备范围。

### 标签：读取与数据返回后的显示都要看

第2–94页共93次翻页，92次完整显示超过500毫秒。
其中88次题目请求已在500毫秒内读完。
页间完整显示中位数为647.9毫秒。
请求中位数355.9毫秒，服务处理中位数340.0毫秒。
数据读完后的显示间隔中位数为283.2毫秒。
这些中位数独立统计，不能直接相加。

已核实的是显示间隔，不是某个组件的实际耗时。
现有记录未拆出文字、公式、图片和排版各占多少。
不能把剩余等待全部归给图片或数据库。

建议把首次进入与翻页分开处理。
先核对当页读取和重复的显示工作，再决定局部修改。
保留原标签、题序、正文、评分与训练证据含义。
这种精简不需要新建或重建真实派生资料。

### 组卷：继续查候选与考试题目读取链

班级组卷整页2125.4毫秒，候选请求服务处理995.1毫秒。
两次候选追加为679.3、554.9毫秒。
不能把并行请求耗时相加，或直接说全部来自候选查询。

建议核对同请求中重叠的候选资料与代表题读取。
仅在输入相同时复用，不改变难度、原题排除或入卷数量。
只改读取不新增真实数据准备授权。

### 无新请求的显示切换：原因尚未拆明

分析并入库659.7毫秒、预检605.0毫秒、看学生637.7毫秒。
三条本次都没有新的必要请求。
看学生记录含190毫秒浏览器长任务。

这些事实支持继续检查显示阶段。
它们不能证明全部时间都是CPU绘制。
固定等待、动画、状态更新和排版各占多少尚未测明。
建议先检查这些已有代码路径，不为好数字删除内容或放宽终点。
此项不需要新的真实数据授权。

### 其余超目标项也保留

配置赋分699.8、草稿949.1、样卷587.5毫秒仍超目标。
草稿判重请求服务处理562.9毫秒，内部环节尚未分段。
章节1442.2、试卷首页515.5、需处理675.0毫秒也未达标。
调用记录571.6、出训练514.4毫秒本次略超目标。
这些均是一次观察，不据此承诺稳定上限。

后续优先核对已有读取、响应范围和显示工作。
若涉及新索引的真实准备、迁移或覆盖，需另行授权。
本报告不自动执行这些方案。

## D A/B/C/D/E 的验证与保留边界

结果核对与速度观察分别报告。
通过合成检查，不等于所有真实页面都达到半秒。

| 归属 | 本轮已核实 | 保留边界 |
|---|---|---|
| A 首页与复核 | 12组计数、7组完整首页对象、3项既有检查通过 | 直接计数未单独测性能，仍保留完整条目读取 |
| B 题库 | 4354道题的完整有序映射、代表题及成员一致；24组隔离核对、2项既有检查通过 | 4353题用已有标识，1题沿原入口读1份正文；函数首次基本不变 |
| C 总览与判重 | 39项既有检查通过；100组总览完整响应、8组判重响应相等 | 4组判重以预设状态提供分析可用性，不证明该判断本身 |
| D 空间与文件 | 14985个合成文件、4场考试的完整响应相等；总量和类别差异均0 | 合成读取不是正式整页时间，总进程内存未测 |
| E 前端与标签 | 既有前端14项、题框3项、规范、类型、构建及体积检查通过；标签94页正常呈现 | 单元检查不代替页面计时；本次性能仍有超目标记录 |

C的100组成功响应中，64组有成绩、48组有非零错因人数。
另8组构造旧输入在前后版本均报缺题目编号。
这些报错未混进成功响应数。
原小问、前问、教师逐步复核和最终分锁仍纳入核对。

B有4327个非空标识组、26个重复成员，另1题标识为空。
比较保留24040232字节数据库日志，没有跳过待合并内容。
原元数据保持不变，系统文件缓存未清。

本轮盘点仍为22个测试文件、114个测试函数、114个后端展开用例。
数量前后未变，没有通过删除独立故障或排除收集降低数量。
114项只有分批累计通过记录，不是同一版一次整套运行。
本次最终整理没有追加性能、构建或业务测试。

原保存、重新进入、恢复、教师最终分锁与费用边界检查保留。
没有调用真实模型，不能据模拟检查评价真实模型质量或账单。
现有说明文档按本轮变化更新，产品规则与术语没有因这些小改改变。

## E 内存与源码成本

内存的测量对象不同，不能相加成全系统节省量。
A直接计数和C第二轮没有单独测量内存。
未取得的指标保持未测，不填成0。

| 测量范围 | 内存：前→后 | 能说明什么 |
|---|---|---|
| A 早期完整发布进程峰值工作集 | 467.332→410.152 MiB | 含载入与发布，不是第三轮直接计数的收益 |
| B 当前标识比较进程峰值工作集 | 97.418→82.324 MiB | 属整个比较进程，不是函数新增内存 |
| B 当前标识比较进程私有内存 | 90.637→77.230 MiB | 与工作集不是同一指标，不能相加 |
| B 早期11场景整组进程峰值 | 156.660→121.156 MiB | 不是单个页面或单次调用 |
| C 旧标签维护的Python分配峰值 | 0.085→0.107 MiB | 该局部指标没有下降；不代表本轮总览 |
| D 单次空间读取的Python分配峰值 | 1.091316→0.038858 MiB | 总进程内存未采集 |
| E 合成评分组件的脚本堆 | 26.492→25.217 MiB | 强制回收后稳定值，不是浏览器进程峰值 |

1 MiB为1048576字节。
工作集表示驻留物理内存，私有内存表示进程私有申请。
Python分配与浏览器脚本堆只覆盖各自的一部分内存。
本轮没有统一采集浏览器及服务器的联合峰值。

B标识函数首次320.593→319.845毫秒，基本不变。
其后5次函数中位数112.181→37.804毫秒。
这只说明该函数比较，不当作页面收益。

E的组件实验从挂载计到公式、字体及两帧完成。
首次893.6→648.1毫秒，不含真实请求与新文档初始化。
节点18560→11888，公式节点224→144。
不能用该局部实验替代第三轮配置首刷。

下表来自各组准确接手基线，范围不同，不能相加成总成本。
搬移和缩进也计入新增、删除行数。

| 源码范围 | 新增行 | 删除行 | 净增行 |
|---|---:|---:|---:|
| A 早期发布等8文件 | 420 | 294 | 126 |
| A 前轮首页进度复用与前端同时读取 | 10 | 6 | 4 |
| A 第三轮直接计数 | 24 | 3 | 21 |
| B 首轮最终生产25文件 | 957 | 568 | 389 |
| B 第二轮2文件读取精简 | 22 | 11 | 11 |
| B 第三轮仅读标识 | 15 | 1 | 14 |
| C 核心与名称维护 | 524 | 131 | 393 |
| C 第二轮读取范围3文件 | 31 | 8 | 23 |
| D 最终生产82文件 | 4670 | 3583 | 1087 |
| E 前轮3组件 | 39 | 9 | 30 |
| E 标签漏读2文件 | 9 | 1 | 8 |

没有统一同基线的全组最终净增减，不编造合计。
新增代码主要维护原写入统计、局部展开和读取范围。
保留的完整读取仍供评分、复核、详情和导出使用。
空间资料涉及原文件生命周期，改动范围较大。

## F 同入口两轮观察与逐项明细

两轮都使用 E9，以下是同入口各一次观察。
系统文件缓存没有清空，已载入资源和操作顺序也会影响时间。
不能把差值全部归于 A/B 小改。

首页为 3.488→2.453 秒，班级组卷为 2.263→2.125 秒。
批改页为 0.829→0.976 秒，调用记录为 0.508→0.572 秒。
并非所有入口都变快。

标签中位数为 0.896→0.652 秒。
这是 94 个不同页各一次的中位数。
它不是同一页重复测量的稳定性指标。
第三轮有 93 / 94 页超过 0.5 秒。
```html
<details><summary>展开：46条其他入口、状态及分页（毫秒）</summary><div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;text-align:left;font-size:14px"><thead><tr>
<th style="padding:8px;border-bottom:1px solid #bbb">操作</th><th style="padding:8px;border-bottom:1px solid #bbb">第二轮</th><th style="padding:8px;border-bottom:1px solid #bbb">第三轮</th><th style="padding:8px;border-bottom:1px solid #bbb">说明</th></tr></thead><tbody>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">工作台&#183;新文档首次进入</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">3488.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">2453.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">考试配置&#183;初次进入（本场赋分）</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1331</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">699.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">考试配置&#183;考试草稿</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1710.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">949.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">考试配置&#183;上传与拆题</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">36.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">35.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">考试配置&#183;分析并入库</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">670.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">659.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">考试配置&#183;样卷题框</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1185</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">587.5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">考试配置&#183;样卷题框&#183;反面</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">88.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">58.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">考试批改&#183;首次进入</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1075</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">459</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">考试批改&#183;答卷与预检</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">650.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">605</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">考试批改&#183;答卷与预检&#183;需处理</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">52.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">37.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">考试批改&#183;答卷与预检&#183;已处理</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">86.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">34.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">考试批改&#183;答卷与预检&#183;全部</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">52</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">40</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">考试批改&#183;批改</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">828.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">976</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">成绩中心&#183;首次进入</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1654.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1390.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">成绩中心&#183;成绩明细</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">210.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">146.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">成绩中心&#183;试题诊断</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">525.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">600.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">成绩中心&#183;错因分析</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1018.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">829.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">题库管理&#183;首次进入（章节考情）</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">2070</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1442.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">题库管理&#183;中考考情</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">838.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">444</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">题库管理&#183;按试卷&#183;第1页</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">601.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">515.5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">题库管理&#183;按试卷&#183;第2页</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">337</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">285.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">题库管理&#183;按试卷&#183;第3页</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">318.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">249.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">题库管理&#183;按试卷&#183;第4页</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">363.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">265</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">题库管理&#183;按试卷&#183;第5页</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">305.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">274</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">题库管理&#183;按试卷&#183;第6页</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">259.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">273.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">题库管理&#183;按试卷&#183;第7页</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">240.5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">231</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">题库管理&#183;按试卷&#183;第8页</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">40.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">46.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">题库管理&#183;按试卷&#183;第9页</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">40.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">38.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">题库管理&#183;处理结果&#183;需处理</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">694.5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">675</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">题库管理&#183;处理结果&#183;完成</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">35.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">39</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">题库管理&#183;处理结果&#183;完成待归类</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">40.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">37</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">组卷工作台&#183;首次进入（班级组卷）</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">2262.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">2125.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">组卷工作台&#183;整理与导出</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">150.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">139.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">组卷工作台&#183;候选题&#183;追加第1页</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">642.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">679.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">组卷工作台&#183;候选题&#183;追加第2页</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">598.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">554.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">知识与训练&#183;首次进入</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">741.5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">637.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">知识与训练&#183;学情&#183;看题型</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">91</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">74.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">知识与训练&#183;出训练</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">461.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">514.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">知识与训练&#183;训练卷&#183;首次进入</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">398.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">352.5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">知识与训练&#183;训练卷&#183;待我处理</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">38.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">39.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">知识与训练&#183;训练卷&#183;进行中</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">39</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">41.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">知识与训练&#183;训练卷&#183;已完成</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">42.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">40.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">教研提升&#183;首次进入</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1388.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">389.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">设置&#183;首次进入（AI与数据，含空间用量）</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">336</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">376.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">设置&#183;调用记录</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">508.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">571.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">设置&#183;学生名单（本轮首次点击，补测）</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">371.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">126</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
</tbody></table></div></details>
```

```html
<details><summary>展开：标签第1–94页（毫秒）</summary><div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;text-align:left;font-size:14px"><thead><tr>
<th style="padding:8px;border-bottom:1px solid #bbb">页码</th><th style="padding:8px;border-bottom:1px solid #bbb">第二轮</th><th style="padding:8px;border-bottom:1px solid #bbb">第三轮</th><th style="padding:8px;border-bottom:1px solid #bbb">判断</th></tr></thead><tbody>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1510</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">954.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">988.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">707.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1079.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">690.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">991.5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">703.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1224.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">728</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1144.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1068.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1328.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">754.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">860.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">596</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1135.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1064.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">10</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">996.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">741.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">11</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">945.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">731.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">12</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">943.5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">804.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">13</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">839.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">593.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">14</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1130.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">747.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">15</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">901.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">641.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">16</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1168.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">698.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">17</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">797.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">641.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">18</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">705.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">476.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次不超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">19</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">736.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">565.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">20</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">863.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">623.5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">21</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">898.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">644.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">22</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">973.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">723.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">23</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">873.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">673.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">24</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">746.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">515.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">25</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">878.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">662.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">26</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1052.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">692.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">27</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1153.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">552.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">28</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">859.5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">538.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">29</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">788.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">513.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">30</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">804.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">625.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">31</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">953.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1013.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">32</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">854.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">657.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">33</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">875.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">595.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">34</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1038</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">710.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">35</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">854.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">534.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">36</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">787.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">584.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">37</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">991.5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">690.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">38</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">869.5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">579</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">39</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">736.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">511</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">40</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">889.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">671.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">41</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">821.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">640.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">42</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">739.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">720.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">43</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">877</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">637.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">44</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">937.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">598.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">45</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">878</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">633</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">46</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1027.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">618.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">47</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">876.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">647.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">48</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1555.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">692.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">49</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1263.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">622.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">50</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1362.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">589.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">51</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1152.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">602.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">52</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1521.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">719.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">53</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">900.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">616.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">54</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">865.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">523.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">55</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">971.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1039.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">56</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">894</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">725.5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">57</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1083.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">673.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">58</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1230.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">889.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">59</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">923.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">644.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">60</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1009.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">776.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">61</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1017.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">692.5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">62</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1030.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">730</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">63</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">960.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">671.5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">64</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">903.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">586.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">65</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">891.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">715.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">66</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">787.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">605.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">67</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">908.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">713.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">68</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">872.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">655.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">69</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">907.5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">725.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">70</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">939.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">752.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">71</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">801.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">606.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">72</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">709.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">552.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">73</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">971.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">770.5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">74</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">858.5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">586.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">75</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">863.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">564.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">76</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">769.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">633.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">77</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1301.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">676.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">78</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1049.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">785.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">79</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">859.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">606.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">80</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">817.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">605.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">81</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">779.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1001.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">82</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">943.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">703.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">83</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">844.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">614.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">84</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">809.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">613.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">85</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">878.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">531</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">86</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">793.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">669.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">87</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">797.5</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">591.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">88</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">887.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">550.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">89</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">989.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">660.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">90</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">732.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">520.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">91</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">840.7</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">708.2</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">92</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">958.3</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">749.1</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">93</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">746.9</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">544.6</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">94</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">797.8</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">573.4</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本次超过500毫秒</td></tr>
</tbody></table></div></details>
```

设置身份纠错：主包142为AI与数据首次376.6毫秒；144的200.8毫秒只保留为复访。学生名单使用同服务、同代码的新文档首次补测126毫秒，未用旧轮替代。

## G 相对初始记录：耗时变化百分比

这里的“初始”指优化前的旧 Edge 记录。
当前值取第三轮完整首刷记录。
两轮浏览器、部分选择范围和已载入资料条件不同。
因此，下表只比较记录值，不能当作纯代码提速比例。

耗时减少比例＝（初始耗时－当前耗时）÷初始耗时×100%。
例如，1秒降到0.5秒，表示等待减少50%。
百分比用原值计算，保留两位小数。
两位小数是算术格式，不代表测量达到该精度。

28项有前后完整值，其中21项记录耗时减少、7项增加。
最初另有5项未完成，无法计算准确比例。
另1项是返回样卷正面的复访，本轮未列作首刷。
当前140条中，另107条没有对应的优化前记录。

不把未完成时的观察时长当成完成耗时。
不将第二轮已经优化后的数值改称初始值。
不计算跨页面的整体提速百分比。

### 28项有前后完整记录的操作

以下单位均为秒；“增加”表示本次记录更慢。
初始只有0.011秒的小切换，百分比会被很小的基数放大。
判断实际影响时，同时看前后秒数。

| 功能与操作 | 初始记录（秒） | 当前记录（秒） | 记录耗时变化 |
|---|---:|---:|---:|
| 考试配置·本场赋分 | 1.041 | 0.6998 | 减少32.78% |
| 考试配置·考试草稿 | 3.323 | 0.9491 | 减少71.44% |
| 考试配置·上传与拆题 | 2.392 | 0.0358 | 减少98.50% |
| 考试配置·分析并入库 | 1.947 | 0.6597 | 减少66.12% |
| 考试配置·样卷题框 | 0.807 | 0.5875 | 减少27.20% |
| 考试配置·样卷反面 | 0.019 | 0.0582 | 增加206.32% |
| 考试批改·首次进入复核 | 0.743 | 0.459 | 减少38.22% |
| 考试批改·答卷与预检 | 0.342 | 0.605 | 增加76.90% |
| 考试批改·批改 | 0.986 | 0.976 | 减少1.01% |
| 成绩中心·考情总览 | 3.851 | 1.3909 | 减少63.88% |
| 成绩中心·成绩明细 | 0.819 | 0.1461 | 减少82.16% |
| 成绩中心·试题诊断 | 1.903 | 0.6004 | 减少68.45% |
| 成绩中心·错因分析 | 0.638 | 0.8291 | 增加29.95% |
| 题库管理·章节考情 | 11.615 | 1.4422 | 减少87.58% |
| 题库管理·中考考情 | 0.825 | 0.444 | 减少46.18% |
| 题库管理·按标签，第 1 页 | 6.135 | 0.9547 | 减少84.44% |
| 题库管理·按标签，第 2 页 | 2.277 | 0.7073 | 减少68.94% |
| 题库管理·按试卷 | 3.485 | 0.5155 | 减少85.21% |
| 题库管理·处理结果：需处理 | 1.975 | 0.675 | 减少65.82% |
| 题库管理·处理结果：完成 | 0.011 | 0.039 | 增加254.55% |
| 题库管理·处理结果：待归类 | 0.028 | 0.037 | 增加32.14% |
| 组卷工作台·整理与导出 | 0.162 | 0.1394 | 减少13.95% |
| 知识与训练·训练卷：进行中 | 0.217 | 0.0417 | 减少80.78% |
| 知识与训练·训练卷：已完成 | 0.011 | 0.0403 | 增加266.36% |
| 教研提升·试卷评价 | 2.542 | 0.3896 | 减少84.67% |
| 设置·学生名单 | 0.342 | 0.126 | 减少63.16% |
| 设置·调用记录 | 0.277 | 0.5716 | 增加106.35% |
| 设置·AI 与数据 | 2.703 | 0.3766 | 减少86.07% |

### 无法计算准确初始比例的操作

| 功能与操作 | 初始情况 | 当前完整显示（秒） | 初始改善比例 |
|---|---|---:|---|
| 首页·工作台 | 未完成，观察 59.018秒 | 2.4531 | 无法计算 |
| 组卷工作台·班级组卷 | 未完成，观察 26.163秒 | 2.1254 | 无法计算 |
| 知识与训练·学情：看学生 | 未完成，观察 30.450秒 | 0.6377 | 无法计算 |
| 知识与训练·学情：看题型 | 未完成，观察 3.991秒 | 0.0744 | 无法计算 |
| 知识与训练·出训练 | 未完成，观察 4.689秒 | 0.5144 | 无法计算 |

样卷返回正面原为0.017秒，本轮首刷没有对应值。
标签第3–94页、试卷第2–9页等107条也缺少初始值。
这些项目不填0%，也不借用其他页或后期数值。

### 最近两轮的补充观察

第二轮已经包含此前的优化，以下不代表全程改善。
两轮采用同一种内置浏览器和计时方法。
已有资料和操作顺序仍影响结果，不能全归于代码修改。

| 操作或统计范围 | 第二轮（秒） | 当前（秒） | 记录耗时变化 |
|---|---:|---:|---:|
| 工作台·新文档首次进入 | 3.4881 | 2.4531 | 减少29.67% |
| 组卷工作台·首次进入（班级组卷） | 2.2626 | 2.1254 | 减少6.06% |
| 知识与训练·首次进入 | 0.7415 | 0.6377 | 减少14.00% |
| 知识与训练·学情·看题型 | 0.091 | 0.0744 | 减少18.24% |
| 知识与训练·出训练 | 0.4617 | 0.5144 | 增加11.41% |
| 标签94个不同页的中位数 | 0.89645 | 0.6519 | 减少27.28% |

标签中位数比较的是94个不同页各一次的中间水平。
它不代表某一页重复刷新后的稳定速度。

### 初始原记录与当时判断

旧表含34项：19项超时、10项在阈值内、5项未完成。
原数值和原判断全部保留。

| 模块 | 页签或切换 | 完整显示 | 判断与主要等待 |
|---|---|---:|---|
| 首页 | 工作台 | 未完成，观察 59.018 | 旧资料约 3.393 秒出现，学情仍在刷新 |
| 考试配置 | 本场赋分 | 1.041 | 超时；接口结束后仍有浏览器绘制 |
| 考试配置 | 考试草稿 | 3.323 | 超时；来源查重 |
| 考试配置 | 上传与拆题 | 2.392 | 超时；再次读取来源查重 |
| 考试配置 | 分析并入库 | 1.947 | 超时；再次读取来源查重 |
| 考试配置 | 样卷题框 | 0.807 | 超时；包含新文档初始化 |
| 考试配置 | 样卷反面 | 0.019 | 阈值内；已有图片切换 |
| 考试配置 | 样卷正面 | 0.017 | 阈值内；已有图片切换 |
| 考试批改 | 首次进入复核 | 0.743 | 超时；复核与结果资料 |
| 考试批改 | 答卷与预检 | 0.342 | 阈值内；图片校准补测，已有资料保留 |
| 考试批改 | 批改 | 0.986 | 超时；报告状态请求 |
| 成绩中心 | 考情总览 | 3.851 | 超时；班级分析与报告状态 |
| 成绩中心 | 成绩明细 | 0.819 | 超时；无新业务请求，主要为浏览器绘制 |
| 成绩中心 | 试题诊断 | 1.903 | 超时；重复读取整份班级分析及题目资料 |
| 成绩中心 | 错因分析 | 0.638 | 超时；错因汇总 |
| 题库管理 | 章节考情 | 11.615 | 超时；共享初始化后继续等待题型统计 |
| 题库管理 | 中考考情 | 0.825 | 超时；本轮页面关联请求完成约 0.818 秒 |
| 题库管理 | 按标签，第 1 页 | 6.135 | 超时；筛选项、题目和中考参照 |
| 题库管理 | 按标签，第 2 页 | 2.277 | 超时；图片校准补测，已核对第 2/94 页 |
| 题库管理 | 按试卷 | 3.485 | 超时；先后执行两次试卷列表读取 |
| 题库管理 | 处理结果：需处理 | 1.975 | 超时；分类储备读取 |
| 题库管理 | 处理结果：完成 | 0.011 | 阈值内；复用已载入资料 |
| 题库管理 | 处理结果：待归类 | 0.028 | 阈值内；复用已载入资料 |
| 组卷工作台 | 班级组卷 | 未完成，观察 26.163 | 刷新标记和加载状态仍存在 |
| 组卷工作台 | 整理与导出 | 0.162 | 阈值内；排除旧页轮询，未执行导出 |
| 知识与训练 | 学情：看学生 | 未完成，观察 30.450 | 旧资料约 1.389 秒出现 |
| 知识与训练 | 学情：看题型 | 未完成，观察 3.991 | 约 0.088 秒切出旧资料，沿用刷新状态 |
| 知识与训练 | 出训练 | 未完成，观察 4.689 | 旧资料约 1.504 秒出现 |
| 知识与训练 | 训练卷：进行中 | 0.217 | 阈值内 |
| 知识与训练 | 训练卷：已完成 | 0.011 | 阈值内；已核对筛选选中状态 |
| 教研提升 | 试卷评价 | 2.542 | 超时；试卷评价读取 |
| 设置 | 学生名单 | 0.342 | 阈值内 |
| 设置 | 调用记录 | 0.277 | 阈值内 |
| 设置 | AI 与数据 | 2.703 | 超时；存储空间统计 |

```html
<details><summary>展开：作废、校正与恢复记录</summary><div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;text-align:left;font-size:14px"><thead><tr>
<th style="padding:8px;border-bottom:1px solid #bbb">记录</th><th style="padding:8px;border-bottom:1px solid #bbb">限制</th></tr></thead><tbody>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">早期图片计时</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">2条初测未完整跟踪图片，已作废；旧表使用注明的补测值</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">E4样卷</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">1条误等隐藏缩略图，按无效保留</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">E5诊断</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">2条把学生错因分类当页面错误，按无效保留</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">E7早段恢复</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">部分会话超时丢失，32条由工具记录恢复；不冒称全部原始齐全</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">波纹校正</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">E8第2页551.9毫秒混入506.2毫秒波纹删除；E9校准335.2毫秒不算提速</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">第二轮样本18</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">只滚动、页码未变，59毫秒不算翻页</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">样卷返回正面</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">第二轮80.2毫秒为复访，不补作首次切换</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">教研页内定位</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">第二轮146仅定位；其余5栏目无新样本，不另算5页</td></tr>
</tbody></table></div></details>
```

此前合成词表检查因目录配置不一致，曾误写真实题目投影。
只读入口没有覆盖所有嵌套连接。
事故随后经单独授权恢复，再经另次授权正式启用。

```html
<details><summary>展开：恢复、启用与边界</summary><div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;text-align:left;font-size:14px"><thead><tr>
<th style="padding:8px;border-bottom:1px solid #bbb">范围</th><th style="padding:8px;border-bottom:1px solid #bbb">已核实事实</th></tr></thead><tbody>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">已授权事故恢复</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">restore-1成功，1.687秒；恢复时规则10与行数、完整性通过</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">已授权正式启用</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">83.375秒成功；规则13；展示和处理行各4354；保护拦截0</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">身份清单</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">准备前后内容相同，保留原文件，没有替换</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">空间资料</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">15355条文件记录、4场考试、未完成0；资料文件本身5107712字节</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">恢复证据范围</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">原核心文件及伴随文件的大小、修改时间不变，不是全部业务正文逐行证明</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">准备阶段拦截</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">B旧/新计时各1次logs目录创建被阻止，未实际写入且不在计时内</td></tr>
<tr><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">模型与原数据</td><td style="padding:8px;vertical-align:top;border-bottom:1px solid #ddd">本轮没有真实模型调用；真实准备与恢复分别经明确授权</td></tr>
</tbody></table></div></details>
```

## H 交付状态与未测范围

原生启动健康检查成功，正式服务进程为22684。
最新构建入口已恢复为1222字节及准确修改时间。
根窗口随后重载，确认两个临时计时控件均已移除。
内部浏览器留在正常首页。
本次报告整理没有再请求8035。

根窗口已删除356218080字节的自建数据库测试副本。
该清理没有改动源user_data。
各组清理已确认归属的自建测试资料，保留源码基线与匿名证据。
未知旧目录保持原样，授权备份不自动删除。

本轮已完成的是每入口一次的首次完整刷新覆盖。
112条超半秒记录仍保留，不宣布性能全部达标。
未做重复只限制长期稳定性和耗时分位数判断。
未验证的范围还包括：

- 关机后或清空系统缓存后的启动表现。
- 所有学生、题目、章节和筛选组合的详情。
- 真实模型判断质量、实际账单和新的付费请求。
- 新一轮统计数据库、迁移或真实资料准备。
- 安装包、多机升级及全部文件生命周期的真实逐项复验。

建议下一步先处理首页读取范围与标签返回后的显示工作。
成绩和组卷继续按各自请求链定位，不同时改业务规则。
纯读取和显示精简不新增真实数据准备授权。
若采用持久统计方案，先单独确认目标、备份、失败状态与回退。
本报告仅给出方案，不自动执行。

可复核来源包括最终140条记录、两轮观察对应表、服务日志，
以及A/B/C/D/E各组的匿名结果、内存和源码计数。
原始学生信息、作答正文与真实密钥没有复制到报告。

报告网页与本Markdown同源生成。
此前本地文件预览访问被拒绝，本轮沿用原访问边界。
不改用HTTP或其他浏览器绕过。
本轮只做结构、链接、导航目标和明细内容的静态核对。
新报告没有做视觉或实际点击验收。
