# 后端阶段 2：学情结果持久发布交接

用途：供协调对话 `01a14cc9-daa0-71f2-b960-9137a7bc27cd` 独立验收。实现已本地提交，尚未通过协调验收。本文不授权真实数据操作。

实现提交：`e18f9e2f`（本地 `main`）。阶段 1 的 `e17db718` 及 `question_projection.py` 未修改。

## 已实现的范围

- 复用 `DiagnosisProfileService`、`CurrentMasteryCalculator`、证据投影与 JobManager。没有新增公式、外部队列、读取缓存或预热机制。
- 当前自然周、默认完整参数、无历史证据截止且不排除训练证据的学期掌握度，按学生查询保存结果。教学学期仍用既有 `curriculum_volume_id`，没有改成考试日期所属学期。
- 同时保存学期诊断和概览的逐学生结果。读取先按原规则选择学生，再查询这些学生并按原规则汇总群体；拟合人群始终是整个学期，不随学生筛选缩小。
- 覆盖知识点、技能和题型。保留题型的整班原题统计。群体档位、来源引用、选择/填空作答结果及解答题逐点结果的证据口径不变。
- 历史截止时间、其他自然周、自定义参数和排除指定训练证据保留原同步计算入口；参数身份包括公式版本。生成训练及反馈等直接服务在当前结果未发布时，也保留同步原公式。
- 应用启动调度器每 5 秒观察现有来源修订；变动安静至少 5 秒后提交一个 `semester_mastery_update` Job。运行中只合并最新持久目标，计算串行进行。没有逐学生触发全学期拟合。
- 完整的掌握度、诊断、概览及学生行在同一题库事务中发布。计算期间保留上一份完整结果；中断或失败不发布半成品。失败后 30 秒再试，重启通过持久目标继续处理。
- 应用只读上下文开启 `materialized_mastery=True`，匹配当前快照的结果未发布时最长等待 65 秒；来源变化或超时使用已有忙碌错误，现有展示刷新保留上次页面。独立写服务默认关闭等待。`AI_GRADING_MASTERY_UPDATES` 默认开启，pytest 默认关闭。

全局来源修订尚无逐学期归属。调度器保守更新教材目录及已登记教学学期，不声称只更新某个学生或某一场考试对应的学期。没有预生成学生、班级、截止时间或参数的组合。

## 复用及共享文件

既有磁盘快照按页面请求保存整包内容，不能按学生查表或整体发布学期，因此新增两个直接模块：`integration/semester_mastery_store.py` 只负责保存与查询，`integration/semester_mastery_updates.py` 只负责合并修订与提交既有 Job。

共享入口的必要改动：`backend/api/app.py` 启停调度器；`backend/api/read_connections.py` 传递当前结果读取状态和已有快照；`integration/data_generation.py` 将四张衍生表排除出来源修订，避免发布结果反过来触发自身。任务通用提交入口禁止单独手工提交这个内部任务，任务中心只补中文名称。评分、教师最终分锁、恢复体系和训练采用规则未改。

新增迁移 `052_semester_mastery_projection.sql` 只建四张衍生表，没有改写原有业务行。当前结构定义一起更新。正式已有库普通启动会报告待迁移，不会自动执行本迁移。

## 完整输出与性能

本轮合成样本有 100 名学生、30 场考试、3,000 条答卷结果和 6,000 条小问评分结果。题库只有 1 道两小问合成题，重复用于各场考试；不是大题库或多样题面验证。没有创建或运行 6 倍、15 倍实验。

每项各取一次独立进程的完整 TestClient HTTP 请求。应用创建在计时前完成，清除本实验的展示结果后计时；“原路径”是在同一实现中关闭已发布结果读取，执行保留的原组织和拟合入口。峰值为请求期间每 5 毫秒采样的 Windows 进程工作集，不是整机内存。

| 完整调用 | 原同步路径 | 已发布结果读取 | 原峰值内存 | 新峰值内存 |
|---|---:|---:|---:|---:|
| `POST /api/training/diagnosis`，`display_shared`，全体学生 | 1.755928 秒 | 0.613125 秒 | 271.56 MiB | 251.84 MiB |
| `POST /api/training/overview`，含学生详情 | 1.322097 秒 | 0.611793 秒 | 258.14 MiB | 241.73 MiB |

诊断完整响应 62,401 字节，概览完整响应 154,999 字节，均逐字相同。新读取进程禁用 `CurrentMasteryCalculator.calculate`、`_compute_tag_profiles` 和 `_projected_tag_evidence`，仍完成请求。独立的一学期计算与完整发布用时 2.222254 秒，峰值 250.42 MiB，掌握度结果为 400 个“学生 × 目标”记录。

使用正常 5 秒轮询、未缩短任何间隔时，从合成改分到严格读取拿到新发布结果为 **10.215 秒**。这是该样本的单次结果，不是目标规模保证。

**约 0.3 秒的读取目标未达到。** 当前仍需读取选中学生的保存正文、组织群体与目录、校验并序列化完整响应。未做真实浏览器首屏测量、300 场考试规模或真实旧机验收，不能据此宣布“秒开”目标完全通过。

## 本轮验证

- 完整诊断、概览 HTTP 响应一致；全部学生、单班、指定学生顺序、空范围、得分率与手动纳入/排除的完整诊断一致。
- 当前周结果、未观测目标开关、历史自然周、历史截止、自定义参数及排除训练证据与原入口一致。
- 复用现有完整训练流程的独立断言，覆盖冻结卷、模型替身批改、发布训练证据、反馈、重新进入与学期归属变化。学期页面强制使用已发布结果；当前考试直接写服务保留同步回退。
- 发布事务内故意失败，上一份完整结果保持。旧来源不能覆盖新的持久目标，未准备结果不冒充当前结果。
- 无发布结果时，进程中断的 queued Job 被原 JobManager 标记失败，新的调度器从持久目标完成发布。有结果时重启直接复用，不额外拟合。连续两次改分在安静期内合并成一个 Job，发布后完整结果与原路径一致。
- 在合成资料上安装题型标准并变更题型后重算，全部、单学生、单班诊断和整班原题统计一致。原合成标准刻意使用的父级假名称先与发布包一致；这项实验不是正式标准升级验收。
- 正式 `request_read_context` 借用的只读连接中，强制开启保存结果读取并禁止拟合和证据投影，完整诊断和概览一致。知识目录从同一只读快照解析，避免混用另一标准。
- 实际 051→052 迁移合成演练：未授权模式保持旧库并报告 pending；授权模拟后原行保留，完整性和外键检查通过；迁移前备份可恢复旧结构及原行。

现有测试命令：

```powershell
& .\runtime\python\python.exe -m pytest tests/test_api_training_routes.py tests/training/test_personalized_recommendation.py tests/test_p3_11_schema_version_gate.py -q --durations=8
```

30 个用例通过，65.26 秒。参数身份修改后再运行 `tests/test_api_training_routes.py`，6 个用例通过，44.91 秒。随后只读目录快照调整由严格读取实验验证。另通过结构定义 `--check`、文档检查、静态编译和任务名称所在 TypeScript 文件的 ESLint；未重建共享 `frontend/dist`。

Windows 受限环境会在 TestClient 的本机 socket 初始化处停顿。完整 HTTP 和包含 TestClient 的现有测试使用工具审批后的 `require_escalated`，数据路径与模型替身仍隔离；没有因此修改业务代码。

## 协调者可重跑的临时材料

按协调者补充要求，暂留本轮**纯合成**资料及脚本，供独立验收后由协调者清理。绝对路径为：

`D:\AI阅卷系统_工作机版_v1.5.0\.test-runs\TEST-stage2`

这里没有真实数据副本或密钥，不进入 Git。`seed` 只重建此目录下自己创建的 `data`；`lifecycle.py` 只重建本目录内两个带 `TEST-training-` 名称的合成训练目录。请按以下顺序运行；同一合成目录的命令不要并行：

```powershell
& .\runtime\python\python.exe .test-runs/TEST-stage2/verify.py seed
& .\runtime\python\python.exe .test-runs/TEST-stage2/verify.py before
& .\runtime\python\python.exe .test-runs/TEST-stage2/verify.py before-overview
& .\runtime\python\python.exe .test-runs/TEST-stage2/verify.py publish
& .\runtime\python\python.exe .test-runs/TEST-stage2/verify.py after
& .\runtime\python\python.exe .test-runs/TEST-stage2/verify.py after-overview
& .\runtime\python\python.exe .test-runs/TEST-stage2/verify.py semantics
& .\runtime\python\python.exe .test-runs/TEST-stage2/lifecycle.py
& .\runtime\python\python.exe .test-runs/TEST-stage2/types.py
& .\runtime\python\python.exe .test-runs/TEST-stage2/pinned.py
& .\runtime\python\python.exe .test-runs/TEST-stage2/migration.py
```

`before/after` 比较完整响应并保留合成预期结果；`semantics` 检查条件与事务失败；`lifecycle` 检查训练流程、重启、合并和正常轮询耗时；`types` 改为题型标准并比较结果；`pinned` 检查真实借用连接路径；`migration` 独立重建合成 051 库并演练升级和备份回退。后续步骤会改变合成状态，再跑性能比较应从 `seed` 开始。

## 净变化与交付边界

实现提交共 14 个文件，新增 727 行、删除 15 行，净增 712 行。其中 `backend/`、`integration/`、`question_bank/` 的生产 Python 新增 449 行、删除 14 行，净增 435 行；迁移 SQL 新增 39 行，前端任务名称新增 1 行，生成结构定义新增 233 行，其余为权威文档。

没有删除原拟合实现，因为历史条件、排除训练证据和写入后即时计算仍共用它。当前学期读取已经绕过该实现；旧展示缓存与少用条件的既有复用由后续精简阶段按用途审查，不能现在整批删除。

验证：上述合成与现有测试通过；真实库升级、真实浏览器及目标规模未验证，0.3 秒目标未达到。

测试：未修改现有测试，无删除。数量前后均为 22 个文件、113 个测试函数、114 个后端展开用例。

文档：更新 `ARCHITECTURE.md` 的运行连接与持久结果归属、`docs/maintenance/storage-policy.md` 的保存及备份范围。业务规则、术语和测试入口不变，无需改产品规则、`CONTEXT.md` 或测试入口文档。

真实库迁移及任何真实数据覆盖仍须当次授权；本次没有执行，也没有启动或重启正式服务，没有真实模型调用、费用、远程提交或消息发送。下一步由协调对话独立验收后决定是否进入阶段 3。
