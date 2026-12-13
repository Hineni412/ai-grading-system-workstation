import {
  aiTraceRouteDefinition,
  knowledgeOverviewRouteDefinition,
  navigationItems,
  questionAssemblyRouteDefinition,
  questionBankRouteDefinition,
  resultsRouteDefinition,
  scoreImportRouteDefinition,
  settingsRouteDefinition,
  type WorkspaceRouteDefinition,
} from '../../navigation'

/* 批改/导分入口：已选考试时直达当前考试的对应执行页 */
export function resolveNavigationTarget(
  item: WorkspaceRouteDefinition,
  selectedSessionId: number | null,
): string {
  if (item.id === 'grading' && selectedSessionId !== null) {
    return `/sessions/${selectedSessionId}/grading-run`
  }
  if (item.id === 'score-import' && selectedSessionId !== null) {
    return `/sessions/${selectedSessionId}/import`
  }
  return item.path
}

export interface PageCommand {
  path: string
  label: string
  icon: WorkspaceRouteDefinition['icon']
  description: string
  keywords?: string
}

// 只收录可以直接到达的阅读入口，不能通过搜索执行保存、删除或调用模型。
function subpage(parent: WorkspaceRouteDefinition, path: string, label: string, keywords?: string): PageCommand {
  return {
    path: path.startsWith('?') ? parent.path + path : path,
    label, keywords, icon: parent.icon, description: parent.label,
  }
}

const sections = [
  subpage(resultsRouteDefinition, '?tab=overview', '成绩总览', '平均分 排名 班级对比'),
  subpage(resultsRouteDefinition, '?tab=details', '成绩明细', '改分 学生成绩 个人报告'),
  subpage(resultsRouteDefinition, '?tab=analysis', '试题诊断', '按题分析 关键步骤'),
  subpage(resultsRouteDefinition, '?tab=causes', '错因分析', '失分'),
  subpage(resultsRouteDefinition, '?tab=lesson', '课堂讲评', '讲评稿'),
  subpage(resultsRouteDefinition, '?tab=paper', '试卷评价'),
  subpage(resultsRouteDefinition, '?tab=exports', '导出文件', '下载 成绩单 文件中心'),
  subpage(questionBankRouteDefinition, '?tab=exam', '章节考情'),
  subpage(questionBankRouteDefinition, '?tab=entrance', '中考考情'),
  subpage(questionBankRouteDefinition, '?tab=tag', '按标签', '找题 筛选'),
  subpage(questionBankRouteDefinition, '?tab=paper', '按试卷', '上传试卷 导入试卷'),
  subpage(questionBankRouteDefinition, '?tab=todo', '处理结果', '待处理 人工核对'),
  subpage(questionAssemblyRouteDefinition, '?mode=assistant', '班级组卷'),
  subpage(questionAssemblyRouteDefinition, '?mode=edit', '整理与出卷', '试卷篮'),
  subpage(knowledgeOverviewRouteDefinition, '/training?mode=setup', '出训练', '配题'),
  subpage(knowledgeOverviewRouteDefinition, '/training/papers', '训练卷', '打印 回收'),
  subpage(settingsRouteDefinition, '?section=ai', 'AI 与数据', '模型 API 服务 密钥 备份 空间'),
]

export function matchingPages(input: string, sessionId: number | null, imported: boolean): PageCommand[] {
  const pages = [...navigationItems, aiTraceRouteDefinition].map(item => {
    const page = item.id === 'grading' && imported && sessionId !== null ? scoreImportRouteDefinition : item
    const keywords = page.id === 'knowledge-overview' ? '学情 学生档案 卡点' : undefined
    return { ...page, path: resolveNavigationTarget(page, sessionId), keywords }
  })
  const words = input.trim().toLowerCase().split(/\s+/)
  if (!words[0]) return pages
  const matches = (text: string) => {
    const normalized = text.toLowerCase().replace(/\s+/g, '')
    return words.every(word => normalized.includes(word))
  }
  // 精确页名、关键词优先于介绍文字，例如“学情”直接进入知识与训练。
  const relevance = (item: PageCommand) => {
    if (item.label.toLowerCase().replace(/\s+/g, '') === words.join('')) return 3
    if (matches(item.label)) return 2
    return matches(item.keywords ?? '') ? 1 : 0
  }
  const candidates: PageCommand[] = [...pages, ...sections]
  return candidates.filter(item => matches([item.label, item.description, item.keywords].join(' ')))
    .sort((a, b) => relevance(b) - relevance(a))
}
