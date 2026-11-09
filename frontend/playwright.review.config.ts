import path from 'node:path'
import { defineConfig, devices } from '@playwright/test'

const artifacts = process.env.AI_GRADING_REVIEW_ARTIFACTS
const webPort = Number(process.env.AI_GRADING_REVIEW_WEB_PORT)
if (!artifacts || !webPort || !process.env.AI_GRADING_REVIEW_API_PORT) {
  throw new Error('Use npm run e2e or tools/run_test_suite.py browser')
}

export default defineConfig({
  testDir: './e2e',
  testMatch: ['session-config.spec.ts', 'review-scoring.spec.ts', 'question-bank-real-api.spec.ts'],
  timeout: 90_000,
  globalTimeout: 300_000,
  expect: { timeout: 15_000 },
  forbidOnly: Boolean(process.env.CI),
  workers: 1,
  retries: 0,
  reporter: 'line',
  outputDir: path.join(artifacts, 'browser'),
  use: {
    baseURL: `http://127.0.0.1:${webPort}`,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    acceptDownloads: true,
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
})
