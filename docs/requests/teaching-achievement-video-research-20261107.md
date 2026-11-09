# 教学成果展示视频项目调研

调研日期：2026-11-07。用途：为本届基础教育教学成果奖的可选视频选择制作工具。按本任务提供的通知规格，成片须为MP4、不超过10分钟和500MB、1920×1080、每秒至少25帧；建议实际制作3—5分钟。本轮仅调研，尚未安装软件、录制或生成视频，也未调用外部模型、上传学生资料。本机运行效果待制作阶段验证。

## 选择结论

建议用OpenScreen录制真实界面，由教师录旁白，先用其本地字幕功能并人工校对。Codex负责分镜、讲解稿、文字标注与导出核对。确需展示教学环节关系时，可加入Motion Canvas制作的短流程动画。Remotion的官方代理工作流最完整，适合精细合成，但本次应先确认制作主体的许可资格。VideoCaptioner作为字幕精修和配音的备选，不必同时安装全部工具。

本次区分三类工作：真实录屏保留实际按钮、页面和操作结果；流程动画解释已确认的教学环节；通用文生视频生成装饰性画面。以下四个项目主要解决前两类及字幕。基于制作机制的判断是：实际页面直接使用录屏，新增中文采用字体排版，可以减少重绘界面和中文字形错误。通用文生视频适合无文字背景，真实功能和学习变化由已核实素材表达。

## 四个项目的适用性

### OpenScreen：首选真实界面演示

当前应看[getopenscreen/openscreen](https://github.com/getopenscreen/openscreen)。原作者的[siddharthvaddem/openscreen](https://github.com/siddharthvaddem/openscreen)已于2026年10月17日归档，其首页直接指向续作。续作沿用MIT许可证，提供Windows、macOS和Linux版本。已核实[v2.2.2发布资产](https://github.com/getopenscreen/openscreen/releases/tag/v2.2.2)包含Windows x64和ARM64安装包，发布时间为2026年11月4日（UTC）。

它能录指定窗口，添加自动缩放、鼠标强调、箭头和文字，并导出MP4。自动缩放依据实际点击位置，无需模型；[字幕转录可在本机完成](https://getopenscreen.com/docs/ai-editing/)，首次需要下载模型。录制、字幕及导出无需账号或模型供应商。另有可选的AI剪辑聊天功能，接入外部模型后按供应商规则使用。

本次适合录“查看作答—教师复核—打开学情—安排后续学习”的真实操作。项目仍在快速开发，官方提示项目格式和自动化接口可能变化；制作时应固定版本，先试录并导出30秒，再录完整素材。此建议针对录制稳定性，不涉及修改阅卷系统。

### Remotion：有条件推荐的精细合成

Remotion把图片、录屏、文字、音频和动画按时间线合成视频，可在[Windows x64本机渲染](https://www.remotion.dev/docs/miscellaneous/chrome-headless-shell)。其[官方Agent Skills](https://www.remotion.dev/docs/ai/skills)明确支持Codex，覆盖创建项目、动画排版、预览和导出；[技能仓库](https://github.com/remotion-dev/skills)属于remotion-dev组织。适合由Codex维护统一片头、字幕和章节卡，教师只确认内容与节奏。[当前稳定版](https://github.com/remotion-dev/remotion/releases/tag/v4.0.541)于2026年11月5日发布。

它采用自定义许可。当前[许可FAQ](https://www.remotion.dev/docs/license/faq)列有个人和总人数不超过3人的主体等免费资格；总人数按相关主体人员计算，不能只数视频编辑者。教育机构不自动享有非营利豁免，需其书面许可。本次须按教师个人或学校实际拥有、控制项目的情况核验。软件许可、外部配音模型及付费素材分别核算，不预设全部免费。

### Motion Canvas：免费流程动画备选

[Motion Canvas](https://github.com/motion-canvas/motion-canvas)采用MIT许可证，擅长让线条、节点、图表与旁白同步，适合用10—20秒说明已确认的教学环节关系。它的[官方定位](https://motioncanvas.io/docs/)是信息型矢量动画，运行方式为Node项目加浏览器编辑器；若采用，应由Codex在Windows准备项目，教师看预览。它不负责真实屏幕录制。

官方提供[FFmpeg导出器](https://github.com/motion-canvas/exporters)，可把动画转为视频。仓库未归档，最新正式版仍为2024年12月的[v3.17.2](https://github.com/motion-canvas/motion-canvas/releases/tag/v3.17.2)，发布节奏较慢。本次建议仅用来补充一小段流程解释，避免为几分钟成果片搭建复杂动画工程。本地动画和导出不要求调用生成模型。

### VideoCaptioner：中文字幕和配音备选

真正仓库是[WEIFENG2333/VideoCaptioner](https://github.com/WEIFENG2333/VideoCaptioner)，许可证为GPL-3.0。它提供字幕生成、校对、合成及配音。最新[v1.4.2](https://github.com/WEIFENG2333/VideoCaptioner/releases/tag/v1.4.2)提供Python安装包和源码；Windows可本机运行CLI与桌面界面，但目前已核实的独立Windows安装程序属于较旧[v1.3.3](https://github.com/WEIFENG2333/VideoCaptioner/releases/tag/v1.3.3)。新版环境宜由Codex配置。

[官方CLI文档](https://github.com/WEIFENG2333/VideoCaptioner/blob/master/docs/cli.md)列有本地whisper-cpp识别；字幕语义优化、大模型翻译需要所选模型接口。配音的Edge TTS无需密钥但依赖网络，其他配音接口可能收费。它适合批量精修中文术语和字幕时间轴；若OpenScreen字幕已够用，可省去这一步。使用者仍应逐句核对人名、数学名词、数字和否定词。

## 建议由Codex协助实施的流程

先由教师确认一份4分钟分镜：教学问题20秒，阅卷和复核实录80秒，学情与报告50秒，错题本及训练支持40秒，匿名案例和实践边界50秒。画面按实际已有资料安排，每段说明教师据此做了什么。演示数据标“功能演示”，真实匿名统计说明考试和学生范围；学习变化只使用已经核实的证据。

录制时使用单独演示资料或已经批准的匿名素材。OpenScreen录实际窗口，保留原始片段，再调整点击缩放和停顿。Codex可按分镜准备标注、章节卡及剪辑时间点；需要自动化时再接官方CLI或代理工具。本轮不安装这些能力。项目文件与原始录屏应一并保留，便于局部重剪。

教师本人旁白作为默认方案。先录声音，再校对字幕和画面节奏。新增中文用确定文本和字体绘制；可用[OFL许可的Noto Sans SC](https://github.com/google/fonts/blob/main/ofl/notosanssc/OFL.txt)，随字体保留许可。字幕每屏一至两行；公式优先引用已有清晰界面或单独排版。这样把字形核对转为检查文字和字体，无需反复让图像模型重画汉字。

成片统一16:9、1920×1080、30fps、MP4/H.264，旁白用AAC。OpenScreen[官方导出说明](https://getopenscreen.com/docs/export/)支持1080p和30fps；导出窗口还需确认精确像素尺寸。若以视频8Mb/s、音频192kb/s估算，5分钟约307MB，另有少量封装开销；实际以最终文件检查为准。Codex最后核对时长、宽高、帧率和文件大小，并检查首尾、缩放处、公式及字幕密集片段，按500MB上限调整编码质量。

默认路线使用MIT录屏工具、本地字幕、本人旁白和自有素材，无须另接收费生成服务。若采用Remotion，先处理许可资格；若另选AI剪辑、云配音或素材库，再核对该项费用及使用条件。以上流程属于制作建议，字幕准确率及出片耗时尚无本项目实测数据。
