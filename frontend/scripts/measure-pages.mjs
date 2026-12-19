import { chromium, expect } from '@playwright/test'
import { writeFile } from 'node:fs/promises'
import { setTimeout as delay } from 'node:timers/promises'

const [origin, sessionId, output, width, height, deviceScaleFactor, revisits, volumeId, mode, actionNames] = process.argv.slice(2)
const realExam = mode === 'real'
const actions = new Set(JSON.parse(actionNames || '[]'))
const quietMs = 300
const timeoutMs = 20_000
const heapIntervalMs = 50
const rubricPoint = '.rubric-unit-card button[aria-controls="rubric-detail"]'
const pages = {
  workbench: {
    path: '/workbench',
    ready: ['.workbench-current .workbench-exam-name', '.workbench-exams-table tbody tr'],
  },
  results: {
    path: '/results',
    ready: ['[data-testid="results-overview"] .overview__classes-card tbody tr', '.overview__questions button.overview__question'],
    loading: '.overview__questions .overview__skeleton-text',
  },
  config: {
    path: '/sessions',
    ready: [rubricPoint],
  },
  grading: {
    path: `/sessions/${sessionId}/grading-run`,
    ready: ['[data-review-status]'],
  },
}

function requestPath(pathname) {
  return pathname.split('/').map(segment => {
    if (!segment) return ''
    if (/^\d+$/.test(segment)) return '{id}'
    return /^[a-z][a-z-]*$/.test(segment) ? segment : '{value}'
  }).join('/')
}

function trackRequests(page) {
  let operation
  page.on('request', request => {
    const url = new URL(request.url())
    if (!operation || url.origin !== origin || !url.pathname.startsWith('/api/')) return
    operation.lastActivity = performance.now()
    operation.pending += 1
    operation.rows.set(request, {
      path: requestPath(url.pathname),
      method: request.method(),
      start: operation.lastActivity,
      status: null,
    })
  })
  page.on('response', response => {
    const row = operation?.rows.get(response.request())
    if (!row) return
    row.status = response.status()
    const headers = response.headers()
    row.requestId = headers['x-request-id']
    const read = /(?:^|,\s*)exam-read;dur=(\d+(?:\.\d+)?)/.exec(headers['server-timing'] ?? '')
    if (read) row.examReadMs = Number(read[1])
    // Task events keep delivering changes after the page is ready.
    if (response.request().resourceType() === 'eventsource') end(response.request(), false)
  })
  function end(request, failed) {
    const row = operation?.rows.get(request)
    if (!row || row.failed !== undefined) return
    operation.pending -= 1
    operation.lastActivity = performance.now()
    const timing = request.timing()
    const browserDuration = request.resourceType() === 'eventsource' ? timing.responseStart : timing.responseEnd
    row.ms = Math.round(browserDuration >= 0 ? browserDuration : operation.lastActivity - row.start)
    row.failed = failed
  }
  page.on('requestfinished', request => end(request, false))
  page.on('requestfailed', request => end(request, true))
  page.on('pageerror', () => {
    if (operation) operation.pageErrors += 1
  })
  return {
    begin() {
      operation = { rows: new Map(), pending: 0, pageErrors: 0, lastActivity: performance.now() }
      return operation
    },
    finish() { operation = undefined },
  }
}

async function heapSample(cdp) {
  const { metrics } = await cdp.send('Performance.getMetrics')
  const used = metrics.find(item => item.name === 'JSHeapUsedSize')
  if (!used) throw new Error('Chromium did not return JavaScript heap usage')
  return used.value / (1024 * 1024)
}

async function run() {
  const launch = performance.now()
  const browser = await chromium.launch(realExam
    ? { headless: true, proxy: { server: origin, bypass: `<-loopback>,${new URL(origin).host}` } }
    : { headless: true, args: ['--no-proxy-server'] })
  try {
    const launchMs = Math.round(performance.now() - launch)
    const context = await browser.newContext({
      viewport: { width: Number(width), height: Number(height) },
      deviceScaleFactor: Number(deviceScaleFactor),
    })
    await context.addInitScript(({ expectedOrigin, id, volume }) => {
      // Same selection key used by stores/session.ts and the browser acceptance suite.
      if (location.origin !== expectedOrigin) return
      localStorage.setItem('ai-grading:selected-session:v1', id)
      if (volume) localStorage.setItem('ai-grading:curriculum-scope:v1', volume)
      // Element Timing is recorded after the browser presents the text. Do not
      // collect the exam name or infer visibility from a loading indicator.
      if (location.pathname === '/workbench' && PerformanceObserver.supportedEntryTypes.includes('element')) {
        const paints = window.workbenchPaints = {}
        const observer = new PerformanceObserver(list => {
          for (const item of list.getEntries()) {
            if (item.renderTime && /^workbench-(first-)?(exam|recent)$/.test(item.identifier)) {
              paints[item.identifier] ??= item.renderTime
            }
          }
          if (paints['workbench-exam'] && paints['workbench-recent']) observer.disconnect()
        })
        observer.observe({ type: 'element', buffered: true })
      }
    }, { expectedOrigin: origin, id: sessionId, volume: volumeId })
    const page = await context.newPage()
    page.setDefaultTimeout(timeoutMs)
    const requests = trackRequests(page)
    const cdp = await context.newCDPSession(page)
    await cdp.send('Performance.enable')
    const rows = []

    async function measure(name, phase, navigate, record = true, target = pages[name]) {
      const startHeap = record ? await heapSample(cdp) : null
      let peakHeap = startHeap
      let heapInFlight
      let heapError
      const timer = record ? setInterval(() => {
        if (heapInFlight) return
        heapInFlight = heapSample(cdp).then(value => {
          peakHeap = Math.max(peakHeap, value)
        }).catch(error => { heapError = error }).finally(() => { heapInFlight = undefined })
      }, heapIntervalMs) : null
      const operation = requests.begin()
      const start = performance.now()
      try {
        await navigate()
        await page.waitForURL(url => url.pathname === target.path)
        for (const selector of target.ready) await page.locator(selector).first().waitFor({ state: 'visible' })
        if (target.loading) await page.locator(target.loading).first().waitFor({ state: 'hidden' })
        if (target.whenReady) await target.whenReady()
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
        const ready = performance.now()
        let settled
        while (true) {
          settled = Math.max(ready, operation.lastActivity)
          if (!operation.pending && performance.now() - settled >= quietMs) break
          if (performance.now() - start >= timeoutMs) throw new Error('API requests did not settle')
          await delay(25)
        }
        const failed = [...operation.rows.values()].find(row => row.status >= 500
          || (realExam && [403, 405].includes(row.status)))
        if (failed) throw new Error(`HTTP ${failed.status} ${failed.path}`)
        if (operation.pageErrors) throw new Error('Page script error during measurement')
        if (!record) return
        const end = performance.now()
        requests.finish()
        clearInterval(timer)
        await heapInFlight
        if (heapError) throw heapError
        const endHeap = await heapSample(cdp)
        const api = await Promise.all([...operation.rows].map(async ([request, row]) => {
          const bytes = row.failed || request.resourceType() === 'eventsource' ? null : (await request.sizes()).responseBodySize
          return {
            path: row.path,
            method: row.method,
            status: row.status,
            ms: row.ms,
            failed: row.failed,
            requestId: row.requestId,
            ...(row.examReadMs === undefined ? {} : { exam_read_ms: row.examReadMs }),
            bytes,
          }
        }))
        let screen
        if (name === 'workbench' && (phase === 'first' || phase === 'refresh')) {
          const presented = await page.evaluate(() => {
            // Both pieces of text must have been presented by the same view.
            function pair(prefix) {
              const exam = window.workbenchPaints?.[prefix + 'exam']
              const recent = window.workbenchPaints?.[prefix + 'recent']
              return exam && recent ? Math.round(Math.max(exam, recent)) : null
            }
            const first = pair('workbench-first-')
            const app = pair('workbench-')
            return { visible_ms: first && app ? Math.min(first, app) : first ?? app, app_visible_ms: app }
          })
          screen = {
            ...presented,
            ...(phase === 'first' ? { browser_launch_ms: launchMs, before_navigation_ms: Math.round(start - launch) } : {}),
          }
        }
        rows.push({
          page: name,
          phase,
          ...screen,
          start_epoch_ms: performance.timeOrigin + start,
          end_epoch_ms: performance.timeOrigin + end,
          ready_ms: Math.round(ready - start),
          settled_ms: Math.round(settled - start),
          browser_js_heap_mib: { start: startHeap, peak: Math.max(peakHeap, endHeap), end: endHeap },
          api,
        })
      } catch (error) {
        // The first line identifies the failed scene without logging a response or DOM.
        throw new Error(`${name}/${phase}: ${error.name}: ${String(error.message).split('\n')[0]}`)
      } finally {
        clearInterval(timer)
        await heapInFlight
        requests.finish()
      }
    }

    const open = name => () => page.locator(`a[href="${pages[name].path}"]`).first().click()
    const reload = () => page.reload({ waitUntil: 'commit' })
    await measure('workbench', 'first', () => page.goto(origin + pages.workbench.path, { waitUntil: 'commit' }))
    await measure('grading', 'first', open('grading'))
    for (let visit = 0; visit < Number(revisits); visit += 1) {
      if (visit) await measure('grading', 'return', open('grading'), false)
      await measure('workbench', 'return', open('workbench'))
    }
    await measure('workbench', 'refresh', reload)
    for (const name of ['results', 'config']) {
      await measure(name, 'first', open(name))
      for (let visit = 0; visit < Number(revisits); visit += 1) {
        await measure('workbench', 'return', open('workbench'), false)
        await measure(name, 'return', open(name))
      }
      await measure(name, 'refresh', reload)
      if (name === 'results') await measure('workbench', 'return', open('workbench'), false)
    }

    await measureButtons(page, measure, open)
    await writeFile(output, JSON.stringify({ chromium: browser.version(), rows }), 'utf8')
  } finally {
    await browser.close()
  }
}

async function measureButtons(page, measure, open) {
  if (actions.size === 0) return
  const button = name => () => page.getByRole('button', { name, exact: true }).click()
  const visit = pageName => measure(pageName, 'return', open(pageName), false)

  if (actions.has('workbench-results')) {
    await visit('workbench')
    const viewScores = page.locator('.workbench-exams-table tbody tr.is-current')
      .getByRole('button', { name: '看成绩', exact: true })
    await measure('workbench', 'workbench-results', () => viewScores.click(), true, pages.results)
  }
  const diagnosis = actions.has('results-diagnosis')
  const steps = actions.has('results-steps')
  const details = actions.has('results-details')
  const report = actions.has('results-report')
  if (diagnosis || steps || details || report) {
    if (new URL(page.url()).pathname !== pages.results.path) await visit('results')
    if (diagnosis || steps) {
      await measure('results', 'results-diagnosis', button('试题诊断'), diagnosis, {
        path: '/results',
        ready: ['.class-analysis__detail-header'],
        loading: '.class-analysis__detail .review-answer-panel__skeleton',
      })
    }
    if (steps) {
      await measure('results', 'results-steps', () => page.getByTestId('sort-step').click(), true, {
        path: '/results',
        ready: ['[aria-label="关键步骤"][role="listbox"] [role="option"]'],
      })
    }
    if (details) {
      await measure('results', 'results-details', button('成绩明细'), true, {
        path: '/results',
        ready: ['.results-matrix tbody .results-matrix__identity'],
      })
    }
    if (report) {
      await measure('results', 'results-report', () => page.getByTestId('report-pipeline-open').click(), true, {
        path: '/results',
        ready: ['[data-testid="pipeline-breakdown"]'],
        loading: '[data-testid="pipeline-revalidating"]',
      })
      await page.getByTestId('report-pipeline-dialog').getByRole('button', { name: '取消', exact: true }).click()
    }
  }
  const jump = actions.has('config-jump')
  const expand = actions.has('config-expand')
  if (jump || expand) {
    if (new URL(page.url()).pathname !== pages.config.path) await visit('config')
    const parts = page.locator('.rubric-part')
    await parts.first().evaluate(part => part.scrollIntoView({ behavior: 'instant', block: 'start' }))
    // Scroll the outline separately. Locator.click can also scroll the workspace
    // while trying to expose an item at the clipped edge of the sticky outline.
    const target = await page.locator('.rubric-ledger__outline').evaluate(outline => {
      outline.scrollTop = outline.scrollHeight
      const buttons = outline.querySelectorAll('button')
      for (let index = buttons.length - 1; index >= 0; index -= 1) {
        const button = buttons[index]
        const { left, width, top, height } = button.getBoundingClientRect()
        const x = left + width / 2
        const y = top + height / 2
        if (button.contains(document.elementFromPoint(x, y))) return { index, x, y }
      }
      throw new Error('No outline button is clickable in the desktop viewport')
    })
    const part = parts.nth(target.index)
    const outlineButton = page.locator('.rubric-ledger__outline button').nth(target.index)
    await measure('config', 'config-jump', () => page.mouse.click(target.x, target.y), jump, {
      path: '/sessions',
      ready: [],
      whenReady: async () => {
        await expect(outlineButton).toHaveClass(/\bis-active\b/, { timeout: timeoutMs })
        await expect(part.locator('.rubric-part__heading'))
          .toBeInViewport({ ratio: 0.8, timeout: timeoutMs })
      },
    })
    if (expand) {
      const point = part.locator(rubricPoint).first()
      await measure('config', 'config-expand', () => point.click(), true, {
        path: '/sessions',
        ready: ['#rubric-detail .rubric-detail__goal'],
        whenReady: () => expect(point).toHaveAttribute('aria-expanded', 'true', { timeout: timeoutMs }),
      })
    }
  }
  if (actions.has('grading-question')) {
    await visit('grading')
    await measure('grading', 'grading-question', () => page.locator('button[data-question-tile]').first().click(), true, {
      path: '/grading',
      ready: ['[data-testid="review-answer-sheet"]'],
      whenReady: () => page.waitForFunction(() => {
        const sheet = document.querySelector('[data-testid="review-answer-sheet"]')
        const frame = sheet?.querySelector('.review-answer-sheet__image-frame')
        if (frame?.querySelector('[role="status"]')) throw new Error('The first answer image failed to load')
        const img = frame?.querySelector('[data-testid="answer-crop-0"]')
        return (img?.complete && img.naturalWidth > 0) || Boolean(frame?.querySelector('p.review-answer-sheet__image-error'))
      }),
    })
  }
}

run().catch(error => {
  console.error(String(error.message).split('\n')[0])
  process.exitCode = 1
})
