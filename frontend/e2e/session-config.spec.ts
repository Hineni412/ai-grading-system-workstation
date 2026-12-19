import { execFileSync } from 'node:child_process'
import { expect, test, type Page } from '@playwright/test'
import { SESSION_STORAGE_KEY } from '../src/stores/session'

interface Scenario { session_id: number; scan_file: string }

async function scenario(page: Page, options: { hold?: boolean; fail_second_student?: boolean } = {}): Promise<Scenario> {
  const response = await page.request.post('/__test__/grading-scenarios', { data: options })
  expect(response.status()).toBe(200)
  const data = await response.json() as Scenario
  await page.addInitScript(([key, value]) => localStorage.setItem(key!, value!), [SESSION_STORAGE_KEY, String(data.session_id)])
  return data
}

async function calls(page: Page, id: number): Promise<string[]> {
  const response = await page.request.get(`/__test__/grading-scenarios/${id}/calls`)
  expect(response.ok()).toBe(true)
  return (await response.json()).calls
}

async function workspace(page: Page, id: number) {
  const response = await page.request.get(`/api/sessions/${id}/grading-workspace`)
  expect(response.ok()).toBe(true)
  return response.json()
}

async function scores(page: Page, id: number): Promise<Record<string, number>> {
  const response = await page.request.get(`/api/sessions/${id}/results-center`)
  expect(response.ok()).toBe(true)
  const result = await response.json()
  return Object.fromEntries(result.students.map((student: { student_code: string; current_score: number }) =>
    [student.student_code, student.current_score]))
}

async function begin(page: Page, data: Scenario) {
  await page.goto(`/sessions/${data.session_id}/grading-run`)
  await page.locator('.scan-drop input[type=file]').setInputFiles(data.scan_file)
  await expect(page.getByRole('button', { name: '开始预检', exact: true })).toBeEnabled()
  await page.getByRole('button', { name: '开始预检', exact: true }).click()
  await expect(page.locator('[data-scan-reconciliation]')).toContainText(/有效可批改\s*2\s*份/)
  await page.getByRole('button', { name: '进入批改', exact: true }).click()
  await page.locator('[data-grading-mode="ai"]').click()
  await expect(page.locator('.grading-plan')).toHaveAttribute('data-status', 'ready')
  expect(await calls(page, data.session_id)).toEqual([])
  await page.getByRole('button', { name: '确认并开始 AI 批改', exact: true }).click()
}

async function complete(page: Page, id: number) {
  await expect(page.locator('[data-review-status]')).toBeVisible()
  await expect.poll(async () => (await workspace(page, id)).grading_run.state).toBe('completed')
}

test('saved configuration runs through upload, preflight, grading, teacher review and Excel download', async ({ page }, testInfo) => {
  const data = await scenario(page)
  const id = data.session_id
  await page.goto('/sessions')
  await expect(page.getByRole('heading', { name: '本场赋分', exact: true })).toBeVisible()
  const question = page.getByRole('region', { name: 'Q1评分标准', exact: true })
  const panel = page.locator('#rubric-detail')
  await expect(panel.locator('.rubric-detail__body')).toBeVisible()
  await expect(panel.getByRole('button', { name: '收起', exact: true })).toHaveCount(0)
  const width = (await question.boundingBox())!.width
  const points = question.locator('.rubric-unit-card__score').first()
  const initial = await points.inputValue()
  await points.click()
  await page.mouse.wheel(0, 120)
  await expect(points).toBeFocused()
  await expect(points).toHaveValue(initial)
  await question.getByRole('button', { name: '参考解答与补充规则', exact: true }).click()
  const detail = page.getByRole('complementary', { name: 'Q1', exact: true })
  await expect(detail).toBeVisible()
  expect((await question.boundingBox())!.width).toBe(width)
  await detail.getByRole('button', { name: '编辑参考解答与小问规则', exact: true }).click()
  const answer = detail.getByRole('textbox', { name: / 标准答案$/ })
  await answer.fill('TEST revised reference answer')
  await answer.press('Tab')
  await page.getByRole('button', { name: /^当前考试/ }).click()
  await page.getByRole('link', { name: '新建考试', exact: true }).click()
  await expect(page.getByRole('alertdialog')).toContainText('未保存修改')
  await page.getByRole('alertdialog').getByRole('button', { name: '取消', exact: true }).click()
  await expect(answer).toHaveValue('TEST revised reference answer')
  await page.getByRole('button', { name: '保存评分依据', exact: true }).click()
  await expect(page.getByText('评分依据已保存', { exact: false })).toBeVisible()
  await page.goto(`/sessions/${id}/regions`)
  await page.getByRole('button', { name: '完成标定', exact: true }).click()
  await page.getByRole('alertdialog').getByRole('button', { name: '保存', exact: true }).click()
  await expect(page).toHaveURL(new RegExp(`/sessions/${id}/grading-run$`))
  await begin(page, data)
  await complete(page, id)
  const diagnostics = await (await page.request.get(`/__test__/grading-scenarios/${id}/calls`)).json()
  expect(await scores(page, id), JSON.stringify(diagnostics)).toEqual({ 'SYN-001': 85, 'SYN-002': 70 })
  await page.locator('[data-question-tile="Q1"]').click()
  const card = page.getByTestId('review-answer-sheet').filter({ hasText: 'Synthetic Student A' })
  const score = card.locator('.review-step-cell > input').first()
  await expect(score).toHaveValue('12')
  await score.fill('16')
  await page.getByTestId('confirm-batch').click()
  await expect.poll(() => scores(page, id)).toEqual({ 'SYN-001': 89, 'SYN-002': 70 })
  await page.goto(`/results?session=${id}&tab=details`)
  await page.getByRole('button', { name: '导出文件', exact: true }).click()
  await page.getByTestId('generate-score_excel').click()
  await page.getByTestId('submit-score-excel').click()
  const downloadButton = page.getByRole('dialog', { name: '导出文件', exact: true })
    .getByRole('listitem').filter({ has: page.getByText('成绩表', { exact: true }) })
    .getByRole('button', { name: '下载', exact: true })
  await expect(downloadButton).toBeVisible()
  const downloading = page.waitForEvent('download')
  await downloadButton.click()
  const reportPath = testInfo.outputPath('graded-scores.xlsx')
  await (await downloading).saveAs(reportPath)
  const verified = execFileSync(process.env.AI_GRADING_REVIEW_PYTHON!, [
    '-B', 'tools/run_project_module.py', 'tests.api_e2e.harness', '--inspect-score-export', reportPath,
  ], { cwd: '..', encoding: 'utf-8', windowsHide: true })
  expect(JSON.parse(verified)).toEqual({ total: 89,
    columns: ['班级', '学号', '学生姓名', '题号', '满分', 'AI 得分', '人工得分', '最终得分'],
    rows: [{ '班级': 'Synthetic Class', '学号': 'SYN-001', '学生姓名': 'Synthetic Student A',
      '题号': 'Q1', '满分': 17, 'AI 得分': 12, '人工得分': 16, '最终得分': 16 }],
  })
  await page.reload()
  expect(await scores(page, id)).toEqual({ 'SYN-001': 89, 'SYN-002': 70 })
  expect(await calls(page, id)).toHaveLength(12)
})

test('a partial model failure stays ungraded and retry requests only the missing answers', async ({ page }) => {
  const data = await scenario(page, { fail_second_student: true })
  const id = data.session_id
  await begin(page, data)
  await complete(page, id)
  expect(await calls(page, id)).toHaveLength(12)
  const before = await (await page.request.get(`/api/sessions/${id}/results-center`)).json()
  const missing = before.students.find((student: { student_code: string }) => student.student_code === 'SYN-002')
  expect(missing.items.every((item: { score_awarded: number | null }) => item.score_awarded === null)).toBe(true)
  await expect(page.locator('[data-review-status]')).toContainText('处理失败 6')
  await page.request.post(`/__test__/grading-scenarios/${id}/release`)
  await page.locator('[data-step-id="grade"]').click()
  await page.getByRole('button', { name: '仅重试失败项', exact: true }).click()
  await complete(page, id)
  await expect.poll(() => scores(page, id)).toEqual({ 'SYN-001': 85, 'SYN-002': 70 })
  const sent = await calls(page, id)
  expect(sent.filter(call => call.startsWith(`grading:${id}:1:`))).toHaveLength(6)
  expect(sent.filter(call => call.startsWith(`grading:${id}:2:`))).toHaveLength(12)
  await page.reload()
  await expect(page.locator('[data-review-status]')).toBeVisible()
  expect(await scores(page, id)).toEqual({ 'SYN-001': 85, 'SYN-002': 70 })
})

test('refreshing and reopening an active run preserves its identity and sends no duplicate requests', async ({ page }) => {
  const data = await scenario(page, { hold: true })
  const id = data.session_id
  try {
    await begin(page, data)
    await expect.poll(async () => (await calls(page, id)).length).toBeGreaterThan(0)
    const original = await workspace(page, id)
    await page.reload()
    await expect(page.getByRole('progressbar', { name: '批改运行进度', exact: true })).toBeVisible()
    await page.goto('/workbench')
    await page.goto(`/sessions/${id}/grading-run`)
    await expect(page.getByRole('progressbar', { name: '批改运行进度', exact: true })).toBeVisible()
    const reopened = await workspace(page, id)
    expect(reopened.grading_run.run_id).toBe(original.grading_run.run_id)
    expect(reopened.grading_run.job_id).toBe(original.grading_run.job_id)
  } finally {
    await page.request.post(`/__test__/grading-scenarios/${id}/release`)
  }
  await complete(page, id)
  expect(await scores(page, id)).toEqual({ 'SYN-001': 85, 'SYN-002': 70 })
  expect(await calls(page, id)).toHaveLength(12)
})

test('an official account saves a typed model and preserves a separately configured model after editing', async ({ page }) => {
  const account = 'TEST-Gemini-model-input'
  const endpoint = `/api/model-profiles/${account}`
  await page.goto('/settings?section=ai')
  const panel = page.getByRole('article', { name: 'AI 服务' })
  const dialog = page.getByRole('dialog')
  const model = dialog.getByRole('textbox', { name: '默认模型', exact: true })
  const save = dialog.getByRole('button', { name: '保存', exact: true })
  await panel.getByRole('button', { name: '添加服务' }).click()
  await dialog.getByRole('button', { name: 'Google Gemini' }).click()
  await dialog.getByLabel('账号名称').fill(account)
  await dialog.getByLabel('密钥', { exact: true }).fill('TEST-unused')
  await model.fill('gemini-TEST.Preview')
  await save.click()
  await expect(dialog).toBeHidden()
  try {
    // A legacy account can retain its old config_model field.
    expect((await page.request.put(endpoint, { data: { config_model: 'TEST-reports' } })).ok()).toBe(true)
    await page.reload()
    await panel.locator('.model-account-row').filter({ hasText: account }).getByRole('button', { name: '编辑' }).click()
    await expect(model).toHaveValue('gemini-TEST.Preview')
    await model.fill('gemini-TEST.Preview-v2')
    await save.click()
    await expect(dialog).toBeHidden()
    const state = await (await page.request.get('/api/model-profiles')).json()
    expect(state.profiles).toContainEqual(expect.objectContaining({
      name: account, provider_id: 'gemini', api_protocol: 'gemini',
      grading_model: 'gemini-TEST.Preview-v2', ocr_model: 'gemini-TEST.Preview-v2', config_model: 'TEST-reports',
    }))
    const general = panel.getByRole('group', { name: '通用模型', exact: true })
    const author = panel.getByRole('group', { name: '命题模型', exact: true })
    await expect(general).toContainText('已分配')
    await expect(author).toContainText('未启用')
    await author.getByRole('button', { name: '分配给此账号' }).click()
    const assignedModel = author.locator('input[placeholder="选择或输入模型名"]')
    await assignedModel.fill('TEST-math-only')
    const saveRouting = panel.getByRole('button', { name: '保存修改' })
    await saveRouting.click()
    await expect(saveRouting).toBeDisabled()
    await expect(panel.locator('.model-task-actions')).toContainText('已保存')
    await page.reload()
    await expect(assignedModel).toHaveValue('TEST-math-only')
    await expect(author).toContainText('系统暂未开启真实命题')
    await page.screenshot({ path: test.info().outputPath('task-routing.png') })
    const current = await (await page.request.get('/api/model-profiles')).json()
    expect(current.task_bindings.general.model).toBe('gemini-TEST.Preview-v2')
    expect(current.task_bindings.question_generation.model).toBe('TEST-math-only')
    await author.getByRole('button', { name: '取消分配' }).click()
    await saveRouting.click()
    await expect(panel.locator('.model-task-actions')).toContainText('已保存')
    await page.reload()
    await expect(author).toContainText('未启用')
    await expect(general).toContainText('已分配')
  } finally {
    await page.request.delete(endpoint)
  }
})
