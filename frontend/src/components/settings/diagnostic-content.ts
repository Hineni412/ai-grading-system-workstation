import { isRecord } from '../../api/validation'

export function pretty(value: unknown): string {
  if (value == null) return ''
  if (typeof value === 'string') return value
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return '内容无法转换为可读文本'
  }
}

export function parseText(value: string): unknown {
  try {
    return JSON.parse(value)
  } catch {
    return value
  }
}

export function formatDuration(ms: number): string {
  if (ms < 1000) return ms + ' 毫秒'
  return Number((ms / 1000).toFixed(1)) + ' 秒'
}

const labels = new Map(Object.entries({
  exam: '考试', questions: '题目', student: '学生', score_profile: '得分情况',
  material_notes: '资料说明', image_map: '图片与题号', question_id: '题号',
  feedback: '反馈', answer: '答案', content: '内容', text: '正文', title: '标题',
  reason: '原因', tags: '标签', analysis: '分析', score: '分数', result: '结果',
  knowledge_points: '知识点', type: '类型', problems: '重点问题', strengths: '亮点',
  question_analyses: '逐题反馈', suggestions: '改进建议', system: '系统消息',
  user: '用户消息', assistant: '助手消息', developer: '开发者消息', display_label: '题目编号',
}))

export function fieldLabel(key: string) {
  return labels.get(key) ?? key
}

export function asList(value: unknown): unknown[] {
  if (value == null) return []
  return Array.isArray(value) ? value : [value]
}

function paragraphs(text: string) {
  return text.trim().split(/\n+/).flatMap(block => {
    const parts: string[] = []
    for (const sentence of block.split(/(?<=[。！？])/)) {
      const last = parts.length - 1
      if (!sentence.trim()) continue
      if (last >= 0 && (parts[last]?.length ?? 0) + sentence.length < 154) parts[last] += sentence
      else parts.push(sentence)
    }
    return parts
  })
}

// 不同服务的请求格式不同，仅从文本块生成阅读视图。原请求仍可完整查看。
export function readMessages(request: Record<string, unknown>) {
  const messages = asList(request.messages ?? request.input ?? request.contents)
  const system = request.system ?? request.instructions
  const list = system ? [{ role: 'system', content: system }, ...messages] : messages
  return list.flatMap(message => {
    const item = isRecord(message) ? message : {}
    const body = asList(item.content ?? item.parts ?? message).map(part => {
      if (typeof part === 'string') return part
      return isRecord(part) && typeof part.text === 'string' ? part.text : ''
    }).filter(Boolean).join('\n\n')
    if (!body.trim()) return []
    const marker = /输入\s*JSON\s*[:：]\s*/i.exec(body)
    const rules = marker ? body.slice(0, marker.index) : body
    const tail = marker ? body.slice(marker.index + marker[0].length) : ''
    const input = parseText(tail)
    const format = rules.search(/只返回\s*JSON|输出格式[：:]/i)
    return [{
      role: fieldLabel(pretty(item.role) || 'user'),
      paragraphs: paragraphs(format < 0 ? rules : rules.slice(0, format)),
      how: format < 0 ? '' : rules.slice(format).trim(),
      fields: isRecord(input) ? input : null,
      rest: isRecord(input) ? '' : tail,
    }]
  })
}

export function questionLabels(messages: ReturnType<typeof readMessages>) {
  const labels = new Map<string, string>()
  for (const { fields } of messages) {
    for (const q of asList(fields?.questions)) {
      if (isRecord(q) && q.question_id != null && q.display_label) {
        labels.set(pretty(q.question_id), pretty(q.display_label))
      }
    }
  }
  return labels
}

export function readReport(value: unknown) {
  if (!isRecord(value)) return null
  const { problems, question_analyses: analyses, suggestions, strengths } = value
  if (!Array.isArray(problems) || !Array.isArray(analyses)
    || !problems.every(isRecord) || !analyses.every(isRecord)) return null
  return {
    problems, analyses, strengths: asList(strengths),
    suggestions: asList(suggestions).filter(isRecord),
  }
}
