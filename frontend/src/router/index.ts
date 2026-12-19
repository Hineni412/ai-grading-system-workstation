import { createRouter, createWebHistory, type LocationQueryRaw, type RouteRecordRaw, type RouterHistory } from 'vue-router'

import WorkbenchView from '../views/WorkbenchView.vue'
import {
  sessionRouteDefinition,
  studentsRouteDefinition,
  questionBankRouteDefinition,
  questionAssemblyRouteDefinition,
  trainingRouteDefinition,
  filesRouteDefinition,
  resultsRouteDefinition,
  templateRegionRouteDefinition,
  gradingRunRouteDefinition,
  knowledgeGraphRouteDefinition,
  knowledgeOverviewRouteDefinition,
  reviewRouteDefinition,
  scoreImportRouteDefinition,
  workbenchRouteDefinition,
  modelProfilesRouteDefinition,
  settingsRouteDefinition,
} from '../navigation'

const routes: RouteRecordRaw[] = [
  {
    path: '/',
    redirect: workbenchRouteDefinition.path,
    meta: {
      title: workbenchRouteDefinition.title,
      description: workbenchRouteDefinition.description,
      breadcrumb: workbenchRouteDefinition.breadcrumb,
    },
  },
  {
    path: workbenchRouteDefinition.path,
    name: workbenchRouteDefinition.id,
    component: WorkbenchView,
    meta: {
      title: workbenchRouteDefinition.title,
      description: workbenchRouteDefinition.description,
      breadcrumb: workbenchRouteDefinition.breadcrumb,
    },
  },
  {
    path: sessionRouteDefinition.path,
    name: sessionRouteDefinition.id,
    component: () => import('../views/SessionConfigView.vue'),
    meta: {
      title: sessionRouteDefinition.title,
      description: sessionRouteDefinition.description,
      breadcrumb: sessionRouteDefinition.breadcrumb,
    },
  },
  {
    path: '/students',
    name: studentsRouteDefinition.id,
    redirect: to => ({ path: '/settings', query: { ...to.query, section: 'students' } }),
    meta: {
      title: studentsRouteDefinition.title,
      description: studentsRouteDefinition.description,
      breadcrumb: studentsRouteDefinition.breadcrumb,
    },
  },
  {
    path: '/question-generation',
    name: 'question-generation',
    component: () => import('../views/QuestionGenerationView.vue'),
    meta: { title: 'AI 生题', description: '数学变式白板', breadcrumb: '题库 / AI 生题', curriculumScope: false },
  },
  {
    path: questionBankRouteDefinition.path,
    name: questionBankRouteDefinition.id,
    component: () => import('../views/QuestionBankView.vue'),
    meta: {
      title: questionBankRouteDefinition.title,
      description: questionBankRouteDefinition.description,
      breadcrumb: questionBankRouteDefinition.breadcrumb,
    },
  },
  {
    path: questionAssemblyRouteDefinition.path,
    name: questionAssemblyRouteDefinition.id,
    component: () => import('../views/QuestionAssemblyView.vue'),
    meta: {
      title: questionAssemblyRouteDefinition.title,
      description: questionAssemblyRouteDefinition.description,
      breadcrumb: questionAssemblyRouteDefinition.breadcrumb,
    },
  },
  {
    path: trainingRouteDefinition.path,
    name: trainingRouteDefinition.id,
    component: () => import('../views/TrainingRecommendationsView.vue'),
    meta: {
      title: trainingRouteDefinition.title,
      description: trainingRouteDefinition.description,
      breadcrumb: trainingRouteDefinition.breadcrumb,
    },
  },
  {
    path: '/training/evidence/:studentId',
    name: 'student-evidence',
    component: () => import('../views/StudentEvidenceView.vue'),
    meta: {
      title: '错题作答证据',
      description: '按考试场次查看群体或单个学生在某知识点下的答错记录与作答图像证据',
      breadcrumb: '知识与训练 / 错题作答证据',
    },
  },
  {
    path: '/training/papers',
    name: 'training-papers',
    component: () => import('../views/TrainingPapersView.vue'),
    meta: {
      title: '训练卷',
      description: '按训练卷查看打印、回收、判定与掌握度更新进度',
      breadcrumb: '知识与训练 / 训练卷',
    },
  },
  {
    path: templateRegionRouteDefinition.path,
    name: templateRegionRouteDefinition.id,
    component: () => import('../views/TemplateRegionView.vue'),
    meta: {
      title: templateRegionRouteDefinition.title,
      description: templateRegionRouteDefinition.description,
      breadcrumb: templateRegionRouteDefinition.breadcrumb,
    },
  },
  {
    path: gradingRunRouteDefinition.path,
    name: gradingRunRouteDefinition.id,
    component: () => import('../views/ScanGradingView.vue'),
    meta: {
      title: gradingRunRouteDefinition.title,
      description: gradingRunRouteDefinition.description,
      breadcrumb: gradingRunRouteDefinition.breadcrumb,
    },
  },
  {
    path: scoreImportRouteDefinition.path,
    name: scoreImportRouteDefinition.id,
    component: () => import('../views/ImportScoresView.vue'),
    meta: {
      title: scoreImportRouteDefinition.title,
      description: scoreImportRouteDefinition.description,
      breadcrumb: scoreImportRouteDefinition.breadcrumb,
    },
  },
  {
    path: knowledgeOverviewRouteDefinition.path,
    name: knowledgeOverviewRouteDefinition.id,
    component: () => import('../views/KnowledgeOverviewView.vue'),
    meta: {
      title: knowledgeOverviewRouteDefinition.title,
      description: knowledgeOverviewRouteDefinition.description,
      breadcrumb: knowledgeOverviewRouteDefinition.breadcrumb,
    },
  },
  {
    path: '/teaching-research',
    redirect: (to) => ({
      path: resultsRouteDefinition.path,
      query: { ...to.query, tab: 'paper' },
    }),
    meta: {
      title: resultsRouteDefinition.title,
      description: resultsRouteDefinition.description,
      breadcrumb: `${resultsRouteDefinition.breadcrumb} / 试卷评价`,
    },
  },
  {
    path: knowledgeGraphRouteDefinition.path,
    name: knowledgeGraphRouteDefinition.id,
    redirect: to => ({ name: knowledgeOverviewRouteDefinition.id,
      query: { ...to.query, view: 'students' }, hash: to.hash }),
    meta: {
      title: knowledgeGraphRouteDefinition.title,
      description: knowledgeGraphRouteDefinition.description,
      breadcrumb: knowledgeGraphRouteDefinition.breadcrumb,
    },
  },
  {
    path: resultsRouteDefinition.path,
    name: resultsRouteDefinition.id,
    component: () => import('../views/ResultsCenterView.vue'),
    meta: {
      title: resultsRouteDefinition.title,
      description: resultsRouteDefinition.description,
      breadcrumb: resultsRouteDefinition.breadcrumb,
    },
  },
  {
    path: filesRouteDefinition.path,
    redirect: (to) => ({
      path: resultsRouteDefinition.path,
      query: { ...to.query, tab: 'exports' },
    }),
    meta: {
      title: resultsRouteDefinition.title,
      description: resultsRouteDefinition.description,
      breadcrumb: `${resultsRouteDefinition.breadcrumb} / 导出文件`,
    },
  },
  {
    path: reviewRouteDefinition.path,
    name: reviewRouteDefinition.id,
    component: () => import('../views/ReviewQueueView.vue'),
    meta: {
      title: reviewRouteDefinition.title,
      description: reviewRouteDefinition.description,
      breadcrumb: reviewRouteDefinition.breadcrumb,
    },
  },
  {
    path: modelProfilesRouteDefinition.path,
    redirect: (to) => ({
      path: settingsRouteDefinition.path,
      query: { ...to.query, section: 'ai' },
    }),
    meta: {
      title: modelProfilesRouteDefinition.title,
      description: modelProfilesRouteDefinition.description,
      breadcrumb: modelProfilesRouteDefinition.breadcrumb,
    },
  },
  {
    path: settingsRouteDefinition.path,
    name: settingsRouteDefinition.id,
    component: () => import('../views/SettingsHubView.vue'),
    meta: {
      title: settingsRouteDefinition.title,
      description: settingsRouteDefinition.description,
      breadcrumb: settingsRouteDefinition.breadcrumb,
      curriculumScope: false,
    },
  },
  {
    path: '/design-system',
    name: 'design-system',
    component: () => import('../components/design-system/ComponentShowcase.vue'),
    meta: {
      title: '设计系统展示',
      description: '查看基础控件、状态和视觉规范',
      breadcrumb: '设计系统展示',
      curriculumScope: false,
    },
  },
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    component: () => import('../views/NotFoundView.vue'),
    meta: {
      title: '页面未找到',
      description: '请求的页面不存在，当前数据没有改变',
      breadcrumb: '页面未找到',
      curriculumScope: false,
    },
  },
]

export function createAppRouter(history: RouterHistory = createWebHistory()) {
  const router = createRouter({ history, routes })
  router.beforeEach(to => {
    if (to.name === 'results' && to.query.lesson === '1') {
      const query: LocationQueryRaw = { ...to.query, tab: 'lesson' }
      delete query.lesson
      return { path: to.path, query, hash: to.hash, replace: true }
    }
    if (to.name === 'training' && (to.query.mode === 'chapter' || to.query.mode === 'student')) {
      return { name: 'training', query: { ...to.query, mode: 'setup',
        ...(to.query.mode === 'chapter' ? { pick: 'groups' } : {}) }, hash: to.hash, replace: true }
    }
  })
  return router
}
