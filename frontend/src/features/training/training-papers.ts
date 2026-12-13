import type { TrainingPaperStage, TrainingPaperSummary } from '../../api/training'

export function estimatedTimeLabel(minutes: number | null | undefined): string {
  return typeof minutes === 'number' && Number.isFinite(minutes) && minutes > 0 ? `预计约 ${minutes} 分钟` : ''
}

export interface PaperStageInfo {
  label: string
  tone: 'danger' | 'warning' | 'info' | 'neutral' | 'ai' | 'success'
  action: string | null
  focus: 'scan' | 'review' | 'publish' | null
}

export const PAPER_STAGES: Record<TrainingPaperStage, PaperStageInfo> = {
  draft: { label: '待审核', tone: 'info', action: '继续审核', focus: null },
  to_print: { label: '待打印', tone: 'info', action: '去打印', focus: null },
  print_failed: { label: '打印失败', tone: 'danger', action: '去处理', focus: null },
  scan_issue: { label: '待核对', tone: 'warning', action: '去核对', focus: 'scan' },
  waiting: { label: '回收中', tone: 'neutral', action: '补扫答卷', focus: 'scan' },
  to_judge: { label: '待判定', tone: 'warning', action: '去判定', focus: 'review' },
  to_review: { label: '待复核', tone: 'danger', action: '去复核', focus: 'review' },
  to_publish: { label: '待确认', tone: 'warning', action: '去确认', focus: 'publish' },
  done: { label: '已完成', tone: 'success', action: '查看结果', focus: 'publish' },
  to_export: { label: '待导出', tone: 'info', action: '去导出', focus: null },
  exported: { label: '已导出', tone: 'success', action: '再次导出', focus: null },
}

export function paperStepIndex(stage: TrainingPaperStage, kind: string): number {
  if (kind === 'handout') return stage === 'exported' ? 1 : 0
  switch (stage) {
    case 'draft': return 0
    case 'to_print': case 'print_failed': return 1
    case 'scan_issue': case 'waiting': return 2
    case 'to_judge': case 'to_review': return 3
    default: return 4
  }
}

export function paperOpenPath(paper: TrainingPaperSummary, withFocus = true): string {
  const info = PAPER_STAGES[paper.stage]
  const focus = !withFocus ? '&step=review' : info.focus ? `&focus=${info.focus}`
    : paper.stage === 'draft' ? '' : '&step=print'
  return `/training?mode=paper&draft=${paper.draft_id}&from=papers${focus}`
}

export function paperWorkItem(paper: TrainingPaperSummary): {
  title: string; fact: string; action: string; primary: boolean
  progress?: { now: number; total: number; label: string }
} {
  const c = paper.counts
  const date = (paper.printed_at || paper.created_at).slice(5, 10).replace('-', '月').replace(/(\d\d)月(\d\d)/, '$1 月 $2 日')
  const per = paper.question_count != null ? `每人 ${paper.question_count} 题` : ''
  switch (paper.stage) {
    case 'draft':
      return { title: `${paper.title}`, fact: `${date}生成 · ${per}`, action: '继续审核', primary: false }
    case 'to_print':
      return { title: `${paper.title}`, fact: `已审核 · ${per}`, action: '去打印', primary: false }
    case 'print_failed':
      return { title: `${paper.title}`, fact: `${c.failed_print} 人没有生成成功`, action: '去处理', primary: false }
    case 'scan_issue':
      return { title: `${paper.title}`, fact: `${c.scan_issue_pages} 页扫描需要核对`, action: '去核对', primary: false }
    case 'waiting':
      return {
        title: `${paper.title}`,
        fact: `${date}打印 · 未交：${paper.missing_student_names.join('、')} 等 ${c.missing} 人`,
        action: '补扫答卷', primary: false,
        progress: { now: c.returned, total: c.printed, label: `已回收 ${c.returned}/${c.printed}` },
      }
    case 'to_judge':
      return { title: `${paper.title}`, fact: `已回收 ${c.returned} 份答卷，还没有判定 · 可选人工判定（不调用模型）`, action: '去判定', primary: false }
    case 'to_review':
      return { title: `${paper.title}`, fact: `${c.to_review} 份答卷有 ${c.review_points} 个判定点需要你确认`, action: '去复核', primary: false }
    case 'to_publish':
      return {
        title: `${paper.title}`,
        fact: `判定已完成 · 确认后更新 ${c.to_publish} 人的掌握度`,
        action: '去确认', primary: false,
        progress: { now: c.published, total: c.published + c.to_publish, label: `已更新 ${c.published}/${c.published + c.to_publish}` },
      }
    case 'to_export':
      return { title: `${paper.title}`, fact: `${date}生成 · ${per}，还没导出`, action: '去导出', primary: false }
    default:
      return { title: `${paper.title}`, fact: '已全部处理完成', action: '查看结果', primary: false }
  }
}
