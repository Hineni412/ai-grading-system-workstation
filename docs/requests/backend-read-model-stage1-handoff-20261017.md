# 题库读取改造 · 阶段 1 已完成交接

**提交**：`cc3c3bf0 perf: 题库读取改为派生投影库查表，移除技能快照与章节考情缓存`（2026-10-17，在 `main` 上提交；2026-10-19 随后续提交推送到 `origin/main`）

**面向**：下一个接手阶段 2（写入路径与存储）或后续阶段的原作者或 AI。用户是教师、无编程背景，中文沟通。

## 一、阶段 1 做了什么

把题库读取从"每次读时整库扫证据、链接、标签再组装"改成"写入/首次读取时把每题派生数据算好存进独立 SQLite，页面只按条件查表"。

### 新文件

- `question_bank/services/question_projection.py`（约 380 行）：派生读取库。
  - `refresh_projection(db_path, data_root, bank)`：按 `question_versions` 每题版本号增量刷新；`data_versions` 的 `materials` 计数比上次小 → 判作题库还原、整体重建；知识发布 ID 或内置教材目录文件变化 → 整体重建。
  - `attach_projection(bank, ...)`：在只读连接上 `ATTACH ... AS proj`，页面 SQL 直接 `JOIN proj.*`。
  - 表：`question_projection`（每题一行，payload JSON 存技能/题型/空缺/知识/覆盖集合）、`question_projection_skill`、`question_projection_knowledge`（反向索引）、`volume_exam_profile`（按册考情）、`question_exam_frequency`、`question_text_fts`（trigram 全文索引）。
  - `PROJECTION_RULES` 当前 = **4**；改表结构时 +1 会触发整表重建。

### 删除/简化

- 移除 `user_data/cache/question_bank_skills.cache`（16 MiB 上限在大库时永远存不下）和 `user_data/cache/chapter_exam_profiles.cache` 两套进程外缓存及其全部校验逻辑。
- `question_read_service.py` 净删约 630 行；`question_bank_repair.py` 净删约 160 行；`question_skill_index.py` 删 `_snapshot_parts`/`merge_skill_snapshot` 等死代码。
- `knowledge_links.py::_load_point_links`：ROW_NUMBER 全表扫（6 倍库 25s）→ 按 `evidence_version_id IN (...)` 批量取（10.6s）。
- `skill_gaps.py`：删 `teacher_protected_versions` 的 59 万行扫描。
- 关键词搜索：`question_text_fts` trigram MATCH（≥3 字符），<3 字符回退原 LIKE。

## 二、效果（6 倍库 8,004 题实测）

| 端点 | 改前 | 改后 |
|---|---|---|
| 技能索引 | 19.96s | 1.38s |
| 章节考情 | 7.09s | 0.21s |
| 频考 | 4.65s | 1.93s |
| 标准摘要 | 9.86s | ~2.5s |
| 修复预览 | 26.6s | 10.9s |
| 关键词搜索 | 78–120ms | 1–2ms |

1 倍库 HTTP 重放 29 个题库请求：冷启动 16.86s → 热 2.05s / 重启后 4.6s。

## 三、验证过的一致性

11 个接口级用例在 1 倍库和 6 倍库上新旧输出**逐字节一致**：技能索引×2、章节考情、标准摘要、试卷分析、考情参照、频考、含技能题目、题详情、引用不完整清单、修复预览。改 3 题（删链接/改标签/删题）后增量刷新结果 = 全量重建；还原旧库后输出 = 原输出。

测试：未新增（性能改造，现有用例证明输出不变）。文件 22 / 函数 113 / 展开用例 114。`test_api_question_bank_write_routes` + `training` 系 54 用例全部通过。

## 四、还没做（后续候选）

1. **`_plan_taxonomy` 题型分类计划**：修复预览里 72 道 type-pending 题时还有 ~22s 成本（同路径、未改造）。属于写入侧计算，归阶段 2。
2. **15 倍库端到端验证**（只做了 6 倍进程内 + 1 倍 HTTP 重放；6 倍 HTTP 重放两次被本机内存中止——本机只有 ~350–900MB 空闲）。
3. **前端页面实测**：以上都是服务/接口级数据，页面体感未验证。
4. **`_read_result_cache` 的剩余用途**：`collapse_duplicates`、facets、papers、exam_references 还在用它（`_BROWSE_CACHE_LIMITS`）。这次没动，如需瘦身先确认这些路径的命中率。
5. **`tools/scale_experiment/`**：规模测试工具（`build`/`run`/`replay`/`profile`）已入库可复用；`.test-runs/TEST-scale-20261016/` 的 x001/x006 隔离副本已删。

## 五、阶段 2 候选方向（用户已批的方向）

用户已同意 4 个推荐项，阶段 1 对应其中"读取模型"。剩下的 3 个建议方向：

- **页面图片 60 天归档**：扫描/上传的题图按时间移出 `user_data` 主目录到归档区，读取时懒加载回取。
- **退休知识标准出库**：不再活动的 `knowledge_graph_releases` 版本及其链接表数据迁出 `question_bank.db` 主库，缩小活跃库体积。
- **写入路径瘦身**：导入、批改写入时减少同步计算（把更多派生计算挪到 `refresh_projection` 那类写后刷新），以及修复预览 `_plan_taxonomy` 的重复计算。

## 六、给下一个 AI 的话

- 先读 `AGENTS.md`（规则），再读 `ARCHITECTURE.md` 第 91 段（现在的题库浏览说明）和 `docs/maintenance/storage-policy.md`「题库派生读取库」一行。
- `question_projection.py` 是这次的核心：改它时先想清楚是"加列/表"（升 `PROJECTION_RULES`）还是"改算 rows 的方式"。
- 别在读取路径上新增缓存/预热；AGENTS.md 新增的「读取性能」一节明确：慢了就加索引表、改查询或缩小读取范围。
- 测试副本一律放 `.test-runs/TEST-*`（git 已忽略），任务结束删除。
- 直接写真实 `user_data/` 或改真实数据库前要逐项获用户授权（AGENTS.md「每次都要单独授权的操作」）。

## 七、遗留的已知警告（非本次引入，别误修）

- `question_read_service.py`：`clean_question_blocks` F401 未使用导入、`f-string` F541——改前就存在。
- `_TYPE_CONTRACT_CACHE`（`question_bank_repair.py`）：进程内缓存，key 里带 taxonomy 代次和 `source_content_hash`，这次没动它的容量和键结构。
