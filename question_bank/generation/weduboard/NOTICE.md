# WeduBoard 数学命题适配

Copyright (c) 2026 WeduBoard. All rights reserved.

来源 [wy51ai/weduboard](https://github.com/wy51ai/weduboard/tree/7cdebf2685fe8971cad4a403a05532166745bc2a)，提交 7cdebf2685fe8971cad4a403a05532166745bc2a。保留上游 [AGPL-3.0](LICENSE) 及[双重授权说明](https://github.com/wy51ai/weduboard/blob/7cdebf2685fe8971cad4a403a05532166745bc2a/COMMERCIAL-LICENSE.md)。本地移植，未对外发布。分发或提供网络服务前按适用许可履行相应义务。

2026-12-18 移植范围

- 从 server/src/prompts.ts、shared/subjects.ts、harness/verifiers.ts 提取数学分支及验题模板。保留原文、插入点和数学规则。界面方向与提示来自 web/src/cards/branchPresets.ts。
- 以 Python 适配 server/src/shared/typeMix.ts、harness/questionLoop.ts、llm.ts 和 schemas.ts 的逐题消息、解析和校验。只接受数学分支。脱敏后的错因写进教学目标。验题延后至采用，按预算修复，缺图转教师处理。
- 题库、发布、白板持久化、任务、费用、学情和标签由阅知负责。

2026-12-19 数学绘图适配

- figure 目录的 expr.ts、geometry.ts、index.ts、spec.ts 来自同一提交的 server/src/figure。render.ts 源自 web/src/figures/ai/render.ts，保留数学绘制部分，在本地用 Node.js 和 @napi-rs/canvas 提供画布。调整了模块引用、构造函数、刻度字号与范围保护。run.mjs 只接受数学图元。
- prompt.json 取自 server/src/prompts.ts 的 FIGURE_SYSTEM、FIGURE_DSL、SAFETY、PARENT_FIGURE_HINT 和 shared/subjects.ts 的数学提示，去掉非数学段落。Python 适配 figureUserText、请求与校验流程，题干图请求省略参考答案与解析。几何矛盾和题图多余数值经修正仍存在时转为待补图。
