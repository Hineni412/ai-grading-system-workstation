import { existsSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..')
const bundled = join(root, 'runtime/python/python.exe')
const python = process.env.AI_GRADING_REVIEW_PYTHON ?? (existsSync(bundled) ? bundled : 'python')
const files = process.argv.slice(2)
const result = spawnSync(python, [join(root, 'tools/run_test_suite.py'), 'browser',
  ...(files.length ? ['--browser-files', ...files] : []),
], { cwd: root, stdio: 'inherit', windowsHide: true })
if (result.error) throw result.error
process.exitCode = result.status ?? 1
