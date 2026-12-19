// Local, single-use math renderer. Only stdin carries figure data. No model code is evaluated.
import { readFileSync } from 'node:fs'
import { createCanvas } from '@napi-rs/canvas'
import { analyzeFigure } from './index.ts'
import { figureSize, drawFigure } from './render.ts'

const mathItems = new Set(['polygon', 'segment', 'line', 'ray', 'circle', 'arc', 'angle', 'function',
  'area', 'polyline', 'text', 'rect'])

function render({ spec, target, givenText }) {
  const parsed = analyzeFigure(spec, { target, givenText })
  if (parsed.errors.length || !parsed.spec) return { errors: parsed.errors }
  const { spec: normalized, issues } = parsed
  if (normalized.kind === 'diagram' || normalized.items.some(item => !mathItems.has(item.type)))
    return { errors: ['仅支持数学图元'] }
  const errors = issues.filter(i => i.level === 'strict' ||
    (target === 'stem' && i.message.includes('没有出现在题干'))).map(i => i.message)
  if (errors.length) return { errors }
  const { width, height } = figureSize(normalized)
  if (!(height > 0 && height <= 2600)) return { errors: ['画面比例异常'] }
  const canvas = createCanvas(width, height)
  const ctx = canvas.getContext('2d')
  drawFigure(ctx, normalized)
  const pixels = ctx.getImageData(0, 0, width, height).data
  let ink = 0
  for (let i = 0; i < pixels.length; i += 4) if (pixels[i] < 210) ink++
  if (ink < 80 || ink > width * height * .9) return { errors: ['未画出可用图形'] }
  return { spec: normalized, issues: issues.map(i => i.message), png: canvas.toBuffer('image/png').toString('base64') }
}

try {
  process.stdout.write(JSON.stringify(render(JSON.parse(readFileSync(0, 'utf8')))))
} catch {
  process.stdout.write(JSON.stringify({ errors: ['请检查绘图描述、函数定义域和坐标刻度'] }))
}
