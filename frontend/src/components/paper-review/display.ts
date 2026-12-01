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
    case 'discrimination': return d.detail.low.length ? `${d.detail.low.length} 个评分项区分偏低` : '每题都能分出强弱'
    case 'independence': {
      if (d.detail.method !== 'local_content_v1') return '旧版评价，重启应用后更新'
      const confirmed = d.detail.overlap_points > 0 ? `已确认重复 ${d.detail.overlap_points} 分` : '未发现重复'
      return `${confirmed}${d.detail.missing_items.length ? ' · 部分资料待补全' : ''}`
    }
  }
}
export const dimensionRules: Record<PaperDimension['key'], string[]> = {
  coverage: [
    '同一小节按同等名额比较。只计本小节题目占用的名额，排除其他小节已经考过的候选题型。已选和未选的题型按一对一配对。',
    '有难度数据时，候选须在本节已选难度范围上下各 1 以内。排除常见难度达到 7 的题型。常见难度取期中期末卷里该题型各题整题难度的中位数，含多问大题时可能偏高。',
    '候选题型频次须更高，且考前掌握至少低 10 个百分点。缺考前数据时只比较频次。考前掌握度沿用组卷口径，只汇总本场参考学生在本场之前的证据。',
    '选题效率为未被替换名额的套数占已选名额套数的比例，次要题型按一半计。低于 90% 需关注。',
  ],
  time_fit: [
    '取总分居中一半的学生，统计末尾连续空白分值达到全卷满分 15% 的人数比例。比例达到 10% 需关注。得 0 分且明确记录为未作答时计为空白。',
    '同题型内靠前的整题明显难于靠后的整题时，单独标为题序倒挂。',
  ],
  distribution: [
    '均分率低于 55% 记偏难，高于 85% 记偏易。得分率达到 95% 的学生占比超过 15% 时，记高分段拉不开。任一条件成立即需关注。',
    '得分率低于 40% 的学生比例和标准差供单独参考。',
  ],
  basic_hits: [
    '题库预估难度低于 4 的基础评分项中，若有题得分率低于 40%，即需关注。得分率高于 85% 的送分题分值合计超过全卷 15% 时也需关注。',
  ],
  discrimination: [
    '区分度比较本项得分与其余题总分。选择、填空低于 0.3，解答题和合并给分低于 0.4 算偏低。有偏低的评分项即需关注。',
  ],
  independence: [
    '在本机比较已保存的题目和判定要求。任务与要求一致，或同一明示数的求根任务再次单独给分时，自动确认重复并标为需关注。',
    '等价任务保留分值最高的一份，重复部分按本场实际分值计一次。共同题型、知识点或变式本身不足以判为重复。逐对核对，仅部分评分点重复时保留其余要求。',
    '至少 10 名学生完成全部评分项时，已确认重复的题对旁显示作答联动。联动统计排除两项之外的总分影响，按所属评分项计算，供单独参考。',
    '大题内前问 0 分的学生后问也得 0 分时，单独提示连锁失分。后问使用前问的结果是正常设计。',
  ],
}
