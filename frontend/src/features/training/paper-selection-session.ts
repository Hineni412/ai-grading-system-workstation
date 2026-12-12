import { normalizeGraphQuery, type GraphQueryInput } from '../../api/graph-query'
import type { CurriculumVolume } from '../../api/question-bank'
import { trainingSourceReferenceCount, type LossStepMatching, type TrainingQuestionSourceFilters, type TrainingReadDiagnosis } from '../../api/training'
import { loadEvidenceScope, saveEvidenceScope } from '../evidence-scope/session'

const STORAGE_KEY = 'ai-grading:personalized-paper-selection:v1'
const RULES_VERSION = 10

export interface PracticeRules {
  questionCount: number; difficultyMax: number; maxQuestionsPerSkill: number
  maxWrittenQuestions: number; recentActivityCount: number; recentHandoutDays: number
  maxConsolidationQuestions: number | null; maxUnmeasuredQuestions: number | null
  lossStepMatching: LossStepMatching
  sourceFilters?: TrainingQuestionSourceFilters
}
export const TRAINING_QUESTION_COUNT_MIN = 4
export const TRAINING_QUESTION_COUNT_MAX = 12

export function validPaperQuestionCount(purpose: string, count: number): boolean {
  return Number.isInteger(count) && (purpose === 'training'
    ? count >= TRAINING_QUESTION_COUNT_MIN && count <= TRAINING_QUESTION_COUNT_MAX
    : count >= 1)
}

type TrainingPreset = Pick<PracticeRules, 'questionCount' | 'difficultyMax' | 'maxWrittenQuestions' | 'maxUnmeasuredQuestions' | 'maxConsolidationQuestions'> & { label: string }
export const TRAINING_PRESETS: readonly TrainingPreset[] = [
  { label: '精准补弱', questionCount: 6, difficultyMax: 8, maxWrittenQuestions: 2, maxUnmeasuredQuestions: 0, maxConsolidationQuestions: 0 },
  { label: '综合摸底', questionCount: 10, difficultyMax: 8, maxWrittenQuestions: 3, maxUnmeasuredQuestions: 5, maxConsolidationQuestions: 0 },
  { label: '优生拔高', questionCount: 6, difficultyMax: 10, maxWrittenQuestions: 4, maxUnmeasuredQuestions: 3, maxConsolidationQuestions: 3 },
]

export const EMPTY_SOURCE_FILTERS: TrainingQuestionSourceFilters = { source_years: [], source_exam_types: [] }

export function questionSourceSummary(filters: TrainingQuestionSourceFilters | Record<string, unknown>): string {
  const { source_years: years, source_exam_types: types, source_paper_ids: papers } = filters
  return [
    strings(years) ? years.join('、') : '',
    strings(types) ? types.join('、') : '',
    Array.isArray(papers) && papers.length ? `指定 ${papers.length} 份试卷` : '',
  ].filter(Boolean).join(' · ')
}
export const DEFAULT_RECENT_HANDOUT_DAYS = 30
export const DEFAULT_TRAINING_RULES: PracticeRules = { questionCount: 10, difficultyMax: 8,
  maxQuestionsPerSkill: 0, maxWrittenQuestions: 2, recentActivityCount: 3, recentHandoutDays: DEFAULT_RECENT_HANDOUT_DAYS, maxConsolidationQuestions: 0, maxUnmeasuredQuestions: 0, lossStepMatching: 'preferred' }
export const DEFAULT_HANDOUT_RULES: PracticeRules = { questionCount: 60, difficultyMax: 8,
  maxQuestionsPerSkill: 3, maxWrittenQuestions: 8, recentActivityCount: 3, recentHandoutDays: DEFAULT_RECENT_HANDOUT_DAYS, maxConsolidationQuestions: null, maxUnmeasuredQuestions: null, lossStepMatching: 'preferred' }

export type ChapterGroupSort = 'size' | 'weakness' | 'similarity'

export interface ChapterGroupEditor {
  memberIds: string[]
  targetKeys: string[]
  scopeKeys: string[]
  original?: { memberIds: string[]; targetKeys: string[] }
}

export interface AdoptedChapterGroup {
  groupId: string
  memberIds: string[]
  targetKeys: string[]
  scopeKeys: string[]
  sourceVersion?: string
}

export interface PaperSelectionSession {
  rangeSelectionVersion?: 1
  scopeMode?: 'comprehensive' | 'focused'
  rulesVersion?: number
  targetKeys: string[]
  rangeKeys: string[]
  purpose?: 'training' | 'handout' | 'wrong_book'
  selectedStudentIds?: string[]
  trainingRules?: PracticeRules
  handoutRules?: PracticeRules
  wrongBook?: { sessionIds: number[] | null; includeSourceLabel: boolean; includeAnswerSpace: boolean; filterCurrentNeeds?: boolean; jobId?: number | null; format?: 'pdf' | 'docx' }
  maxQuestionsPerSkill?: number
  maxWrittenQuestions?: number
  recentActivityCount?: number
  recentHandoutDays?: number
  questionCount: number
  expectedMinutes?: number
  difficultyMin?: number
  difficultyMax: number
  trainingIntent?: 'remediation' | 'challenge'
  teachingProgressChapterId?: string
  excludeCurrentOriginals: boolean
  paperMode: 'individual' | 'shared'
  chapterKey?: string
  sectionKey?: string
  chapterScope?: GraphQueryInput
  groupSort?: ChapterGroupSort
  groupEditor?: ChapterGroupEditor | null
  adoptedGroup?: AdoptedChapterGroup | null
  arrangements?: AdoptedChapterGroup[]
}

// 出卷勾选与设置持久化到本机：与草稿记录同寿命，
// 关掉浏览器再打开也能恢复选择并接上草稿指纹。
export function loadPaperSelectionSession(): PaperSelectionSession | null {
  try {
    const raw = globalThis.localStorage?.getItem(STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<PaperSelectionSession>
    const {
      targetKeys,
      rangeKeys,
      questionCount,
      difficultyMax,
      excludeCurrentOriginals,
      paperMode,
    } = parsed
    if (
      !Array.isArray(targetKeys)
      || !targetKeys.every((key) => typeof key === 'string')
      || !Array.isArray(rangeKeys)
      || !rangeKeys.every((key) => typeof key === 'string')
      || typeof questionCount !== 'number'
      || !Number.isFinite(questionCount)
      || typeof difficultyMax !== 'number'
      || !Number.isFinite(difficultyMax)
      || typeof excludeCurrentOriginals !== 'boolean'
      || (paperMode !== 'individual' && paperMode !== 'shared')
    ) {
      return null
    }
    const handoutRules = restoreRules(parsed.handoutRules, parsed.purpose === 'handout' ? parsed : {}, DEFAULT_HANDOUT_RULES)
    const trainingRules = restoreRules(parsed.trainingRules, parsed.purpose !== 'handout' ? parsed : {}, DEFAULT_TRAINING_RULES)
    if ((parsed.rulesVersion ?? 0) < 10) {
      if (trainingRules.maxQuestionsPerSkill === 1) trainingRules.maxQuestionsPerSkill = 0
      if (trainingRules.maxUnmeasuredQuestions === 4) trainingRules.maxUnmeasuredQuestions = 0
    }
    if ((parsed.rulesVersion ?? 0) < 9) {
      // Older selections stored the defaults as numbers indistinguishable from explicit edits.
      if (handoutRules.questionCount === 30) handoutRules.questionCount = DEFAULT_HANDOUT_RULES.questionCount
      if (handoutRules.maxUnmeasuredQuestions === 6) handoutRules.maxUnmeasuredQuestions = null
      if (handoutRules.maxConsolidationQuestions === 6) handoutRules.maxConsolidationQuestions = null
    }
    return {
      rangeSelectionVersion: parsed.rangeSelectionVersion === 1 ? 1 : undefined,
      scopeMode: parsed.scopeMode === 'focused' ? 'focused' : 'comprehensive',
      targetKeys,
      rangeKeys,
      questionCount: parsed.purpose === 'handout' ? handoutRules.questionCount : questionCount,
      purpose: parsed.purpose === 'wrong_book' ? 'wrong_book' : parsed.purpose === 'handout' ? 'handout' : 'training',
      selectedStudentIds: strings(parsed.selectedStudentIds) ? [...new Set(parsed.selectedStudentIds)] : [],
      trainingRules,
      handoutRules,
      wrongBook: { sessionIds: Array.isArray(parsed.wrongBook?.sessionIds) && parsed.wrongBook.sessionIds.every(id => Number.isSafeInteger(id) && id > 0) ? parsed.wrongBook.sessionIds : null,
        jobId: Number.isSafeInteger(parsed.wrongBook?.jobId) && Number(parsed.wrongBook?.jobId) > 0 ? parsed.wrongBook!.jobId : null,
        format: parsed.wrongBook?.format === 'docx' ? 'docx' : 'pdf',
        includeSourceLabel: parsed.wrongBook?.includeSourceLabel !== false, includeAnswerSpace: parsed.wrongBook?.includeAnswerSpace !== false,
        filterCurrentNeeds: parsed.wrongBook?.filterCurrentNeeds !== false },
      maxQuestionsPerSkill: parsed.maxQuestionsPerSkill ?? 1,
      maxWrittenQuestions: parsed.maxWrittenQuestions ?? 2,
      recentActivityCount: parsed.recentActivityCount ?? 3,
      recentHandoutDays: parsed.recentHandoutDays ?? DEFAULT_RECENT_HANDOUT_DAYS,
      difficultyMax: (parsed.rulesVersion ?? 0) >= 7 ? difficultyMax : parsed.rulesVersion === 6 ? Math.min(8, difficultyMax) : 8,
      rulesVersion: RULES_VERSION,
      excludeCurrentOriginals: true,
      paperMode,
      chapterKey: typeof parsed.chapterKey === 'string' ? parsed.chapterKey : '',
      trainingIntent: parsed.trainingIntent === 'challenge' ? 'challenge' : 'remediation',
      teachingProgressChapterId: typeof parsed.teachingProgressChapterId === 'string' ? parsed.teachingProgressChapterId : '',
      sectionKey: typeof parsed.sectionKey === 'string' ? parsed.sectionKey : '',
      chapterScope: parsed.chapterScope ? normalizeGraphQuery(parsed.chapterScope) : undefined,
      groupSort: parsed.groupSort === 'weakness' || parsed.groupSort === 'similarity' ? parsed.groupSort : 'size',
      groupEditor: validEditor(parsed.groupEditor) ? parsed.groupEditor : null,
      adoptedGroup: validGroup(parsed.adoptedGroup) ? parsed.adoptedGroup : null,
      arrangements: Array.isArray(parsed.arrangements) ? parsed.arrangements.filter(validGroup) : [],
    }
  } catch {
    return null
  }
}

export function selectedPracticeRange(volume: CurriculumVolume | null, rangeKeys: string[]) {
  const chosen = new Set(rangeKeys)
  const chapters = [...(volume?.chapters ?? [])].sort((a, b) => a.order - b.order)
  const keys: string[] = []
  let progressId = ''
  let completeChapters = 0
  for (const chapter of chapters) {
    const sections = chapter.sections.filter(section => chosen.has(section.knowledge_id))
    const complete = chosen.has(chapter.knowledge_id)
      || (chapter.sections.length > 0 && sections.length === chapter.sections.length)
    if (complete) completeChapters += 1
    if (chosen.has(chapter.knowledge_id)) keys.push(chapter.knowledge_id)
    else keys.push(...sections.map(section => section.knowledge_id))
    if (complete || sections.length) progressId = chapter.id
  }
  return { keys, progressId, fullVolume: chapters.length > 0 && completeChapters === chapters.length }
}

export function resolvePaperScope(volume: CurriculumVolume | null, diagnosis: TrainingReadDiagnosis | null,
  rangeKeys: string[], progressId: string, mode: 'comprehensive' | 'focused') {
  const parents = new Map((diagnosis?.knowledge_catalog ?? []).map(node => [node.knowledge_key, node.parent_knowledge_key]))
  const observed = new Set(rangeKeys)
  for (const student of mode === 'comprehensive' ? diagnosis?.students ?? [] : []) {
    for (const point of student.weak_points) {
      if (!trainingSourceReferenceCount(point) && !('exam_evidence_count' in point && Number(point.exam_evidence_count) > 0)) continue
      let key: string | null | undefined = point.knowledge_key
      const visited = new Set<string>()
      while (key && !visited.has(key)) { visited.add(key); observed.add(key); key = parents.get(key) }
      if (point.parent_knowledge_key) observed.add(point.parent_knowledge_key)
    }
  }
  const chapters = [...(volume?.chapters ?? [])].sort((a, b) => a.order - b.order)
  const progress = progressId ? chapters.find(c => c.id === progressId) : chapters.filter(c =>
    [...observed].some(key => key === c.knowledge_id || key.startsWith(c.knowledge_id + '_'))).pop()
  const selected = mode === 'focused' ? rangeKeys : chapters.filter(c => progress && c.order <= progress.order).map(c => c.knowledge_id)
  return { keys: selected, progressId: progress?.id ?? '',
    label: mode === 'focused' ? `专项训练 · ${rangeKeys.length} 个所选范围`
      : progress ? `综合训练 · 本册开头至${progress.label}` : '综合训练 · 请设置已学到的章节' }
}

function strings(value: unknown): value is string[] {
  return Array.isArray(value) && value.every(item => typeof item === 'string')
}
function restoreRules(value: Partial<PracticeRules> | undefined, legacy: Partial<PaperSelectionSession>, defaults: PracticeRules): PracticeRules {
  const source = value ?? legacy
  const rules = Object.fromEntries(Object.entries(defaults).map(([key, fallback]) => {
    const candidate = source[key as keyof typeof source]
    return [key, typeof fallback !== 'string' && typeof candidate === 'number' && Number.isFinite(candidate) ? candidate : fallback]
  })) as unknown as PracticeRules
  if (!Number.isSafeInteger(rules.recentHandoutDays) || rules.recentHandoutDays < 0)
    rules.recentHandoutDays = DEFAULT_RECENT_HANDOUT_DAYS
  if (value?.lossStepMatching === 'required' || value?.lossStepMatching === 'preferred') {
    rules.lossStepMatching = value.lossStepMatching
  }
  const filters = value?.sourceFilters
  if (filters) rules.sourceFilters = {
    source_years: strings(filters.source_years) ? filters.source_years : [],
    source_exam_types: strings(filters.source_exam_types) ? filters.source_exam_types : [],
  }
  return rules
}
function validEditor(value: unknown): value is ChapterGroupEditor {
  if (!value || typeof value !== 'object') return false
  const item = value as Partial<ChapterGroupEditor>
  return strings(item.memberIds) && strings(item.targetKeys) && strings(item.scopeKeys)
    && (!item.original || (strings(item.original.memberIds) && strings(item.original.targetKeys)))
}
function validGroup(value: unknown): value is AdoptedChapterGroup {
  if (!value || typeof value !== 'object') return false
  const item = value as Partial<AdoptedChapterGroup>
  return typeof item.groupId === 'string' && (item.sourceVersion === undefined || typeof item.sourceVersion === 'string')
    && strings(item.memberIds) && strings(item.targetKeys) && strings(item.scopeKeys)
}

export function savePaperSelectionSession(selection: PaperSelectionSession): void {
  try {
    globalThis.localStorage?.setItem(STORAGE_KEY, JSON.stringify({ ...selection, rulesVersion: RULES_VERSION }))
  } catch {
    // Storage can be unavailable in private or restricted browser contexts.
  }
}

export function presetFocusedTraining({ targetKeys, rangeKeys }: { targetKeys: string[]; rangeKeys: string[] }): void {
  const previous = loadPaperSelectionSession() ?? {
    questionCount: 10, difficultyMax: 8, excludeCurrentOriginals: true, paperMode: 'individual' as const,
    targetKeys: [], rangeKeys: [],
  }
  savePaperSelectionSession({ ...previous, targetKeys: [...targetKeys], rangeKeys: [...rangeKeys],
    purpose: 'training', rangeSelectionVersion: 1, scopeMode: 'focused', paperMode: 'individual', adoptedGroup: null, groupEditor: null })
}

export function presetWrongQuestionBook({ studentId, classId }: { studentId: string; classId: string | null }): void {
  const previous = loadPaperSelectionSession() ?? { ...DEFAULT_TRAINING_RULES, targetKeys: [], rangeKeys: [],
    excludeCurrentOriginals: true, paperMode: 'individual' as const }
  savePaperSelectionSession({ ...previous, selectedStudentIds: [studentId], purpose: 'wrong_book',
    rangeSelectionVersion: undefined, scopeMode: 'comprehensive', rangeKeys: [], adoptedGroup: null, groupEditor: null })
  const evidence = loadEvidenceScope()
  saveEvidenceScope({ scope: classId ? { mode: 'class', class_ids: [classId] } : { mode: 'all' },
    exam_scope: evidence?.exam_scope ?? { mode: 'semester', curriculum_volume_id: '' } })
}
