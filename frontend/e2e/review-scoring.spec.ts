import { execFileSync } from 'node:child_process'
import { pathToFileURL } from 'node:url'
import { expect, test, type Locator, type Page } from '@playwright/test'

import type { LessonState } from '../src/api/review-lessons'
import type { ResultsCenterStudent } from '../src/api/results-center'
import { SESSION_STORAGE_KEY } from '../src/stores/session'

// The suite supplies a synthetic backend. Individual steps can simulate a failed read.
if (!process.env.AI_GRADING_REVIEW_ARTIFACTS) {
  throw new Error('Run tools/run_test_suite.py review with its isolated backend')
}

function scoreInput(page: Page) {
  return page.getByRole('textbox', { name: '第1步给分，满分17', exact: true })
}

async function openAnswer(page: Page) {
  await page.goto('/results?tab=details')
  await page.getByRole('button', { name: /Synthetic Student A，Q1，/ }).click()
  await expect(page).toHaveURL(/\/results\?tab=details/)
  await expect(page.getByRole('dialog', { name: 'Synthetic Student A', exact: true })).toBeVisible()
  // With one rubric step, the existing total prefills the teacher's draft.
  // Opening the draft must not save teacher steps or invent AI step evidence.
  await expect(scoreInput(page)).toHaveValue('12')
  const response = await page.request.get('/api/sessions/1/review/questions/Q1/items?scope=all')
  expect(response.ok()).toBe(true)
  const item = (await response.json()).items.find(
    (entry: { student_code: string }) => entry.student_code === 'SYN-001',
  )
  expect(item).toMatchObject({ score_awarded: 12 })
  expect(item.metadata.teacher_review).toBeUndefined()
  expect(item.metadata.step_assessments ?? []).toEqual([])
  await page.getByRole('button', { name: '看整页', exact: true }).click()
  const paper = page.getByRole('img', { name: '原卷正面', exact: true })
  await expect.poll(() => paper.evaluate((image: HTMLImageElement) => image.naturalWidth)).toBeGreaterThan(0)
}

async function resultScores(page: Page) {
  const response = await page.request.get('/api/sessions/1/results-center')
  expect(response.ok()).toBe(true)
  const payload = await response.json()
  return Object.fromEntries(payload.students.map((student: ResultsCenterStudent) => [
    student.student_code, student.current_score,
  ]))
}

async function expectClassroomFont(locator: Locator) {
  await expect(locator).toBeVisible()
  expect(await locator.evaluate(node => Number.parseFloat(getComputedStyle(node).fontSize))).toBeGreaterThanOrEqual(24)
}

async function imageDimensions(locator: Locator, maxViewportHeight: number) {
  await expect.poll(() => locator.evaluate((image: HTMLImageElement) => image.naturalWidth)).toBeGreaterThan(0)
  const actual = await locator.evaluate((image: HTMLImageElement) => ({
    width: image.getBoundingClientRect().width,
    height: image.getBoundingClientRect().height,
    maxHeight: Number.parseFloat(getComputedStyle(image).maxHeight),
    ratio: image.naturalWidth / image.naturalHeight,
    viewport: window.innerHeight,
  }))
  expect(actual.maxHeight).toBeLessThanOrEqual(actual.viewport * maxViewportHeight + 1)
  expect(actual.height).toBeLessThanOrEqual(actual.maxHeight + 1)
  expect(actual.width / actual.height).toBeCloseTo(actual.ratio, 2)
  return actual
}

test('teacher score survives refresh, a stale window and reopening', async ({ page, browser, baseURL }, testInfo) => {
  testInfo.setTimeout(125_000)
  // Use a process-required question so the teacher can record learning impact.
  const configUrl = '/api/sessions/1/config'
  const configResponse = await page.request.get(configUrl)
  expect(configResponse.ok()).toBe(true)
  const { rubric, answer_key } = await configResponse.json()
  const part = rubric.questions.find((entry: { question_id: string }) => entry.question_id === 'Q1').parts[0]
  part.response_mode = 'process_required'
  expect((await page.request.put(configUrl, { data: { rubric, answer_key } })).ok()).toBe(true)

  const browserErrors: string[] = []
  page.on('pageerror', (error) => browserErrors.push(error.message))
  const confirms: string[] = []
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().endsWith('/review/questions/Q1/confirm')) {
      confirms.push(request.url())
    }
  })
  await page.addInitScript((key) => localStorage.setItem(key, '1'), SESSION_STORAGE_KEY)
  const lessonUrl = '/api/sessions/1/review-lesson'
  await page.goto('/results?tab=lesson&question=Q1')
  await page.getByTestId('lesson-create').click()
  await expect(page.getByText('成绩已同步', { exact: true })).toBeVisible()
  const initialLesson: LessonState = await (await page.request.get(lessonUrl)).json()
  const q1 = initialLesson.deck!.cards.Q1!.items[0]!
  const stepId = q1.parts[0]!.steps[0]!.id
  const firstSample = q1.crop_pool.find(sample => sample.score === 12)!
  const secondSample = q1.crop_pool.find(sample => sample.score === 10)!
  const plan = initialLesson.draft!.plan
  plan.settings.theme_names = false
  const firstCard = plan.cards.Q1!
  firstCard.tier = '精讲'
  firstCard.arranged = true
  const itemPlan = firstCard.items[q1.id]!
  itemPlan.parts[q1.parts[0]!.key] = true
  itemPlan.steps[stepId]!.prompt_html = 'TEST-教师保留的讲解'
  itemPlan.added = [firstSample, secondSample].map((sample, index) => ({
    id: `TEST-sample-${index}`, step: stepId, key: sample.key,
    included: true, focus: null, title: `教师选取原卷 ${index + 1}`,
  }))
  const savedLesson = await page.request.put(lessonUrl, {
    data: { revision: initialLesson.draft!.revision, plan },
  })
  expect(savedLesson.ok()).toBe(true)
  await openAnswer(page)
  await expect(resultScores(page)).resolves.toEqual({ 'SYN-001': 85, 'SYN-002': 70 })

  // A second independent window reads the same revision before the first saves.
  const staleContext = await browser.newContext({ baseURL })
  await staleContext.addInitScript((key) => localStorage.setItem(key, '1'), SESSION_STORAGE_KEY)
  const stalePage = await staleContext.newPage()
  await openAnswer(stalePage)
  try {
    const score = scoreInput(page)
    const confirm = page.getByRole('button', { name: '保存', exact: true })

    await test.step('invalid values and keyboard input do not silently save', async () => {
      for (const value of ['18', '15.5']) {
        await score.fill(value)
        await expect(confirm).toBeDisabled()
        await score.press('Enter')
        await expect(resultScores(page)).resolves.toEqual({ 'SYN-001': 85, 'SYN-002': 70 })
      }
      await score.fill('16')
      await expect(confirm).toBeEnabled()
      await expect(score).toHaveValue('16')
      await expect(resultScores(page)).resolves.toEqual({ 'SYN-001': 85, 'SYN-002': 70 })
    })

    await test.step('saving survives a failed refresh and retry only reads the saved score', async () => {
      await page.getByLabel('本步失分影响', { exact: true }).click()
      await page.locator('.t-select__dropdown:visible').getByText('局部失误（计算或漏写）', { exact: true }).click()
      await expect(confirm).toBeVisible()
      await expect(confirm).toBeEnabled()
      await page.screenshot({ path: testInfo.outputPath('review-before-save.png') })
      const resultsUrl = '**/api/sessions/1/results-center'
      await page.route(resultsUrl, route => route.abort('failed'))
      const saved = page.waitForResponse((response) =>
        response.url().endsWith('/review/questions/Q1/confirm') && response.request().method() === 'POST')
      await confirm.click()
      const response = await saved
      expect(response.status()).toBe(200)
      expect(response.request().postDataJSON().items[0].step_scores[0].learning_impact).toBe('local')
      const drawer = page.getByRole('dialog', { name: 'Synthetic Student A', exact: true })
      await expect(drawer.getByRole('alert')).toContainText('此份评分已保存。页面暂时无法刷新。')
      await expect(resultScores(page)).resolves.toEqual({ 'SYN-001': 89, 'SYN-002': 70 })
      await page.unroute(resultsUrl)
      await drawer.getByRole('button', { name: '重新读取', exact: true }).click()
      await expect(score).toHaveValue('16')
      await expect(drawer.getByText('此份评分已保存。', { exact: true })).toBeVisible()
      expect(confirms).toHaveLength(1)
      await drawer.getByRole('button', { name: '关闭', exact: true }).click()
      await expect(page).toHaveURL(/\/results\?tab=details/)
      const row = page.getByRole('row').filter({ hasText: 'SYN-001' })
      await expect(row.locator('.results-matrix__total strong')).toHaveText('89 / 100')
      await expect(page.getByRole('button', { name: /Synthetic Student A，Q1，教师已确认，得分 16/ })).toBeVisible()
      await expect(resultScores(page)).resolves.toEqual({ 'SYN-001': 89, 'SYN-002': 70 })
    })

    await test.step('a stale window keeps its draft and cannot overwrite the saved score', async () => {
      await scoreInput(stalePage).fill('15')
      const rejected = stalePage.waitForResponse((response) =>
        response.url().endsWith('/review/questions/Q1/confirm') && response.request().method() === 'POST')
      await stalePage.getByRole('button', { name: '保存', exact: true }).click()
      expect((await rejected).status()).toBe(409)
      await expect(stalePage.getByRole('alert')).toContainText('草稿已保留')
      await expect(scoreInput(stalePage)).toHaveValue('15')
      await expect(resultScores(stalePage)).resolves.toEqual({ 'SYN-001': 89, 'SYN-002': 70 })
      await stalePage.screenshot({ path: testInfo.outputPath('stale-window-draft-retained.png') })
    })

    await test.step('refresh and a fresh browser context read the persisted teacher score', async () => {
      await page.reload()
      await expect(page.getByRole('button', { name: /Synthetic Student A，Q1，教师已确认，得分 16/ })).toBeVisible()
      const freshContext = await browser.newContext({ baseURL })
      try {
        await freshContext.addInitScript((key) => localStorage.setItem(key, '1'), SESSION_STORAGE_KEY)
        const freshPage = await freshContext.newPage()
        await freshPage.goto('/results?tab=details')
        await freshPage.getByRole('button', { name: /Synthetic Student A，Q1，教师已确认，得分 16/ }).click()
        await expect(scoreInput(freshPage)).toHaveValue('16')
        await expect(freshPage.getByLabel('本步失分影响', { exact: true }).locator('input')).toHaveValue('局部失误（计算或漏写）')
        await freshPage.getByRole('button', { name: '去复核页细看', exact: true }).click()
        await expect(freshPage.getByRole('textbox', { name: '第1步 给分，满分17', exact: true })).toHaveValue('16')
        await freshPage.screenshot({ path: testInfo.outputPath('review-reopened.png') })
      } finally {
        await freshContext.close()
      }
      await page.screenshot({ path: testInfo.outputPath('results-after-refresh.png') })
    })

    await test.step('classroom follows the final score on reopening and at export', async () => {
      await page.goto('/results?tab=lesson&question=Q1')
      await expect(page.getByText('成绩已同步', { exact: true })).toBeVisible()
      const synced: LessonState = await (await page.request.get(lessonUrl)).json()
      expect(synced.deck!.cards.Q1!.rate).toBeCloseTo((16 + 10) / 34)
      expect(synced.draft!.plan.cards.Q1).toMatchObject({
        tier: '精讲', arranged: true,
        items: { [q1.id]: { steps: { [stepId]: { prompt_html: 'TEST-教师保留的讲解' } },
          added: itemPlan.added } },
      })

      await stalePage.goto('/results?tab=details')
      await stalePage.getByRole('button', { name: /Synthetic Student A，Q1，教师已确认，得分 16/ }).click()
      await scoreInput(stalePage).fill('17')
      const confirmed = stalePage.waitForResponse(response =>
        response.url().endsWith('/review/questions/Q1/confirm') && response.request().method() === 'POST')
      await stalePage.getByRole('button', { name: '保存', exact: true }).click()
      expect((await confirmed).status()).toBe(200)
      await expect(resultScores(stalePage)).resolves.toEqual({ 'SYN-001': 90, 'SYN-002': 70 })

      await page.getByRole('button', { name: '按通病串讲', exact: true }).click()
      await page.getByRole('button', { name: '导出 HTML 课件', exact: true }).click()
      const htmlLink = page.getByRole('link', { name: '打开课件', exact: true })
      await expect(htmlLink).toBeVisible()
      const htmlResponse = await page.request.get((await htmlLink.getAttribute('href'))!)
      expect(htmlResponse.ok()).toBe(true)
      const html = await htmlResponse.text()
      const exportedDeck: unknown = JSON.parse(html.match(/id="lesson-data">([^<]+)<\/script>/)![1]!)
      expect(exportedDeck).toMatchObject({
        view: 'themes',
        cards: { Q1: { rate: expect.closeTo((17 + 10) / 34), items: [{ lost: 1 }] } },
      })
      expect(html).not.toMatch(/SYN-00[12]|Synthetic Student [AB]/)

      const refreshed: LessonState = await (await page.request.get(lessonUrl)).json()
      const savedItem = refreshed.draft!.plan.cards.Q1!.items[q1.id]!
      expect(savedItem.steps[stepId]!.prompt_html).toBe('TEST-教师保留的讲解')
      expect(savedItem.added.map(sample => sample.key)).toEqual([secondSample.key])

      await page.getByRole('button', { name: '全屏预览', exact: true }).click()
      const classroom = page.getByRole('dialog', { name: '全屏预览整堂课' })
      await expect(classroom.getByRole('heading', { name: '考情与亮点表扬' })).toBeVisible()
      const preview = await page.request.get(lessonUrl + '/classroom', { params: { revision: refreshed.draft!.revision } })
      expect(await preview.json()).toEqual(exportedDeck)
      await classroom.getByRole('button', { name: '目录', exact: true }).click()
      await classroom.getByRole('navigation', { name: '讲评目录' }).getByRole('button', { name: '第 1 题', exact: true }).click()
      await expect(classroom.getByRole('heading', { name: '看病灶' })).toBeVisible()
      await expect(classroom.locator('.lp-solution')).toHaveCount(0)
      await page.keyboard.press('PageDown')
      await expect(classroom.getByRole('heading', { name: '看真卷 · 找茬对比' })).toBeVisible()
      await expect(classroom.getByRole('region', { name: '题干' })).toBeVisible()
      await expect(classroom).not.toContainText(/SYN-00[12]|Synthetic Student [AB]/)
      await page.keyboard.press('ArrowRight')
      await expect(classroom.getByRole('heading', { name: '落通法 · 明规范' })).toBeVisible()
      await page.keyboard.press('Escape')
      await expect(classroom).toHaveCount(0)

      await page.getByRole('button', { name: '教师手持讲评单', exact: true }).click()
      const handout = page.getByRole('dialog', { name: '教师手持讲评单 · 含学生名单' })
      await expect(handout.frameLocator('iframe').getByText('Synthetic Student B', { exact: false }).first()).toBeVisible()
      await handout.getByRole('button', { name: '关闭', exact: true }).click()

      const downloaded = page.waitForEvent('download')
      await page.getByTestId('lesson-download').click()
      const standalone = testInfo.outputPath('classroom-offline.html')
      await (await downloaded).saveAs(standalone)
      const offline = await browser.newContext({ offline: true, hasTouch: true, viewport: { width: 1280, height: 850 } })
      try {
        const projector = await offline.newPage()
        await projector.goto(pathToFileURL(standalone).href)
        await expect(projector.getByRole('heading', { name: '考情与亮点表扬' })).toBeVisible()
        await projector.keyboard.press('PageDown')
        await expect(projector.getByRole('heading', { name: '本场通病诊断' })).toBeVisible()
        await projector.getByRole('button', { name: '目录', exact: true }).click()
        await projector.getByRole('navigation', { name: '讲评目录' }).getByRole('button', { name: '第 1 题', exact: true }).click()
        const canvas = projector.locator('canvas')
        const blank = await canvas.evaluate((element: HTMLCanvasElement) => element.toDataURL())
        await projector.getByRole('button', { name: '画笔', exact: true }).click()
        await projector.getByRole('button', { name: '红笔', exact: true }).click()
        const rect = (await canvas.boundingBox())!
        await projector.touchscreen.tap(rect.x + 60, rect.y + 90)
        expect(await canvas.evaluate((element: HTMLCanvasElement) => element.toDataURL())).not.toBe(blank)
        await projector.getByRole('button', { name: '画笔', exact: true }).click()
        await expect(canvas).toHaveCSS('pointer-events', 'none')
        await projector.keyboard.press('PageDown')
        await projector.keyboard.press('Space')
        await expect(projector.getByRole('heading', { name: '落通法 · 明规范' })).toBeVisible()
        await projector.keyboard.press('PageDown')
        expect(await canvas.evaluate((element: HTMLCanvasElement) => element.toDataURL())).toBe(blank)
        await projector.keyboard.press('PageUp')
        await expect(projector.getByRole('heading', { name: '落通法 · 明规范' })).toBeVisible()
      } finally {
        await offline.close()
      }
      await page.screenshot({ path: testInfo.outputPath('lesson-score-synced.png') })
    })

    await test.step('classroom shows named themes, two-beat choices and one part at a time', async () => {
      execFileSync(process.env.AI_GRADING_REVIEW_PYTHON!, [
        '-B', 'tools/run_project_module.py', 'tests.api_e2e.harness', '--seed-classroom-round-two', '1',
      ], { cwd: '..', encoding: 'utf8', windowsHide: true })
      await page.reload()
      await expect(page.getByLabel('通病页显示人名')).toBeChecked()
      const embeddedStem = page.locator('.lp-embedded .lp-stem-text').getByText('合成大屏题干', { exact: true })
      await expect(embeddedStem).toBeVisible()
      expect(await embeddedStem.evaluate(node => Number.parseFloat(getComputedStyle(node).fontSize))).toBeLessThan(24)
      await page.getByRole('button', { name: '全屏预览', exact: true }).click()
      const projector = page.getByRole('dialog', { name: '全屏预览整堂课' })
      await expectClassroomFont(projector.locator('.lp-stat dt').first())
      await page.keyboard.press('PageDown')
      await expect(projector.getByRole('heading', { name: '本场通病诊断' })).toBeVisible()
      await expectClassroomFont(projector.locator('.lp-theme-count'))
      await expect(projector).toContainText('第 1、6 题 · 涉及 1 人')
      await expect(projector).toContainText('Synthetic Student B（Synthetic Class）')

      await projector.getByRole('button', { name: '目录', exact: true }).click()
      await projector.getByRole('navigation', { name: '讲评目录' }).getByRole('button', { name: /第 1 题.*（1）问/ }).click()
      await expectClassroomFont(projector.getByText('合成大屏题干', { exact: true }))
      const causeExample = projector.locator('.lp-cause').filter({ hasText: '漏写等量依据' }).locator('.lp-cause-example')
      await expectClassroomFont(causeExample)
      await expect(causeExample).toContainText('未核对给定等式')
      await expect(projector).not.toContainText(/Synthetic Student|SYN-00[12]|首次失分分散在多步/)
      await imageDimensions(projector.getByRole('region', { name: '题干' }).getByRole('img'), .35)
      await page.keyboard.press('PageDown')
      const pair = projector.locator('.lp-sample-pair')
      await expect(pair.locator('figure')).toHaveCount(2)
      await expect(projector.getByRole('button', { name: '对照卷', exact: true })).toHaveCSS('min-height', '44px')
      const sample = pair.getByRole('img', { name: '错卷样本', exact: true })
      const fitted = await imageDimensions(sample, .55)
      await projector.getByRole('button', { name: '放大错卷样本', exact: true }).click()
      await expect(projector.locator('.lp-sample-zoomed')).toBeVisible()
      expect((await sample.boundingBox())!.width).toBeGreaterThan(fitted.width)
      await expect(projector.getByRole('region', { name: '题干' })).toBeVisible()
      await projector.getByRole('button', { name: '还原错卷样本', exact: true }).click()
      await imageDimensions(sample, .55)

      await page.keyboard.press('PageDown')
      await expect(projector.locator('.lp-answer-box')).toContainText('第一问参考值')
      await expectClassroomFont(projector.getByText('第一问独立推导', { exact: true }))
      await expect(projector).not.toContainText('第二问独立推导')
      await page.keyboard.press('PageDown')
      await expect(projector.locator('.lp-item-label')).toHaveText('当前小问 （2）')
      await projector.getByRole('group', { name: '小问快捷切换' }).getByRole('button', { name: '（1）', exact: true }).click()
      await expect(projector.locator('.lp-item-label')).toHaveText('当前小问 （1）')
      await projector.getByRole('button', { name: '目录', exact: true }).click()
      await projector.getByRole('navigation', { name: '讲评目录' }).getByRole('button', { name: '第 6 题', exact: true }).click()
      await expectClassroomFont(projector.locator('.lp-correct-answer'))
      await expect(projector.locator('.lp-correct-answer')).toContainText('答对 1 人')
      await expect(projector.locator('.lp-bar-correct .lp-bar-answer')).toHaveText('C')
      await expectClassroomFont(projector.getByText('把充分条件当成必要条件', { exact: true }))
      await expect(projector).toContainText('把推理方向倒置')
      await page.keyboard.press('PageDown')
      await expect(projector.getByRole('heading', { name: '落通法 · 明规范' })).toBeVisible()
      await expect(projector.locator('.lp-answer-box')).toHaveText('参考答案C')
      await expect(projector).toContainText('由已知条件逐项验证')
      await page.keyboard.press('PageDown')
      await expect(projector.getByRole('heading', { name: '订正清单' })).toBeVisible()
      await expect(projector).not.toContainText('忽略已知条件')
      await page.keyboard.press('Escape')
      await expect(projector).toHaveCount(0)

      const htmlLink = page.getByRole('link', { name: '打开课件', exact: true })
      async function exportHtml() {
        await page.getByRole('button', { name: '导出 HTML 课件', exact: true }).click()
        await expect(htmlLink).toBeVisible()
        return (await page.request.get((await htmlLink.getAttribute('href'))!)).text()
      }
      const named = await exportHtml()
      expect(named).toContain('Synthetic Student B（Synthetic Class）')
      expect(named).not.toContain('SYN-002')
      await page.getByLabel('通病页显示人名').uncheck()
      await expect(htmlLink).toHaveCount(0)
      const anonymous = await exportHtml()
      expect(anonymous).toContain('忽略已知条件')
      expect(anonymous).not.toMatch(/Synthetic Student|SYN-00[12]/)
      await page.getByRole('button', { name: '全屏预览', exact: true }).click()
      await expect(projector.getByRole('heading', { name: '考情与亮点表扬' })).toBeVisible()
      await page.keyboard.press('PageDown')
      await expect(projector).toContainText('第 1、6 题 · 涉及 1 人')
      await expect(projector).not.toContainText('Synthetic Student B')
      await page.keyboard.press('Escape')
    })

    expect(browserErrors).toEqual([])
  } finally {
    await staleContext.close()
  }
})

test('batch step confirmation saves complete teacher attribution and reopening reads it', async ({ page }, testInfo) => {
  await page.addInitScript((key) => localStorage.setItem(key, '1'), SESSION_STORAGE_KEY)
  await page.goto('/grading?session=1&question=Q1')
  await page.locator('#review-scope').click()
  await page.locator('.t-select__dropdown:visible').getByText('全部答卷', { exact: true }).click()
  await page.getByRole('combobox', { name: '搜索学生' }).fill('Synthetic Student B')
  await expect(page.getByTestId('review-answer-sheet')).toHaveCount(1)
  const card = page.getByTestId('review-answer-sheet').filter({ hasText: 'Synthetic Student B' })
  const score = card.locator('.review-step-cell > input').first()
  await expect(score).toBeVisible()
  await score.fill('15')
  await expect(card.locator('.review-answer-sheet__decision-side')).toContainText('合计 15 / 17')
  const notes = card.getByRole('textbox', { name: '本步扣分原因' })
  await expect(notes).toHaveAttribute('tabindex', '-1')
  await notes.fill('TEST-review：教师确认计算错误')
  const response = page.waitForResponse(response => response.url().endsWith('/review/questions/Q1/confirm') && response.request().method() === 'POST')
  await expect(page.getByTestId('confirm-batch')).toBeEnabled()
  await page.getByTestId('confirm-batch').click()
  const saved = await response
  expect(saved.status()).toBe(200)
  const inputs = saved.request().postDataJSON().items
  expect(inputs).toHaveLength(1)
  expect(inputs[0].step_scores).toEqual([{ part_id: 'Q1', step_id: 'S1', score_awarded: 15,
    teacher_note: 'TEST-review：教师确认计算错误', carried_error_from: null }])
  await page.reload()
  await page.locator('#review-scope').click()
  await page.locator('.t-select__dropdown:visible').getByText('全部答卷', { exact: true }).click()
  await page.getByRole('combobox', { name: '搜索学生' }).fill('Synthetic Student B')
  const persisted = await page.request.get('/api/sessions/1/review/questions/Q1/items?scope=all')
  const item = (await persisted.json()).items.find((entry: { student_name: string }) => entry.student_name === 'Synthetic Student B')
  expect(item.metadata.teacher_review.steps).toEqual([expect.objectContaining({
    deduction_source: 'teacher', teacher_note: 'TEST-review：教师确认计算错误', score_awarded: 15,
  })])
  await expect(card.getByRole('textbox', { name: '本步扣分原因' })).toHaveValue('TEST-review：教师确认计算错误')
  await page.screenshot({ path: testInfo.outputPath('batch-review-reopened.png') })

  await test.step('imported diagnostics save independently from final scores and survive reopening', async () => {
    const ordinary = await (await page.request.get('/api/sessions/1')).json()
    const created = await page.request.post('/api/sessions', { data: {
      name: 'TEST imported answer diagnosis', kind: 'zhixue_import', exam_date: '2026-10-21',
      rubric_path: ordinary.rubric_path, answer_key_path: ordinary.answer_key_path,
    } })
    expect(created.status()).toBe(201)
    const importedId = (await created.json()).id as number
    const uploaded = await page.request.post(`/api/sessions/${importedId}/score-import/uploads`, {
      headers: { 'x-upload-filename': 'other-system.csv', 'content-type': 'application/octet-stream' },
      data: Buffer.from('学生姓名,总分,第1题,第2题,第3题,第4题,第5题,第6题\nSynthetic Student A,85,12,15,15,14,14,15\n'),
    })
    expect(uploaded.status()).toBe(201)
    const uploadId = (await uploaded.json()).upload_id
    const preview = await page.request.post(`/api/sessions/${importedId}/score-import/preview`, { data: { upload_ids: [uploadId] } })
    const imported = await page.request.post(`/api/sessions/${importedId}/score-import/confirm`, { data: {
      upload_ids: [uploadId], preview_revision: (await preview.json()).preview_revision,
    } })
    expect(imported.ok()).toBe(true)
    // Seed only the model result in the runner's synthetic database. The browser
    // reads and confirms through production APIs, with no model configuration.
    const uploadImages = JSON.parse(execFileSync(process.env.AI_GRADING_REVIEW_PYTHON!, [
      '-B', 'tools/run_project_module.py', 'tests.api_e2e.harness', '--seed-import-diagnosis', String(importedId),
    ], { cwd: '..', encoding: 'utf8', windowsHide: true }).trim()) as string[]
    await page.evaluate(([key, id]) => localStorage.setItem(key!, id!), [SESSION_STORAGE_KEY, String(importedId)])
    await page.goto(`/sessions/${importedId}/import`)
    await page.getByRole('button', { name: '第 1 题', exact: true }).click()
    await expect(page.locator('.import-card-viewport svg')).toHaveAttribute('viewBox', '0 0 212 212')
    await expect(page.getByRole('button', { name: '开始作答诊断', exact: true })).toHaveCount(0)
    await page.goto(`/grading?session=${importedId}`)
    await expect(page.getByRole('heading', { name: '作答诊断复核' })).toBeVisible()
    await expect(page.getByText('返回已保存，待接收', { exact: false })).toBeVisible()
    const recoveryButton = page.getByRole('button', { name: '接收已有返回（免费）' })
    const recoveryStatus = page.locator('.import-diagnosis [role="status"]')
    const recoveryAlert = page.locator('.import-diagnosis [role="alert"]')
    const recoveryUrl = `**/api/sessions/${importedId}/score-import/diagnosis/recover`
    const diagnosesUrl = `**/api/sessions/${importedId}/score-import/diagnoses?*`
    await page.route(diagnosesUrl, route => route.abort())
    await page.route(recoveryUrl, route => route.abort(), { times: 1 })
    await recoveryButton.click()
    await expect(recoveryStatus).toContainText('接收结果待核对')
    await expect(recoveryAlert).toContainText('诊断列表刷新失败')
    await recoveryButton.click()
    await expect(recoveryStatus).toContainText('已在本机接收原返回，模型请求 0 次')
    await expect(recoveryAlert).toContainText('诊断列表刷新失败')
    await page.unroute(diagnosesUrl)
    await page.getByRole('button', { name: '刷新结果', exact: true }).click()
    await expect(page.getByLabel('识别作答')).toHaveValue('TEST ambiguous writing')
    await page.getByLabel('达成状态').click()
    await page.locator('.t-select__dropdown:visible').getByText('未达成', { exact: true }).click()
    await page.getByLabel('错误类型').click()
    await page.locator('.t-select__dropdown:visible').getByText('独立错误', { exact: true }).click()
    await page.getByLabel('原卷依据').fill('TEST teacher checked the visible expression')
    await page.getByRole('button', { name: '确认诊断', exact: true }).click()
    await expect(page.locator('.import-diagnosis [role="status"]')).toContainText('诊断已保存')
    await page.reload()
    await page.locator('.diagnosis-toolbar label').filter({ hasText: '只看待处理' }).click()
    await expect(page.getByLabel('只看待处理')).not.toBeChecked()
    await page.getByRole('button', { name: /Synthetic Student A.*第 1 题/ }).click()
    await expect(page.getByLabel('原卷依据')).toHaveValue('TEST teacher checked the visible expression')
    const scores = await (await page.request.get(`/api/sessions/${importedId}/results-center`)).json()
    expect(scores.students[0].current_score).toBe(85)
    await page.screenshot({ path: testInfo.outputPath('import-diagnosis-reopened.png') })

    // Only the printed-label OCR boundary is synthetic. Upload, filename matching,
    // saved front/back mappings and reopening all use production APIs.
    await page.goto(`/sessions/${importedId}/import`)
    const students = (await (await page.request.get('/api/students')).json()).items
    const owners = ['SYN-001', 'SYN-002'].map(code => students.find((s: { student_code: string }) => s.student_code === code).id as number)
    const cardsUrl = `/api/sessions/${importedId}/score-import/cards`
    let proposals = 0
    await page.route(`**${cardsUrl}/*/proposal?reuse_layout=true`, async route => {
      const current = (await (await page.request.get(cardsUrl)).json()).items as { id: number; card_side: string }[]
      const id = Number(new URL(route.request().url()).pathname.split('/').at(-2))
      const item = current.find(p => p.id === id)!
      proposals++
      await route.fulfill({ json: { student_id: null,
        regions: [{ question_id: item.card_side === 'front' ? 'Q2' : 'Q3', x: 10, y: 20, w: 200, h: 200 }],
        layout_source_id: null, message: '' } })
    })
    const names = ['01_Synthetic Student A(1).png', '01_Synthetic Student A(2).png',
      '02_Synthetic Student B（1）.png', '02_Synthetic Student B（2）.png']
    const addCards = page.getByText('添加答题卡', { exact: true })
    await expect(addCards).toHaveAttribute('aria-disabled', 'false')
    await addCards.click()
    const [fileChooser] = await Promise.all([
      page.waitForEvent('filechooser'),
      page.getByRole('button', { name: '选择图片或 PDF', exact: true }).click(),
    ])
    await fileChooser.setFiles(uploadImages.map((bytes, i) => ({
      name: names[i]!, mimeType: 'image/png', buffer: Buffer.from(bytes, 'base64'),
    })))
    await expect(page.locator('.import-cards-message')).toContainText('整理完成')
    expect(proposals).toBe(2)
    await page.unroute(`**${cardsUrl}/*/proposal?reuse_layout=true`)
    await page.getByRole('button', { name: /Synthetic Student B.*有题号未定位/ }).click()
    await page.getByRole('button', { name: '第 3 题', exact: true }).click()
    await expect(page.locator('.import-card-viewport svg')).toHaveAttribute('aria-label', 'Synthetic Student B · 反面 · 第 3 题')
    await expect(page.locator('.import-card-viewport svg')).toHaveAttribute('viewBox', '0 8 222 224')
    await page.getByRole('button', { name: '正面', exact: true }).click()
    await page.getByRole('button', { name: '调整对应', exact: true }).click()
    await expect(page.getByRole('checkbox', { name: /题框调整应用到同一面的 2 张图片/ })).toBeChecked()
    const ownerPicker = page.getByRole('combobox', { name: '这张图片的学生', exact: true })
    await expect(ownerPicker).toHaveValue(/Synthetic Student B/)
    await ownerPicker.fill('TEST-no-such-student')
    await expect(page.getByText('没有匹配的学生', { exact: true })).toBeVisible()
    await ownerPicker.press('Escape')
    await expect(ownerPicker).toHaveValue(/Synthetic Student B/)
    await page.getByRole('button', { name: '清除已选学生', exact: true }).click()
    await expect(ownerPicker).toHaveValue('')
    await ownerPicker.fill('SYN-002')
    await page.getByRole('option', { name: /Synthetic Student B.*SYN-002/ }).waitFor({ state: 'visible' })
    await page.screenshot({ path: testInfo.outputPath('student-select-popup.png') })
    await ownerPicker.press('ArrowDown')
    await ownerPicker.press('Enter')
    await expect(ownerPicker).toHaveValue(/Synthetic Student B/)
    await page.route(`**${cardsUrl}/*/proposal?reuse_layout=false`, route => route.fulfill({ json: {
      regions: [{ question_id: 'Q4', x: 20, y: 40, w: 210, h: 210 }],
      student_id: null, layout_source_id: null, message: '',
    } }))
    await page.getByRole('button', { name: '重新识别题框', exact: true }).click()
    await expect(page.locator('.import-cards-message')).toContainText('题框已重新识别')
    await page.getByRole('button', { name: '保存调整', exact: true }).click()
    await expect(page.locator('.import-cards-message')).toContainText('题框已应用到同一面的 2 张图片')
    await page.reload()
    const reopened = (await (await page.request.get(cardsUrl)).json()).items as { filename: string; student_id: number; card_side: string; regions: unknown[] }[]
    const updated = names.map(name => reopened.find(p => p.filename === name)!)
    expect(updated.map(p => p.student_id)).toEqual([owners[0], owners[0], owners[1], owners[1]])
    expect(updated.map(p => p.card_side)).toEqual(['front', 'back', 'front', 'back'])
    expect(updated.filter(p => p.card_side === 'front').map(p => p.regions)).toEqual(Array(2).fill([{ question_id: 'Q4', x: 20, y: 40, w: 210, h: 210 }]))
    expect(updated.filter(p => p.card_side === 'back').map(p => p.regions)).toEqual(Array(2).fill([{ question_id: 'Q3', x: 10, y: 20, w: 200, h: 200 }]))
    expect((await (await page.request.get(`/api/sessions/${importedId}/results-center`)).json()).students[0].current_score).toBe(85)
    await page.getByRole('combobox', { name: '查找学生答题卡' }).fill('Synthetic Student B')
    await page.getByRole('button', { name: /Synthetic Student B.*有题号未定位/ }).click()
    await page.getByRole('button', { name: '第 4 题', exact: true }).click()
    await expect(page.locator('.import-card-viewport svg')).toHaveAttribute('aria-label', 'Synthetic Student B · 正面 · 第 4 题')
    await page.locator('.import-cards-browser').scrollIntoViewIfNeeded()
    await page.screenshot({ path: testInfo.outputPath('import-cards-reopened.png') })
  })
})
