# AI 服务商接入与严格 JSON 输出调查

2026 年 12 月 2 日调查了三个开源项目的服务商配置，并核对了各家接口的严格 JSON、图片和推理档位。项目据此在现有「添加服务」接入十一家预置和自定义接口。本文保留调查时的对照与选型理由，当前操作见[考试阅卷设置](../product/GRADING.md#设置与原卷保留)。各家真实账号的可用型号、中转商兼容性和实际阅卷质量仍需用对应渠道验证。

## 三个开源应用怎样接入服务商

抽查了桌面对话应用 Cherry Studio、工作流平台 Dify 和编程助手 Cline。3 个样本都提供常用服务商入口，也保留手填兼容接口的入口。其中两个随应用提供配置，Dify 允许按需安装官方维护的插件。整个开源行业采用这种做法的比例仍未知。

| 项目 | 选常用服务商时 | 现有列表没有所需模型或服务商时 |
|---|---|---|
| Cherry Studio | 官方称内置 60 多个服务商连接模板，包括 OpenAI、Anthropic、Gemini、DeepSeek、智谱和硅基流动。选中后已有默认地址，可填自己的密钥并获取模型列表。 | 已连接的服务商可以手填模型 ID。新服务可以另建配置，填写兼容 OpenAI、Anthropic 或 Gemini 的接口地址。[服务商配置](https://cherryai.com/docs/zh-cn/pre-basic/providers/) · [自定义服务商与手填模型](https://cherryai.com/docs/zh-cn/pre-basic/providers/zi-ding-yi-fu-wu-shang/) |
| Dify | 自托管版在「集成 → 模型供应商」或市场安装插件。Dify 团队发布了 OpenAI、Anthropic、Gemini、DeepSeek、通义等服务商插件。[自托管配置](https://docs.dify.ai/zh/self-host/use-dify/workspace/model-providers) · [官方插件市场及发布者](https://marketplace.dify.ai/plugins) | 对允许添加模型的插件，可以在供应商卡片下补录模型和凭据。要接自建服务或第三方兼容接口，可安装官方 OpenAI-API-compatible 插件，填模型名、接口地址和相应密钥。[兼容插件配置](https://marketplace.dify.ai/plugin/langgenius/openai_api_compatible) |
| Cline | 可直接用自己的密钥连接 OpenAI、Anthropic、Gemini、DeepSeek、OpenRouter 等服务商。[官方支持范围](https://cline.bot/pricing) | 「OpenAI Compatible」入口允许填写服务地址、密钥，选择或手填该服务实际提供的模型 ID。[兼容接口配置](https://docs.cline.bot/provider-config/openai-compatible) |

**手填模型**解决的是“已经连上这个服务，还要用它提供的另一个模型”。**自定义接口**解决的是“请求应发到哪里，用什么协议”。要向新地址发送请求，客户端和接口方必须使用同一种协议。同一个模型经官方接口或第三方网关提供时，要分别看对应接口支持哪些功能。[Cherry Studio 自定义服务商](https://cherryai.com/docs/zh-cn/pre-basic/providers/zi-ding-yi-fu-wu-shang/) · [Cline 兼容接口配置](https://docs.cline.bot/provider-config/openai-compatible)

## 服务商列表能说明什么

能连接服务商是一层。阅卷还要判断它能否按指定字段返回结果。例如，规则要求 `score` 必填且为数值，`{"score":"八分"}` 仍是可解析的 JSON，却未满足字段类型要求。服务商列表可以证明项目提供了连接方式，严格输出要检查所选接口和模型实际接受的请求格式。[OpenAI 对 JSON 模式与结构化输出的说明](https://developers.openai.com/api/docs/guides/structured-outputs)

Dify 的 OpenAI 兼容插件给出了具体例子。在 Chat Completions 分支，旧配置标为 `supported`、工作流要求 `json_schema` 时，插件把字段规则放入系统提示，再将请求改成 `json_object`。源码把原生 `json_schema` 保留给显式选择该能力的配置。Dify 的工作流文档也说明，模型缺少原生支持时，即使提示中附有规则，回复仍可能不匹配，节点会失败。[插件请求构造源码](https://github.com/langgenius/dify-official-plugins/blob/main/models/openai_api_compatible/models/llm/llm.py#L640-L663) · [Dify 结构化输出说明](https://docs.dify.ai/zh/cloud/use-dify/nodes/llm)

Python 调用库 LiteLLM 把“接受输出格式参数”和“这个服务商的这个模型支持 JSON Schema”列为两项查询。这里值得借鉴的是按服务商和模型记录能力，再用业务所需的输入和结构核对。[LiteLLM 能力查询](https://docs.litellm.ai/docs/completion/json_mode)

## 改造前的阅卷系统

「AI 服务」已经能保存多个服务账号。教师在「添加服务」填写名称、地址和密钥，然后为「批改试卷」和「题库资料、评分标准与报告」分别选账号、填模型名。只有 OpenAI 官方地址下已登记的型号会列出可选思考强度。第二组也会处理图片，例如训练回收批改会发送作答页面。保存账号只写本机配置。[设置页](../../frontend/src/views/ModelProfilesView.vue) · [考试阅卷设置](../product/GRADING.md#设置与原卷保留) · [训练回收请求](../../backend/training_assessment/adapters.py)

所有服务共用 OpenAI Responses 的请求写法。每个业务提供一份 JSON Schema，规定回复必须有哪些字段、各字段允许什么值。请求统一把它放在 `text.format`，要求严格输出，并设置 64,000 token 的输出上限。本机收到第一份回复后，再用该任务的结构检查。解答题逐点结果中有评分点编号、达成情况、得分和作答证据。题库分析还用到候选值、数值范围和其他位置定义的结构。一个只会返回简单 JSON 的聊天示例，覆盖不到这些条件。[实际发送](../../backend/llm/gateway.py) · [本机结构校验](../../backend/llm/structured_output.py) · [解答题返回结构](../../backend/scan_grading/scoring_prompt_rules.py) · [题库分析返回结构](../../question_bank/training_criteria/analysis.py)

本次运行了仓库已有的模拟请求用例。1 次带图、3 次纯文字请求都发往各自地址的 `/responses`，都带严格结构和 64,000 输出上限。模拟服务返回 404 时，没有尝试另一个接口。服务返回合法 JSON 但多出一个字段时，程序保留原回复并报格式错误。缺少所需结构的输入则在发出前被拦下。该用例通过，真实模型调用 0 次。[网关模拟用例](../../tests/test_llm_gateway.py)

## 哪些服务可以共用 Responses 写法

11 月 30 日的调查比较了 12 家厂商或平台。本次复核与配置选型直接相关的接口，关注厂商是否约束**最终回复正文**。普通 JSON 只保证文本能被解析，严格工具调用约束的是传给工具的参数。阅卷要从最终回复中按规定字段取出各评分点的结果。[上次的逐厂商调查](ai-prompt-experiment-diagnosis-and-plan-20261130.md) · [OpenAI 正文结构与 JSON 模式](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=responses) · [Claude 正文与工具参数](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)

| 服务或接口 | 官方文档与本项目的关系 | 一手依据 |
|---|---|---|
| OpenAI、xAI（Grok）、火山方舟（豆包）、月之暗面（Kimi） | 四家都为 Responses 的 `text.format` 列出同层的 `type`、`name`、`schema` 和 `strict`。适合先复用现有发送代码。具体型号能否同时处理答卷图片、本项目的完整结构和 64,000 输出上限，还要逐项验证。 | [OpenAI](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=responses) · [xAI](https://docs.x.ai/developers/model-capabilities/text/structured-outputs) · [火山方舟](https://docs.volcengine.com/docs/ark/responses-api-structured-output?lang=zh) · [Kimi 请求定义](https://platform.kimi.com/docs/openapi.json) |
| OpenAI Chat Completions 兼容服务 | 这套接口把结构放在 `response_format.json_schema`，常见地址以 `/chat/completions` 结尾。「兼容 OpenAI」还需指明具体接口，才能判定能否复用。 | [OpenAI Chat 参数](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create) |
| Google Gemini、Anthropic Claude 的原生接口 | 以 Gemini 的 `generateContent` 为例，JSON 类型和结构分别写在 `generationConfig.responseMimeType` 和 `generationConfig.responseJsonSchema`。Claude Messages 把结构写在 `output_config.format`。接原厂时还要处理各自的图片写法、返回正文、停止原因和用量字段。 | [Gemini generateContent](https://ai.google.dev/api/generate-content) · [Gemini 结构化输出](https://ai.google.dev/gemini-api/docs/structured-output) · [Claude 结构化输出](https://platform.claude.com/docs/en/build-with-claude/structured-outputs) |
| 阿里云百炼千问 | `qwen4-max` 和 `qwen3.8-flash` 的 Chat 纯文字请求支持严格 Schema。百炼说明多模态输入会退回普通 JSON，系统拦截该线路的带图任务。前者提供关闭、低、高、更高四种实际效果，后者提供关闭、低、中、更高。默认使用百炼北京公共兼容地址，也可填写自己的业务空间专属地址。 | [结构化输出与多模态限制](https://docs.bailian.console.aliyun.com/zh/model-studio/qwen-structured-output) · [思考档位与参数](https://help.aliyun.com/zh/model-studio/qwen-api-via-openai-chat-completions) · [北京接入地址](https://help.aliyun.com/zh/model-studio/beijing-access-information) |
| 智谱 GLM | `glm-5.4`、`glm-5.3-flash` 接受图片，`glm-5.3` 仅接受文字。三款均有低、高、最高三档。智谱的结构化输出指南把字段要求写入提示，由调用方按 Schema 验证。其文字请求型号表包含 GLM-5.4 与 GLM-5.3，系统对这两款的纯文字任务加 `json_object`。Flash 属于视觉接口，和带图请求一样，由提示指定完整结构。所有型号均只接受合格的首份回复。 | [智谱结构化输出](https://docs.bigmodel.cn/cn/guide/capabilities/struct-output) · [Chat 请求参数](https://docs.bigmodel.cn/api-reference/模型-api/对话补全) · [GLM-5.4](https://docs.bigmodel.cn/cn/guide/models/glm-5.4) · [GLM-5.3-Flash](https://docs.bigmodel.cn/cn/guide/models/vlm/glm-5.3-flash) · [GLM-5.3](https://docs.bigmodel.cn/cn/guide/models/text/glm-5.3) |
| DeepSeek 原厂 | Responses 参数说明承诺按所给 Schema 生成正文，列出 `type`、`name`、`schema`。该处未列 `strict`，当前四字段原样发送的结果待核实。 | [DeepSeek Responses 参数](https://api-docs.deepseek.com/zh-cn/api/create-response/) |

即便两家都能接收结构，它们约束的细节也可能不同。例如题库分析要求置信度在 0 到 1 之间。Claude 的文档说明，部分 SDK 帮助方法会把服务端不支持的数值上下限改成文字说明，再在本机检查原约束。因此需要拿实际业务结构核验每个拟支持的模型，区分由服务端保证的条件和本机收到回复后才能发现的问题。[题库分析结构](../../question_bank/training_criteria/analysis.py) · [Claude 对不支持约束的处理](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)

## 调查时建议的接入顺序

预置表按具体型号登记有效档位。例如火山方舟把部分型号的 `xhigh` 和 `max` 映射到 `high`，页面给这些型号显示四个不同效果的选择。Gemini、Claude、Kimi 和 Grok 也各有自己的档位。维护型号时可核对各家说明。[OpenAI](https://developers.openai.com/api/docs/guides/reasoning) · [Gemini](https://ai.google.dev/gemini-api/docs/thinking) · [Claude](https://platform.claude.com/docs/en/build-with-claude/effort) · [豆包](https://docs.volcengine.com/docs/ark/responses-api-deep-thinking?lang=zh) · [Kimi](https://platform.kimi.com/docs/guide/kimi-k3-1-pro-quickstart) · [DeepSeek](https://api-docs.deepseek.com/api/create-response/) · [Grok](https://docs.x.ai/developers/model-capabilities/text/reasoning)

1. **先改现有的「添加服务」。** 教师选服务商、填自己的密钥，系统预填官方地址。在现有两行任务中选常用模型，也允许手填新型号或部署名。「自定义（Responses 兼容）」继续用于中转和本地服务。旧账号按已有地址和 Responses 写法读取，无需重填。以 OpenAI 为参照，豆包和 Kimi 各优先核验一个具体型号，Grok 可沿用同一办法。同协议的品牌可共用一份预置表，页面与发送请求时读取同一份能力说明。[当前账号和任务绑定](../../backend/llm/api_profiles.py) · [设置页](../../frontend/src/views/ModelProfilesView.vue)
2. **选模型时说明它能做哪些任务。** 按实际服务地址、型号及输入类型分别记录纯文字和带图的严格输出、允许的输出上限和思考档位。为能力注明依据，例如「官方文档支持」「本项目已用样卷验证」或「尚未核实」。对于中转，即便模型名与原厂一样，也按这条线路判断。混合任务组可提示「纯文字可用，带图任务不适用」。已知不支持的请求在发送前说明原因，未知自定义线路沿用现有调用方式。保存账号免费，不在后台发题试探接口。[已有思考档位规则](../../backend/llm/policy.py) · [百炼多模态限制](https://help.aliyun.com/zh/model-studio/qwen-structured-output)
3. **需要另一种接口时，在现有共用调用处接入。** 例如确定要用 Gemini 原厂，就在既有模型传输代码里处理其图片、结构和返回，并让现有调用记录读到实际模型、用量及停止原因。考试与题库都经这个出口，单改设置页或只改阅卷模块无法同时生效。业务继续提供同一份字段要求，本机据此验收。格式失败走现有失败或复核流程，已有回执继续用于恢复。一次已确认的请求不为探测兼容性自动换协议、降为普通 JSON 或追加付费调用。[共用传输代码](../../backend/llm/transport.py) · [调用、回执与恢复](../../ARCHITECTURE.md#模型与文档通道)

首批接入的验收应覆盖纯文字题库分析、带合成答卷图片的解答题批改，以及模拟服务故意返回缺字段或截断正文三种情况。核对正常结果能进入原业务流程，异常结果能保留原回复和失败原因。逐次核对实际发送次数，总数应在教师确认的上限内。已知不支持的输入应在发送前给出原因，实际发送 0 次。模拟服务可以免费验证这些程序行为。具体厂商的带图能力和阅卷质量，需要另行授权后用无学生信息的样例实测。[仓库测试范围](../testing/README.md) · [模型发送与回执边界](../security/SECURITY.md)

## 腾讯混元、百度文心及其他国内服务的官方接口

本节按 2026 年 12 月 2 日的国内官方接口核对。系统每次给模型一份字段规则（JSON Schema），例如要求每个评分点都有编号和得分。下表记录文档支持的调用方式。核对期间真实模型请求为 0 次，尚未测得这些型号在答卷上的识别或评分质量。

| 国内服务与型号 | 可以核实的输入与输出 | 请求参数 |
|---|---|---|
| 腾讯云 TokenHub 广州的混元 `hy4`、`hy4-flash` | 两款都列有图片理解、结构化输出，最大输出为 64K token。腾讯另有 HY4 的图片输入和按字段返回正文的示例。 | 国内地址为 `https://tokenhub.tencentmaas.com/v1`。在 `/chat/completions` 的 `response_format.json_schema` 内发送 `name`、`schema`、`strict: true`。请求可设 `max_tokens: 64000`。两款模型的 `reasoning_effort` 均支持 `high`（默认）和 `no_think`（关闭）。[型号能力与输出上限](https://cloud.tencent.cn/document/product/1823/130051) · [国内地址与调用示例](https://cloud.tencent.cn/document/product/1823/132252) · [Chat 参数](https://cloud.tencent.cn/document/product/1823/135872) · [思考档位](https://cloud.tencent.com/document/product/1823/131208) |
| 百度千帆的文心 `ernie-5.5-flash-preview`、`ernie-light-dt-1.0` | 两款都列在文本结构化输出支持名单。最大输出分别为 1M 和 128K token。千帆的严格输出示例含必填字段、数组和嵌套结构引用。 | 国内地址为 `https://qianfan.baidubce.com/v2`。在 `/chat/completions` 发送同一组 `response_format.json_schema` 字段，可设 `max_tokens: 64000`。两款均默认开启思考，接受 `thinking.type` 开关。5.5 Flash 的 `reasoning_effort` 有 `low`、`medium`、`high` 三档，默认 `high`。Light DT 有 `low`、`high`、`max` 三档，默认 `max`。[结构化输出型号与示例](https://cloud.baidu.com/doc/qianfan-docs/s/6m8r1x5hz) · [型号与输出上限](https://cloud.baidu.com/doc/qianfan/s/rmh4stp0j) · [请求参数](https://cloud.baidu.com/doc/qianfan-api/s/wmwbl48n4) |

**文心的带图边界。** 百度视觉接口把 `response_format` 的适用型号列到了具体系列。文心 4.5 Turbo VL 和其 32K 版均已于 2026 年 10 月 29 日退役，4.5 VL 28B 和 4.5 8K Preview 也已退役。该字段名单未列出表中的两款新文心，因此它们在本次调查中仅作为纯文字任务的候选。[百度视觉请求参数](https://cloud.baidu.com/doc/qianfan-api/s/ymwbl48ky) · [百度退役型号与日期](https://cloud.baidu.com/doc/qianfan/s/zmh4stou3)

**MiniMax。** 国内地址为 `https://api.minimax.cn/v1`。`MiniMax-M3.1-Flash` 和 `MiniMax-M3` 的 Chat 接口接受图片，单次最大输出 524,288 token。M3.1 Flash 强制开启思考，深度从 `low` 到 `max` 共五档。两款的 Chat 请求定义未列 `response_format` 或指定工具选项，Responses 的正文字段 `text.format.type` 只列 `text`，Responses 和 Messages 的工具选择均只列 `auto`。这些接口的文档不足以确认单次请求能按阅卷字段返回正文或指定工具的参数。[国内地址与模型输入](https://platform.minimax.cn/docs/api-reference/text-openai-api.md) · [Chat 完整请求定义](https://platform.minimaxi.com/docs/api-reference/text-chat-openai.md) · [Responses 格式定义](https://platform.minimax.io/docs/api-reference/responses-create.md) · [Messages 工具选择](https://platform.minimaxi.com/docs/api-reference/text-chat-anthropic)

**小米 MiMo。** 国内地址为 `https://api.xiaomimimo.com/v1`。`mimo-v2.6-pro` 和 `mimo-v2.6-flash` 支持图片，最大输出 128K token。结构化输出教程使用 `json_object`，字段由提示词描述。Chat 和 Responses 对指定工具的设置都会按 `auto` 处理，由模型决定是否调用。即使开启本机校验，也可能在收到首份回复后发现缺少所需字段。[型号及输出上限](https://mimo.mi.com/docs/zh-CN/quick-start/summary/model) · [国内地址与结构化输出示例](https://mimo.mi.com/docs/zh-CN/quick-start/usage-guide/text-generation/structured-output) · [Chat 工具选择](https://mimo.mi.com/docs/zh-CN/api/chat/openai-api) · [Responses 工具选择](https://mimo.mi.com/docs/zh-CN/api/chat/responses-post)

**硅基流动。** 聚合平台的国内 Chat 地址为 `https://api.siliconflow.cn/v1/chat/completions`。接口文档将 `json_schema` 限定为支持该功能的模型。JSON 模式教程对具体型号演示的是 `json_object`。本次查到的资料不足以把平台上的某一预置型号、图文输入、严格字段规则和 64,000 token 输出上限同时对应起来。[Chat 格式说明](https://docs.siliconflow.cn/docs/api/chat-completions-post) · [JSON 模式示例](https://docs.siliconflow.cn/docs/userguide/guides/json-mode)
