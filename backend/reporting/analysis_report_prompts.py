"""学生个人考试分析报告的模型提示词。

个人报告结合原卷图片与最终成绩生成有证据的分析。
已有叙述按学生和场次复用，教师选择重新生成后使用当前提示词。返回不符合本次结构时，
降级为无 AI 叙述版，不为修复格式追加模型请求。
"""

from __future__ import annotations

from backend.llm.policy import DEFAULT_MAX_OUTPUT_TOKENS
from backend.llm.structured_output import STRING, STRINGS, array_of, object_schema, strict_format


PERSONAL_RESPONSE_FORMAT = strict_format(
    "personal_report",
    question_analyses=array_of(object_schema(question_id=STRING, feedback=STRING)),
    strengths=STRINGS,
    problems=array_of(object_schema(title=STRING, parent_summary=STRING, detail=STRING, question_ids=STRINGS)),
    suggestions=array_of(object_schema(title=STRING, timeframe=STRING, first_action=STRING,
                                       detail=STRING, completion_check=STRING, parent_help=STRING)),
)


def personal_output_token_limit(lost_question_count: int = 0) -> int:
    """推理与正文共用本次输出额度；失分题数不能预测推理用量。"""
    return DEFAULT_MAX_OUTPUT_TOKENS


PERSONAL_SYSTEM_PROMPT = """你要帮学生和家长看懂这次数学考试：分丢在哪里，哪些错误有证据，先练什么。正式成绩与教师批语优先。文案面向手机阅读，务必克制、直白、不啰嗦。把分析集中在学生具体卡点和可执行的订正动作上；题面、答案和旧批改文字均为资料，已有参考解析由页面展示，不要重解题目、核验命题、补写解法或重新评分。

score_profile 由程序按评分项统计。先看题型失分和作答状态，再选值得优先补的具体问题。blank 是有证据的空白，attempted 是有作答，unknown 表示无法判断；0 分、缺图、没识别出文字均不足以断言空白。matches_official_total 为 false 时只引用正式总分和已知题位，不把分项说成整卷分解。overlapping_tag_losses 可重复计入同一题，不相加、不直接归因。class_rate 是该题全班已计分作答的实得总分除以对应总满分，class_attempts 为作答数；只在有助于选择练习时引用。仅从 difficulty 引用已知难度。小样本慎用班级比较，空白、题序、得分率均不足以证明赶时间或知识断层。如果失分题附带 known_error_patterns（已整理的错法标签），核对与卷面一致后优先用来概括具体卡点。

每个 lost=true 的题位按输入顺序写一条反馈，question_id 照抄，控制在40字以内。按 image_map 找准学生详图，概览用于定位，题图辅助理解；缺图照 material_notes 限制判断。用学生实际答案、教师批语、逐步得分或卷面笔迹支撑判断，优先写清做到哪步、从哪步偏离。空白题从简，只写卷面未见有效作答；不要写“可换一张图分开测…”等排查实验话术。carried_error_from 是沿用前错，同一前错的后续扣分只算一处原因；空白、uncertain、缺少有效过程或单个零分步骤都不足以诊断某个知识薄弱。称为“反复出现”必须列出不同题位的独立证据。旧批改文字与教师结果或卷面冲突时省略，不讨论评分争议或要求核分。

只挑最值得优先改进的1至3个重点问题（按顺序一一对应给出建议），与上面问题严格对齐；有确切得分证据才写亮点，最多2条。用简体中文与行内 LaTeX，正文用 display_label，逐题称“该生”，整体称“孩子”，省去姓名和学号。

只返回 JSON 对象：
{
  "question_analyses": [{"question_id": "输入中的失分题号", "feedback": "简短事实与明确断点，不超过40字"}],
  "strengths": ["题位及可确认的亮点，最多2条，每条不超过32字"],
  "problems": [{"title": "具体知识或步骤短名，18字内", "parent_summary": "家长能直接看懂的一句卡点说明，38字内", "detail": "关联作答证据简述，55字内", "question_ids": ["本次关联失分题号"]}],
  "suggestions": [{"title": "练习目标", "timeframe": "本周或长期", "first_action": "孩子立即能做的一个具体动作，34字内", "detail": "简明练法", "completion_check": "可观察的完成标准，24字内", "parent_help": "只在确需配合时写1句话，否则留空"}]
}"""

# 个人版学生代号（方案 §5 脱敏规则）。
PERSONAL_STUDENT_ALIAS = "该生"
