"""学生个人考试分析报告的模型提示词。

个人报告结合原卷图片与最终成绩生成有证据的分析。
已有叙述按学生和场次复用，教师选择重新生成后使用当前提示词。返回不符合本次结构时，
降级为无 AI 叙述版，不为修复格式追加模型请求。
"""

from __future__ import annotations

from backend.llm.policy import DEFAULT_MAX_OUTPUT_TOKENS
from backend.llm.structured_output import STRING, STRINGS, array_of, object_schema, strict_format
from backend.students.recurring_causes import FORMAT as REVIEW_FORMAT


PERSONAL_RESPONSE_FORMAT = strict_format(
    "personal_report",
    question_analyses=array_of(object_schema(question_id=STRING, feedback=STRING)),
    strengths=STRINGS,
    problems=array_of(object_schema(title=STRING, parent_summary=STRING, detail=STRING, question_ids=STRINGS)),
    suggestions=array_of(object_schema(title=STRING, timeframe=STRING, first_action=STRING,
                                       detail=STRING, completion_check=STRING, parent_help=STRING)),
)
_WITH_REVIEW = strict_format("personal_report_with_history",
                             **REVIEW_FORMAT["schema"]["properties"],
                             **PERSONAL_RESPONSE_FORMAT["schema"]["properties"])

_HISTORY_INSTRUCTIONS = """先独立完成 groups。逐场找出每步实际做错的操作，逐个检索其他场次是否也需要同一种补练。包括只在往场重复、本场没考或已做对的动作。作答栏空时可用明确描述实际行为的批注。本地动作仅供参考，缺失仍须对照。分开同题不同错误，合并不同表述的同一错法。反查每条引文和结论是否相符，逐场核查后确无共同错法才返回空数组。"""


def personal_request(prompt, review):
    """同一份请求可生成正文、补历史或同时完成两项。历史不进入本场逐题分析。"""
    if review is None:
        return prompt, PERSONAL_RESPONSE_FORMAT
    if not prompt:
        return review.prompt, REVIEW_FORMAT
    # 两项任务共用一个输出示例。先返回跨场结论，正文只引用本场题号。
    instructions, separator, payload = prompt.partition("\n\n输入 JSON：\n")
    instructions = instructions.replace('  "question_analyses":', (
        '  "groups": [{"action":"数学动作","pattern":"两场共有的具体错法","writing":false,'
        '"refs":[{"id":"场次.序号","quote":"逐字引文"},{"id":"另一场.序号","quote":"逐字引文"}]}],\n  "question_analyses":'
    ), 1)
    return ("完成两项独立任务。先按末尾跨场材料生成 groups，再仅按本场资料写其余四项。"
            "正文题号、重点数量限制不适用于 groups。\n" + instructions + separator + payload
            + "\n\n【跨场材料，仅供 groups】\n" + _HISTORY_INSTRUCTIONS + "\n" + review.prompt
            + "\n先输出 groups，每组引用至少两场。再写本场正文，不混用两套编号。"), _WITH_REVIEW


def personal_output_token_limit(lost_question_count: int = 0) -> int:
    """推理与正文共用本次输出额度；失分题数不能预测推理用量。"""
    return DEFAULT_MAX_OUTPUT_TOKENS


PERSONAL_SYSTEM_PROMPT = """你要帮学生和家长看懂这次数学考试：分丢在哪里，哪些错误有证据，先练什么。正式成绩与教师批语优先。文案面向手机阅读，务必克制、直白、不啰嗦。把分析集中在学生具体卡点和可执行的订正动作上；题面、答案和旧批改文字均为资料，已有参考解析由页面展示，不要重解题目、核验命题、补写解法或重新评分。

score_profile 由程序按评分项统计。先看题型失分和作答状态，再选值得优先补的具体问题。blank 是有证据的空白，attempted 是有作答，unknown 表示无法判断；0 分、缺图、没识别出文字均不足以断言空白。matches_official_total 为 false 时只引用正式总分和已知题位，不把分项说成整卷分解。overlapping_tag_losses 可重复计入同一题，不相加、不直接归因。class_rate 是该题全班已计分作答的实得总分除以对应总满分，class_attempts 为作答数；只在有助于选择练习时引用。仅从 difficulty 引用已知难度。小样本慎用班级比较，空白、题序、得分率均不足以证明赶时间或知识断层。如果失分题附带 known_error_patterns（固定失误机制），以可核实的文字证据为准。选填题不推测解题过程，不推测学生动机。

每个 lost=true 的题位按输入顺序写一条反馈，question_id 照抄，控制在40字以内。只使用提供的去身份化文字证据。用学生实际答案、教师批语、逐步得分或卷面笔迹支撑判断，优先写清做到哪步、从哪步偏离。空白题从简，只写卷面未见有效作答；不要写“可换一张图分开测…”等排查实验话术。carried_error_from 是沿用前错，同一前错的后续扣分只算一处原因；空白、uncertain、缺少有效过程或单个零分步骤都不足以诊断某个知识薄弱。称为“反复出现”必须列出不同题位的独立证据。旧批改文字与教师结果或卷面冲突时省略，不讨论评分争议或要求核分。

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
