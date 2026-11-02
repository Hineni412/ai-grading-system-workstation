import type { PaperDimension, PaperPoint, Quadrant } from '../../api/paper-review'

export const quadrantNames: Record<Quadrant, string> = {
  good: '基础能区分', free: '送分', high: '有难度·能区分', suspect: '可疑',
}
export const quadrantColors: Record<Quadrant, string> = {
  good: 'var(--color-success)', free: 'var(--color-text-muted)', high: 'var(--color-info)', suspect: 'var(--color-danger)',
}
export function pct(value: number | null | undefined, digits = 1): string {
  return value == null ? '数据不足' : `${(value * 100).toFixed(digits)}%`
}
export function displayRate(item: PaperPoint, cls: string): number | null {
  return cls ? item.class_rates[cls] ?? null : item.rate
}
export function dots(r: number | null): number {
  return r == null ? 0 : r >= .4 ? 4 : r >= .3 ? 3 : r >= .2 ? 2 : 1
}
const questionTypeNames: Record<string, string> = { choice: '选择题', multiple_choice: '多选题', fill_blank: '填空题', combined: '合并给分' }
export function questionTypeName(type: string): string {
  return questionTypeNames[type] ?? (type.endsWith('题') ? type : '解答题')
}
export function dimLine(d: PaperDimension): string {
  if (d.status === 'na') return '数据不足，未判定'
  switch (d.key) {
    case 'coverage': {
      const s = d.detail.suggestions
      return `选题效率 ${pct(d.detail.efficiency, 0)}${s.length ? ` · ${s.length} 处可替换` : ''}`
    }
    case 'time_fit': return `中档生 ${d.detail.unfinished}/${d.detail.mid_students} 人疑似没做完`
    case 'distribution': return `均分 ${pct(d.detail.mean, 0)} · 高分段 ${pct(d.detail.ceiling_share, 0)}`
    case 'basic_hits': return `${d.detail.hit_items.length}/${d.detail.basic_items.length} 道基础题得分率在 40%–85%`
    case 'discrimination': return d.detail.low.length ? `${d.detail.low.length} 题区分偏弱：${d.detail.low.join('、')}` : '每题都能分出强弱'
    case 'independence': {
      if (d.detail.method !== 'local_content_v1') return '旧版评价，重启应用后更新'
      const confirmed = d.detail.overlap_points > 0 ? `已确认重复 ${d.detail.overlap_points} 分` : '未发现重复'
      return `${confirmed}${d.detail.missing_items.length ? ' · 部分资料待补全' : ''}`
    }
  }
}
export const rules = [
  '典型题覆盖：同一小节按同等名额比较，只计入本小节题目占用的名额；其他小节已考的题型不参与比较。没选的题型若更高频、难度在本节已选范围 ±1 内、且考前掌握不高于被替换项（至少低 10 个百分点，缺考前数据时只比频次），记一处可替换；一对一配对，每条已选名额至多被替换一次。选题效率为未被替换名额的套数（次要题算一半）占已选名额套数之比，低于 90% 需关注。常见难度 ≥7 的偏难候选不进入比较。考前掌握度为组卷同款当前掌握度，按本场时间截止且不含本场，只聚合本场参考学生。',
  '题量与时间：总分居中一半的学生里，末尾连续空白达满分 15% 的人数比例；达到 10% 需关注。空白是得 0 分且已有记录明确写未作答或 blank 类。',
  '分数分布：均分率低于 55% 记偏难、高于 85% 记偏易，得分率不低于 95% 的学生超过 15% 记高分段拉不开，任一成立需关注。低于 40% 的学生比例和标准差只作参考，不触发。',
  '易错暴露：题库预估难度 <4 的基础评分项里，有题得分率低于 40%，或得分率高于 85% 的送分题合计超过全卷 15% 时需关注。',
  '题目区分：区分度为本项得分与其余题总分的相关；选择、填空低于 0.3，解答题和合并给分低于 0.4 算偏低，有偏低评分项需关注。',
  '题间独立：纯本地比较已保存的题目与判定要求。任务与要求一致，或同一明示数的求根任务再次单独给分时，才自动确认重复；有确认重复需关注。等价任务保留最高分的一份，重复部分按本场实际分值计一次，不按题对传递合并。',
  '题间独立的未发现重复表示暂无自动确认的重复，不表示知识点完全不同。只有共同题型或知识点、换场景、换数值或新增要求的题对不列出，也不触发。若重复只涉及一个评分点，其余新增要求保留。',
  '作答联动：只显示在已确认的重复题对旁。至少 10 名学生完成全部评分项时，排除两项之外的总分影响后计算相关，不是扣分条件。评分点的联动仍按其所属评分项计算。',
  '信度 α：整题总分的内部一致性，只显示不计入需关注。',
  '题序倒挂：同题型内靠前的整题明显难于靠后的整题，只显示不计入需关注。',
  '连锁失分：大题内前问 0 分的学生后问也 0 分，前问结果被后问使用时属正常设计，只显示不计入需关注。',
  '题型常见难度：期中期末卷里该题型各题题库难度的中位数，按整题难度，含多问大题时可能偏高。',
  '以上判定线是当前初值，待和老师一起校准。',
]
