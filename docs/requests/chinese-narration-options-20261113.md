# 中文男声旁白方案核查

用途：为阅知教学成果视频更换男声，改善语气、断句和多音字。核查日期：2026-11-13。本文件记录资料结论及在线演示的实际验证。用户已明确停止本机模型方案；本次只使用已取得的在线男声音频和普通音视频编辑。

## 选择建议

优先试 Qwen3-TTS 1.7B CustomVoice 的 `Uncle_Fu`：它提供现成中文男声，便于保持整片音色一致。若关键字仍读错，CosyVoice 3 的拼音 token 纠音路径更明确。Fish S2-Pro 的环境较重，不作为本次首选。这里的排序依据接口与部署条件，实际自然度需要同稿试听。

| 项目 | 中文男声与语气 | 读音控制 | 本机条件 |
| --- | --- | --- | --- |
| Qwen3-TTS 1.7B CustomVoice | `Uncle_Fu` 为低沉、温和的中文男声；`Dylan` 为年轻北京男声。`instruct` 接受语气、语速等自然语言说明。 | 官方生成接口提供正文与风格指令；已查文档未给出拼音词典、SSML 音素或逐字强制声调接口。不能把文字提示当成硬纠音。 | 官方建议独立 Python 3.12 环境。示例使用 CUDA；Windows CPU 的速度和稳定性本次未验证。 |
| Fun-CosyVoice3-0.5B-2512 | 可用参考音频固定男声音色，支持指令和呼吸标记。现成 `中文男` 音色示例属于旧版 300M Instruct，不应套到 3.0。 | 有官方 pronunciation inpainting 示例和专用中文声母、带调韵母 token。 | 官方 Python 3.10；源码有无 CUDA 的 CPU 路径，依赖为 Windows 配置了 CPU ONNX Runtime。仍需实测依赖安装和速度。 |
| Fish S2-Pro | 可用参考音频保持音色，并用行内指令控制情绪；未给参考时音色可能随机。 | 本次查到的官方接口未给出中文多音字强制读音字典。 | 官方安装文档列 Linux/WSL；S2-Pro 支持 CPU，GPU 路径要求至少 24 GB 显存。 |

来源：[Qwen 音色与调用文档](https://github.com/QwenLM/Qwen3-TTS#custom-voice-generate)、[Qwen 推理接口](https://github.com/QwenLM/Qwen3-TTS/blob/main/qwen_tts/inference/qwen3_tts_model.py)、[CosyVoice 示例](https://github.com/QwenAudio/CosyVoice/blob/main/example.py)、[CosyVoice CPU 回退](https://github.com/QwenAudio/CosyVoice/blob/main/cosyvoice/cli/cosyvoice.py)、[CosyVoice Windows 依赖](https://github.com/QwenAudio/CosyVoice/blob/main/requirements.txt)、[Fish 安装](https://speech.fish.audio/install/)、[Fish 推理](https://speech.fish.audio/inference/)。

## “原卷”的纠音写法

CosyVoice 3 官方 hotfix 示例将“给”替换为 `[j][ǐ]`。其 tokenizer 明确注册了 `[j]` 与 `[uàn]`。因此，可在合成专用正文中试用 `原[j][uàn]`，字幕仍保留“原卷”。这是根据官方示例与词表得到的写法，发声效果尚未试听；不要写成没有注册依据的 `[juan4]` 或 `[juàn]`。

来源：[官方 hotfix 示例](https://github.com/QwenAudio/CosyVoice/blob/main/example.py#L79)、[CosyVoice3Tokenizer 词表](https://github.com/QwenAudio/CosyVoice/blob/main/cosyvoice/tokenizer/tokenizer.py#L261)。

## 可执行接口与样片方案

Qwen 选定 `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` 后，本地接口形式如下，仅用于说明。实际生成使用用户已授权的 Qwen 官方 Hugging Face 在线演示，没有在本机运行该模型。

```python
wavs, sr = model.generate_custom_voice(
    text="原卷、给分理由与评分步骤放在一起，教师可以直接核查。",
    language="Chinese",
    speaker="Uncle_Fu",
    instruct="用标准普通话自然讲解。语气沉稳、亲切，像教师向同行介绍自己的实践。按语义轻重停顿，避免逐字等速朗读。"
)
```

CosyVoice 3 的调用入口是 `AutoModel(model_dir=...)`，再用 `inference_instruct2(tts_text, instruct_text, prompt_wav, stream=False)`；其中 `prompt_wav` 应为合适且允许使用的男声参考音频。官方指令字符串使用 `You are a helpful assistant. ...<|endofprompt|>` 格式。依据：[模型卡](https://huggingface.co/FunAudioLLM/Fun-CosyVoice3-0.5B-2512)、[指令示例](https://github.com/QwenAudio/CosyVoice/blob/main/example.py#L72)。

建议用一段 20—30 秒样片检验四项：`原卷/答卷/阅卷` 的卷均读 juàn；`重新` 的重读 chóng；数字与“AI”读法清楚；枚举、转折、结句的停顿有区别。先按完整语义句生成，随后按场景匹配时长，避免将每个词切成孤立片段。

## 官方演示入口状态

- [Qwen 官方 Hugging Face Space](https://huggingface.co/spaces/Qwen/Qwen3-TTS) 提供 `generate_custom_voice(text, language, speaker, instruct, model_size)`，支持 `1.7B`、`Chinese`、`Uncle_fu`。已取得一段试听及 33 段旁白中的前 10 段；登录免费账号后，页面仍提示当天 ZeroGPU 额度已用尽。剩余 23 段尚未生成。[演示源码](https://huggingface.co/spaces/Qwen/Qwen3-TTS/blob/main/app.py)
- [Qwen 官方 ModelScope 演示](https://modelscope.cn/studios/Qwen/Qwen3-TTS) 由 Qwen README 直接链接；本次未验证生成可用性。
- [CosyVoice 3 官方演示页](https://funaudiollm.github.io/cosyvoice3/) 是可试听的样例展示。README 写明已发布 ModelScope Gradio Space，但本次没有核实到可匿名调用的准确入口。
- 本机普通权限网络请求对 Hugging Face 域名出现 DNS 失败；这次只读核查未解决该网络条件。

## 男声精修样片

Qwen 样片文件：`output/teaching-achievement-voice-v5-20261113/阅知_男声精修样片_20261113.mp4`。时长 42.67 秒，1920×1080，30 帧/秒。使用前六句男声，缩短三处过长的低音量停顿，保持原说话速度和音高，并按新句长调整原画面与原字幕。保留《The Discovery》，同步三组点击与面板音效。

## 完整视频使用的配音

成片使用豆包网页的「温暖阿虎」男声。用户明确授权向豆包提交 33 句旁白正文。豆包回复与原稿逐字匹配，忽略空格和换行。使用 Windows 的进程音频回录保存网页播放器的声音，保留 33 句的原始语速和停顿。按新的录音时间调整画面、单层字幕和 20 个音效。背景音乐为用户提供的《The Discovery》。

成片位于 `output/teaching-achievement-voice-v5-20261113/阅知_教学成果申报介绍_豆包男声版_20261113.mp4`，时长 182.43 秒，1920×1080，30 帧/秒。

验证：成片完整解码通过，共 5473 帧，未检出黑场。抽查了片头、评分演示、数据图、家长反馈和片尾。各句区间内旁白平均功率比音乐高至少 13.35 dB，成片真峰值为 −5.84 dBTP。“原卷”第二个音节的基频曲线呈下降趋势，读音和自然度待耳听确认。

测试：未改；本次是配音与视频素材制作，不修改应用功能。

文档：本记录包含 Qwen 样片及豆包完整版的来源和验证范围。
