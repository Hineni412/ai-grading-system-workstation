# AI 阅卷系统

[![CI](https://github.com/Hineni412/ai-grading-system-workstation/actions/workflows/ci.yml/badge.svg)](https://github.com/Hineni412/ai-grading-system-workstation/actions/workflows/ci.yml)

![AI 阅卷系统：考试阅卷、题库组卷、知识训练](docs/assets/readme-cover.svg)

<p align="center">
  <strong>Windows 本地应用 · AI 与人工批改 · 教师确认最终分 · Word / PDF 出卷</strong>
</p>

<p align="center">
  <a href="#项目简介">项目简介</a> ·
  <a href="#核心功能">核心功能</a> ·
  <a href="#工作流程">工作流程</a> ·
  <a href="#开始使用">开始使用</a> ·
  <a href="#技术与结构">技术与结构</a> ·
  <a href="#文档导航">文档导航</a>
</p>

## 项目简介

**把考试阅卷、题库积累和后续训练连接起来，帮助教师从成绩走向具体的教学行动。**

这是一个面向数学教学的 Windows 本地应用。教师在浏览器中准备考试、扫描答卷、执行批改和复核，再查看成绩、错因与报告。题目可以积累到题库，用于班级组卷和个性化训练。

作者是一名数学教师，已在每周阅卷中实际使用本项目，目前尚未大规模推广。

系统用学生的作答证据估计知识与技能的掌握情况，再按教师选定的范围推荐练习。训练卷支持打印、回收、逐点判定和复核发布，形成下一轮诊断的证据。

| 设计重点 | 对教师的实际意义 |
|---|---|
| 教师掌握最终决定 | AI 结果作为候选；教师确认的最终分优先生效，AI 原分另行保留 |
| 围绕纸面教学 | 支持试卷导入、扫描答卷、打印训练卷，以及 Word、PDF 等材料导出 |
| 根据证据安排练习 | 结合考试作答结果、题库技能关联和题目难度选题；没有证据不等于学生不会 |
| 业务数据保存在本机 | 通过本地浏览器使用；调用 AI 时，必要的题目或答卷内容会发送给所选服务 |

## 核心功能

| 功能 | 可以完成的工作 | 主要入口 |
|---|---|---|
| 📝 考试准备 | 导入 DOCX / PDF、核对拆题、分析入库、本场赋分、确认样卷题框 | 考试配置 |
| 🔍 批改与复核 | 扫描归卷、AI 或人工批改、核对评分依据、教师改分与确认 | 考试批改 |
| 📊 成绩与报告 | 查看成绩、题目分析、错因与试卷评价；阅读班级与个人报告，导出成绩表 | 成绩中心 |
| 🎓 课堂讲评 | 按得分率分精讲、略讲、不讲，逐步揭示讲解与典型错解（含真实原卷），保存备课稿并导出独立 HTML | 成绩中心 → 课堂讲评 |
| 📚 题库管理 | 积累题目、查重、按章节与多维标签组合找题、维护标签和判定点 | 题库管理 |
| 🧩 班级组卷 | 手动选题或根据班级失分配题，共用试卷篮，整理后导出 Word / PDF | 组卷工作台 |
| 🎯 知识与训练 | 查看学情与知识结构，按学生和章节选题，生成个人、人工多人同卷或班级训练卷 | 知识与训练 |
| 📄 教学材料 | 导出刷题讲义、学生错题本和报告；在任务中心查看生成进度与结果 | 对应业务页面；本场考试文件在成绩中心“导出” |

判定点是判断一项作答是否达成的具体依据。考试为判定点赋分；训练只记录达成情况。

## 工作流程

![考试阅卷与知识训练流程：准备、归卷、复核、报告，以及诊断、出卷、回收、发布](docs/assets/readme-workflow.svg)

**考试阅卷**：创建考试 → 核对题目和评分依据 → 确认样卷题框 → 扫描归卷 → 批改与复核 → 查看成绩和报告。

**知识训练**：选择考试、章节与学生范围 → 查看作答证据和候选题 → 核对推荐草稿 → 打印训练卷 → 回收判定 → 教师复核并发布训练证据。

训练使用“达成、未达成、不确定、无法辨认”四种状态，结果按达成点数与总判定点数表达。发布的训练证据参与掌握度计算，不改变普通考试的分数、排名或教师最终分。讲义与错题本不产生训练证据。

具体操作和规则见 [考试阅卷](docs/product/GRADING.md) 与 [题库、组卷和训练](docs/product/KNOWLEDGE_AND_TRAINING.md)。以上图片为功能流程示意。仓库分享可使用 [Social preview 卡片](docs/assets/social-preview.png)（1280 × 640 像素）。

## 开始使用

### 使用完整便携包

完整便携包自带 Python 运行时和前端成品，目标电脑不需要另装 Python 或 Node.js。

1. 打开便携包文件夹，双击 [`运行.bat`](运行.bat)。
2. 浏览器自动打开后使用系统；也可以手动访问 [http://127.0.0.1:8035](http://127.0.0.1:8035)。
3. 在“设置 → 学生名单”中维护名单。需要使用 AI 时，在“设置 → AI 与数据”中配置账号和模型。
4. 从“考试配置”准备考试，或从“题库管理”导入题目。
5. 结束使用时运行 [`关闭系统.bat`](关闭系统.bat)。

### 使用 GitHub 源码

**源码需要先准备运行环境。** 仓库不随源码分发 `runtime/`、`frontend/dist/`、前端依赖或本机 `user_data/`。

| 运行条件 | 当前要求 |
|---|---|
| 操作系统 | Windows；维护命令使用 PowerShell 7 |
| Python 运行环境 | 启动脚本使用 `runtime/python/python.exe`；便携运行时基于 Python 3.12 |
| 前端构建 | Node.js 22.x 且 ≥ 22.18.0，或 Node.js ≥ 24.12.0；npm 11.8.0，以 [依赖声明](frontend/package.json) 为准 |
| 本地功能资源 | OCR 模型和 PDF 排版引擎等资源按便携运行环境准备；见 [打包说明](docs/maintenance/packaging.md) |

首次获取源码时，先按 [源码环境准备](docs/maintenance/source-setup.md) 创建启动脚本所需的 Python 运行时，并准备本地资源。已有运行环境时，在项目根目录安装前端依赖，再启动：

```powershell
cd frontend
npm ci
cd ..
.\运行.bat
```

源码启动时会检查前端：输入与产物未变化时复用上次成功构建，否则重新构建；构建失败会停止启动。前端开发方式见 [系统架构](ARCHITECTURE.md)。双击根目录 `打包.bat` 生成本人的完整便携包，输出位于 `output/releases/`；包可以包含现有数据和 API 密钥，不能直接公开分发。打包范围与维护工具见 [打包说明](docs/maintenance/packaging.md)。

### AI、数据与使用范围

- **AI 服务**：模型配置在设置页维护。实际调用费用取决于所选服务；人工批改不调用模型。
- **外部助手**：在 Codex 等软件中打开便携文件夹，可通过本机任务通道接收请求并交回模型结果，再由原业务流程校验和保存。操作见 [助手说明](docs/maintenance/assistant-operations.md)。Codex 登录状态不随包搬移。
- **数据保存**：日常启动把业务数据保存在本目录的 `user_data/`。备份、更新和打包前，分别查看 [存储与备份](docs/maintenance/storage-policy.md) 和 [打包与更新](docs/maintenance/packaging.md)。
- **模型发送**：AI 功能会发送必要的题干、答案、答卷文字或图片。服务商的数据处理规则由所选服务决定，详见 [安全与诊断](docs/security/SECURITY.md)。
- **运行范围**：应用按本机单用户设计，只监听 `127.0.0.1`，没有应用内登录或角色控制，不应直接作为公网服务部署。
- **对外分享**：从教师工作目录生成的完整包可能包含真实业务数据和模型密钥。对外分发须使用不含真实数据的隔离目录，见 [打包说明](docs/maintenance/packaging.md)。

班主任工作台是独立应用。本项目不提供其接口，也不与其自动同步学生名单、成绩或题库。

## 技术与结构

系统使用 FastAPI + Vue + SQLite。考试阅卷与题库训练分别维护数据，通过集成层的只读能力、稳定标识和快照协作。运行方式、目录职责和代码入口统一见[系统架构](ARCHITECTURE.md)；术语见[业务词汇](CONTEXT.md)。

## 文档导航

| 文档 | 何时阅读 |
|---|---|
| [考试阅卷](docs/product/GRADING.md) | 准备考试、扫描、批改、复核、成绩与报告 |
| [题库、组卷与训练](docs/product/KNOWLEDGE_AND_TRAINING.md) | 查题目管理、选题、掌握度、打印与训练回收规则 |
| [AGENTS.md](AGENTS.md) | 代理开始开发：范围、协作、授权、验证规则 |
| [ARCHITECTURE.md](ARCHITECTURE.md) | 查运行方式、模块连接、数据归属、模型通道与代码入口 |
| [CONTEXT.md](CONTEXT.md) | 评分、判定点、掌握度等业务术语不明确时 |
| [安全与诊断](docs/security/SECURITY.md) | 涉及模型发送、本机数据、日志或部署边界时 |
| [存储与备份](docs/maintenance/storage-policy.md) | 查文件保留、备份范围、归档与去重时 |
| [打包与更新](docs/maintenance/packaging.md) | 制作便携包、升级、回退或数据库迁移时 |
| [便携包使用](docs/maintenance/portable-guide.md)、[外部助手操作](docs/maintenance/assistant-operations.md) | 搬到新电脑后启动、升级，或让对话式助手处理模型任务时 |
| [更新日志](CHANGELOG.md) | 查版本的功能变化、修复与升级条件 |
| [源码环境准备](docs/maintenance/source-setup.md) | 首次从 GitHub 获取源码，准备 Python、前端和本地资源时 |
| [参与维护](.github/CONTRIBUTING.md) | 报告问题、提出改进建议或准备 PR 时 |
| [测试](docs/testing/README.md) | 选择针对性测试或合成环境验收入口，或判断是否需要新增测试时 |
| [训练维护实验](docs/maintenance/training-experiments.md) | 运行掌握度前向检验、训练卷适配实验或推荐算法前后对比时 |
| [调查与待办](docs/requests/README.md) | 查看仍有用途的调查、未完成事项与未接入的实验原型 |
| [样式](docs/ui/STYLE.md) | 修改页面视觉与通用交互时 |
| [Word 与 LaTeX 排版调查](docs/requests/question-bank-latex-layout-evaluation-20261002.md)、[一手项目来源](docs/requests/latex-question-bank-primary-sources-20261002.md) | 查 PDF 导出方向、题型实排证据、外部参考与尚未验证的范围 |
| [训练推荐性能方案调查](docs/requests/training-recommendation-performance-options-20261004.md)、[方案图](docs/requests/training-recommendation-performance-options-20261004.html) | 查开源优化方法、现有模块复用候选及尚未实施的建议 |

产品文档记录业务规则，架构记录连接方式，代码与配置提供具体实现。维护时按当前任务查阅，不要求每次通读；发现不一致时核对实现和用户需求，修正文档，不能为迁就过期文字修改正常功能。

文档引用检查可在已准备 Python 运行环境的项目根目录执行：

```powershell
& .\runtime\python\python.exe tools\check_documentation.py
```

## 使用与再发布

仓库目前未设置项目许可证。第三方代码和资源保留各自的使用条件。公开安装包发布前，需要先核对授权，并在不含真实数据和模型配置的环境中制作和验收；当前私有打包脚本的产物不能直接作为公开安装包。

业务与页面测试按本次改动选择，入口见 [测试与人工验收](docs/testing/README.md)。
