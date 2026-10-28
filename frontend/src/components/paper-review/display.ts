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
export function band(score: number | null): string {
  return score == null ? 'na' : score >= 80 ? 'good' : score >= 60 ? 'amber' : 'red'
}
const questionTypeNames: Record<string, string> = { choice: '选择题', multiple_choice: '多选题', fill_blank: '填空题', combined: '合并给分' }
export function questionTypeName(type: string): string {
  return questionTypeNames[type] ?? (type.endsWith('题') ? type : '解答题')
}
export function dimLine(d: PaperDimension): string {
  if (d.score == null) return '数据不足，未计入总分'
  switch (d.key) {
    case 'coverage': {
      const s = d.detail.suggestions
      return s.length ? `${s.length} 处可替换：用 ${s[0]!.in_name.replace(/^题型·/, '')} 换 ${s[0]!.out_name.replace(/^题型·/, '')}` : '已选题型没有更优的同条件替换'
    }
    case 'time_fit': return `中档生 ${d.detail.unfinished}/${d.detail.mid_students} 人疑似没做完`
    case 'distribution': return `均分 ${pct(d.detail.mean, 0)} · 40%以下占 ${pct(d.detail.floor_share, 0)}`
    case 'basic_hits': return `${d.detail.hit_items.length}/${d.detail.basic_items.length} 道基础题考出了问题`
    case 'discrimination': return d.detail.low.length ? `${d.detail.low.length} 题区分偏弱：${d.detail.low.join('、')}` : '每题都能分出强弱'
    case 'independence': {
      if (d.detail.method !== 'local_content_v1') return '旧版评价，重启应用后更新'
      const confirmed = d.detail.overlap_points > 0 ? `已确认重复 ${d.detail.overlap_points} 分` : '暂无确认重复'
      const pending = d.detail.review_pairs.length
      return `${confirmed}${pending ? ` · ${pending} 组待核对` : d.detail.missing_items.length ? ' · 部分资料待补全' : ''}`
    }
  }
}
export const rules = [
  '典型题覆盖：同一小节按同等名额比较，只计入本小节题目占用的名额；其他小节已考的题型不参与比较。没选的题型若更高频、难度在本节已选范围 ±1 内、且考前掌握不高于被替换项（至少低 10 个百分点，缺考前数据时只比频次），记一处可替换；一对一配对，每条已选名额至多被替换一次。选题效率为未被替换名额的套数（次要题算一半）占已选名额套数之比。常见难度 ≥7 的偏难候选不进入比较。考前掌握度为组卷同款当前掌握度，按本场时间截止且不含本场，只聚合本场参考学生。',
  '题量与时间：总分居中一半的学生里，末尾连续空白达满分 15% 的人数比例；≤5% 得 100，≥40% 得 0。空白是得 0 分且已有记录明确写未作答或 blank 类。',
  '分数分布：均分率在 60%至80%、标准差在 0.12至0.25、满分段（≥95%）和 40% 以下各不超过 10% 时满分，三项取平均。',
  '易错暴露：题库预估难度 <4 的基础题里，得分率 0.40至0.85 且区分度 ≥0.30 的分值占比。',
  '题目区分：按分值加权，区分度 ≥0.4 记满分，0.3至0.4 记 0.8，0.2至0.3 记 0.4，<0.2 或为空记 0。',
  '题间独立：纯本地比较已保存的题目与判定要求。主次题型和直接知识关联只用于找候选；任务与要求一致，或同一明示数的求根任务再次单独给分时，才自动确认重复。等价任务保留最高分的一份，重复部分按本场实际分值计一次，不按题对传递合并。得分 = max(0, 100 × (1 − 重复分占全卷满分比例 ÷ 30%))，取整后计入总分。',
  '题间独立的 100 分表示暂无自动确认的重复，不表示知识点完全不同。换场景、换数值或新增要求无法由本地资料确认时，列为待核对且不扣分。若扣分只涉及一个评分点，其余新增要求保留。',
  '作答联动：至少 10 名学生完成全部评分项时，排除两项之外的总分影响后计算相关。它只辅助排序与核对，不是扣分条件。样本不足不取消内容评分；评分点的联动仍按其所属评分项计算。',
  '总分：六项按权重加权平均（典型题覆盖 20、题量与时间 10、分数分布 15、易错暴露 30、题目区分 15、题间独立 10）；数据不足的项不计入，权重按剩余项重新分配。',
  '信度 α：整题总分的内部一致性，只显示不计分。',
  '题序倒挂：同题型内靠前的整题明显难于靠后的整题，只显示不计分。',
  '连锁失分：大题内前问 0 分的学生后问也 0 分，前问结果被后问使用时属正常设计，只显示不计分。',
  '题型常见难度：期中期末卷里该题型各题题库难度的中位数，按整题难度，含多问大题时可能偏高。',
  '以上分界线是当前初值，待和老师一起校准。',
]
