<script lang="ts">
interface KatexApi {
  renderToString(tex: string, options?: { throwOnError?: boolean; displayMode?: boolean }): string
}
let katexLoading: Promise<KatexApi | null> | undefined
const formulaCache = new Map<string, string>()
function loadKatex(): Promise<KatexApi | null> {
  katexLoading ??= import('katex').then(module => module.default as KatexApi).catch(() => null)
  return katexLoading
}
</script>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import 'katex/dist/katex.min.css'
import { restoreTableMarkup } from '../../lib/question-preview-markup'

const props = withDefaults(defineProps<{
  html?: string
  text?: string
  inline?: boolean
  wrap?: boolean
  imageAlt?: string
  typesetText?: boolean
  calculationFallback?: boolean
}>(), {
  imageAlt: '题目图片',
  html: '',
  text: '',
  inline: false,
  wrap: false,
  typesetText: false,
  calculationFallback: false,
})

const emit = defineEmits<{
  (event: 'open-image', url: string): void
}>()

const host = ref<HTMLElement | null>(null)
const renderedHtml = computed(() => {
  const container = document.createElement('div')
  if (props.html) container.innerHTML = props.html
  else if (props.typesetText) appendTextWithMathScripts(container, props.text)
  else container.textContent = props.text
  if (!props.html && !props.inline && /<table>/i.test(props.text)) {
    container.innerHTML = restoreTableMarkup(container.innerHTML)
  }
  restoreTextBreaks(container)
  if (props.inline) {
    const parts = [...container.querySelectorAll('.calculation-part')]
    if (parts.length > 1) {
      for (const part of parts.slice(1)) part.remove()
      parts[0]?.append(' …')
    }
    container.querySelectorAll('img').forEach(node => node.remove())
    container.querySelectorAll('table').forEach(node => node.replaceWith(node.textContent ?? ''))
    container.querySelectorAll('p,div,br').forEach(node => node.replaceWith(...node.childNodes, ' '))
  } else if (props.calculationFallback) {
    layoutTextCalculations(container)
  }
  return container.innerHTML
})

// Older previews and plain-text answers may still contain literal paragraph
// markers. Change text nodes only, never interpret a saved string as HTML.
function restoreTextBreaks(container: HTMLElement): void {
  const content = container.textContent
  if (!/<(?:\/(?:p|div)|br\s*\/?)>/i.test(content)) return
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT)
  for (let current = walker.nextNode(); current; current = walker.nextNode()) {
    const node = current as Text
    if (!node.data.includes('<') || node.parentElement?.closest('.qm')) continue
    const formulas = [...delimitedFormulas(node.data)]
    node.data = node.data.replace(/(?:<\/?(?:p|div)>|<br\s*\/?>)+/gi, (tags, index, text) => {
      if (formulas.some(({ start, end }) => index >= start && index < end)) return tags
      if (!index && !node.previousSibling) return ''
      if (index + tags.length === text.length && !node.nextSibling) return ''
      return '\n'
    })
  }
}

function appendTextWithMathScripts(container: HTMLElement, text: string): void {
  let offset = 0
  // Saved Word text can carry paired superscript and subscript markers.
  // Build only those two elements and keep their contents as text.
  for (const match of text.matchAll(/<(sup|sub)>([^<>\r\n]+)<\/\1>/gi)) {
    const script = document.createElement(match[1]?.toLowerCase() === 'sup' ? 'sup' : 'sub')
    script.textContent = match[2] ?? ''
    container.append(text.slice(offset, match.index), script)
    offset = match.index + match[0].length
  }
  container.append(text.slice(offset))
}

async function hydrateFormulas(): Promise<void> {
  const root = host.value
  if (!root) return
  markDelimitedFormulas(root)
  if (props.typesetText || props.text || root.querySelector('.calculation-parts')) {
    markLinearFormulas(root)
  }
  const targets = root.querySelectorAll<HTMLElement>('.qm[data-latex]:not(.qm--done)')
  if (!targets.length) return
  const katex = await loadKatex()
  if (!katex) return
  for (const target of targets) {
    const latex = target.dataset.latex ?? ''
    try {
      const displayMode = !props.inline && target.classList.contains('qm--display')
      const key = `${displayMode}:${latex}`
      let html = formulaCache.get(key)
      if (html === undefined) {
        html = katex.renderToString(mathWithPrimes(latex), { throwOnError: true, displayMode })
        if (formulaCache.size >= 256) formulaCache.delete(formulaCache.keys().next().value!)
        formulaCache.set(key, html)
      }
      target.innerHTML = html
      target.classList.add('qm--done')
    } catch {
      // Keep the linear fallback text the backend placed inside the span.
      target.classList.add('qm--done')
    }
  }
}

// Some saved drafts expose only a plain stem. Rich previews already carry the
// server's layout, so this branch reads only labels separated in the plain text.
function layoutTextCalculations(container: HTMLElement): void {
  const source = container.innerHTML
  if (container.querySelector('table, img') || /&lt;(?:table|img)\b|\[\[IMAGE:/i.test(source)) return
  const styled = source.replace(/<(u|sup|sub)>[\s\S]*?<\/\1>/g,
    match => '\uFFFC'.repeat(match.length))
  const maskedParts: string[] = []
  let offset = 0
  for (const { start, end } of delimitedFormulas(styled)) {
    maskedParts.push(styled.slice(offset, start), '\uFFFC'.repeat(end - start))
    offset = end
  }
  const masked = maskedParts.join('') + styled.slice(offset)
  const circled = '①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳'
  const labels = [...masked.matchAll(/[（(][ \u3000]*([0-9０-９]{1,2})[ \u3000]*[）)]|([①-⑳])/g)]
  const first = labels[0]
  if (!first) return
  const heading = masked.slice(0, first.index).trim()
    .replace(/^(?:第\s*)?\d{1,3}\s*(?:[.．、](?!\d)|题)\s*/, '')
    .replace(/[（(]\s*(?:本小题|本题|满分|每题)?\s*\d+(?:\.\d+)?\s*分\s*[）)]/, '').trim()
  const instruction = /^(?:请\s*)?(?:分别\s*)?(?:直接\s*)?(?:计算|化简(?:并求值)?|先化简[，,]\s*再求值|求值|因式分解|分解因式|解(?:下列)?(?:方程|不等式)(?:组)?)(?:\s*(?:下列|以下|下面)?\s*各?\s*(?:题|式|方程|不等式)(?:组)?)?\s*[：:。]?/
  if (heading && heading.replace(instruction, '').trim()) return
  const parts = labels.filter((label, index) => index === 0
    || /(?:[；;。]\s*|\s{2,}|[\n\r\t\u3000])$/.test(masked.slice(0, label.index)))
  if (parts.length < 2) return
  const html: string[] = []
  for (const [index, label] of parts.entries()) {
    const number = label[1] ? Number(label[1].normalize('NFKC')) : circled.indexOf(label[2]!) + 1
    const start = label.index + label[0].length
    const end = parts[index + 1]?.index ?? source.length
    const visible = masked.slice(start, end).trim().replace(instruction, '')
    if (number !== index + 1 || /[\u3400-\u9fff]/.test(visible) || !/[0-9０-９+−×÷=√^\uFFFC]/.test(visible)) return
    const body = source.slice(start, end).trim()
    html.push(`<div class="calculation-part"><span class="calculation-label">${label[0].replace(/\s+/g, '')}</span><div class="calculation-body">${body}</div></div>`)
  }
  const prompt = source.slice(0, first.index).trim().replace(/^(?:第\s*)?\d{1,3}\s*(?:[.．、](?!\d)|题)\s*/, '')
  container.innerHTML = (prompt ? `<div class="calculation-heading">${prompt}</div>` : '')
    + `<div class="calculation-parts">${html.join('')}</div>`
}

const closingDelimiters = {
  '$$': /^((?:\\[\s\S]|[^\\$])+)\$\$/,
  '$': /^((?:\\[^\r\n]|[^\\$\r\n])+)\$/,
  '\\(': /^((?:\\[^()]|[^\\])+)\\\)/,
  '\\[': /^((?:\\[^\[\]]|[^\\])+)\\\]/,
} as const

function* delimitedFormulas(text: string) {
  const openings = /\\\\|\\\$|\$\$?|\\[([]|\\begin\{(cases|aligned|array)\}[\s\S]*?\\end\{\1\}/g
  for (let opening = openings.exec(text); opening; opening = openings.exec(text)) {
    const start = opening.index
    const marker = opening[0]
    if (marker === '\\\\' || marker === '\\$') continue
    const body = openings.lastIndex
    // Standalone systems can arrive without dollar signs. Keep their alignment
    // markers and row separators together before scanning ordinary expressions.
    if (opening[1]) {
      yield { start, end: body, latex: marker, display: false }
      continue
    }
    const match = closingDelimiters[marker as keyof typeof closingDelimiters].exec(text.slice(body))
    const latex = match?.[1]
    if (!match || !latex?.trim()) continue
    const end = body + match[0].length
    if (marker === '$') {
      const next = text[end] ?? ''
      const amountWithProse = /^\s*\d+(?:[.,]\d+)?(?:[ \t]+[A-Za-z]{2,}\b|[ \t]*[\p{Script=Han}，。；、])/u
      // 遇到下一个金额或算式的起始符号时，让它在下一轮配对。
      if (/\d/.test(next) || (/[\p{Letter}\\]/u.test(next) && amountWithProse.test(latex))) continue
    }
    yield { start, end, latex, display: marker === '$$' || marker === '\\[' }
    openings.lastIndex = end
  }
}

function markDelimitedFormulas(root: HTMLElement): void {
  let run: Text[] = []
  function flush() {
    if (!run.length) return
    const text = run.map(node => node.data).join('')
    let index = 0
    let offset = 0
    const ranges = []
    for (const { start, end, latex, display } of delimitedFormulas(text)) {
      while (start >= offset + run[index]!.length) offset += run[index++]!.length
      const range = document.createRange()
      range.setStart(run[index]!, start - offset)
      while (end > offset + run[index]!.length) offset += run[index++]!.length
      range.setEnd(run[index]!, end - offset)
      ranges.push({ range, latex, display })
    }
    // Work backwards so replacing one formula keeps earlier text offsets valid.
    for (const { range, latex, display } of ranges.reverse()) {
      const span = document.createElement('span')
      span.className = display ? 'qm qm--display' : 'qm'
      span.dataset.latex = latex
      span.append(range.extractContents())
      range.insertNode(span)
    }
    run = []
  }
  function visit(parent: HTMLElement) {
    for (const node of [...parent.childNodes]) {
      if (node instanceof Text && node.length) {
        run.push(node)
      } else if (node instanceof Element && !(node instanceof HTMLElement)) {
        flush()
      } else if (node instanceof HTMLElement) {
        if (/^(SPAN|B|STRONG|I|EM|U)$/.test(node.tagName) && !node.classList.contains('qm')) {
          visit(node)
        } else {
          flush()
          if (!node.classList.contains('qm')) visit(node)
          flush()
        }
      }
    }
  }
  visit(root)
  flush()
}

function closingBracket(text: string, open: number, close: string): number {
  let depth = 1
  for (let i = open + 1; i < text.length; i += 1) {
    if (text[i] === '\\') i += 1
    else if (text[i] === text[open]) depth += 1
    else if (text[i] === close && --depth === 0) return i
  }
  return -1
}

// 数学撇号在 KaTeX 中须附着于前一个符号。在文字命令的参数里保留原字形。
function mathWithPrimes(latex: string): string {
  if (!/[′″‴’]/.test(latex)) return latex
  let textEnd = 0
  return latex.replace(/\\(?:[A-Za-z]+\*?|[\s\S])|[′″‴]+|’/g, (token: string, index: number) => {
    if (index < textEnd) return token
    if (/^\\(?:text[a-z]*|mbox|operatorname\*?)$/.test(token)) {
      const open = index + token.length + (latex.slice(index + token.length).match(/^\s*/)?.[0].length ?? 0)
      if (latex[open] === '{') textEnd = closingBracket(latex, open, '}')
    }
    if (token.startsWith('\\')) return token
    const before = latex[index - 1] ?? ''
    const after = latex[index + token.length] ?? ''
    if (token === '’') {
      return /[A-Z]/.test(before) && !/[a-z]/.test(after) && !/[a-z]/.test(latex[index - 2] ?? '') ? "'" : token
    }
    const count = [...token].reduce((sum, char) => sum + '′″‴'.indexOf(char) + 1, 0)
    if (/[\p{Letter}0-9)\]}]/u.test(before)) return "'".repeat(count)
    if (before === '{' && after === '}') return '\\prime '.repeat(count)
    return token
  })
}

function convertRadicals(value: string): string {
  let result = ''
  for (let i = 0; i < value.length; i += 1) {
    if (value[i] !== '√') { result += value[i]; continue }
    const bracket = value[i + 1]
    if (bracket === '(' || bracket === '（') {
      const end = closingBracket(value, i + 1, bracket === '(' ? ')' : '）')
      if (end < 0) { result += value.slice(i); break }
      result += `\\sqrt{${convertRadicals(value.slice(i + 2, end))}}`
      i = end
    } else {
      const term = value.slice(i + 1).match(/^(?:\d+(?:\.\d+)?|[A-Za-z])/)
      if (term) { result += `\\sqrt{${term[0]}}`; i += term[0].length }
      else result += '√'
    }
  }
  return result
}

function mapLinearExpressions(fragment: string, render: (formula: string) => string): string {
  const tokens = /<su[pb]>[^<]+<\/su[pb]>|&(?:lt|gt);|\\(?:[A-Za-z]+|[\s\S])|[A-Za-z]+(?:['’][A-Za-z]+)*(?:[0-9]|[-_][A-Za-z0-9]+)*|[{}()[\]（）,]/g
  let offset = 0
  let braces = 0
  let parens = 0
  let radicandEnd = -1
  let result = ''
  for (const { 0: token, index } of fragment.matchAll(tokens)) {
    if (token === '{') braces += 1
    if (token === '}') braces = Math.max(braces - 1, 0)
    if (/^[(\[（]$/.test(token)) parens += 1
    if (/^[)\]）]$/.test(token)) parens = Math.max(parens - 1, 0)
    // 括号明确了根号的范围，括号内的连写变量应留在同一个算式里。
    if (index > radicandEnd && fragment[index - 1] === '√' && (token === '(' || token === '（')) {
      radicandEnd = closingBracket(fragment, index, token === '(' ? ')' : '）')
    }
    const word = token.match(/^[A-Za-z]+(?:['’][A-Za-z]+)*/)?.[0] ?? ''
    // 单个变量与大写几何点名可以连写。普通单词和编号留在算式外。
    const next = fragment[index + token.length] ?? ''
    const prose = /^[A-Za-z]-[A-Za-z]{2}/.test(token)
      || (word.length > 1 && /[a-z]/.test(word) && !(/^[a-z]{2}$/.test(word) && /[=+^_]/.test(next)))
    if (!braces && index > radicandEnd && (prose || (token === ',' && !parens))) {
      if (prose && /[=+×÷≤≥≠<>]/.test(next)) return fragment
      result += render(fragment.slice(offset, index)) + token
      offset = index + token.length
    }
  }
  return result + render(fragment.slice(offset))
}

// Some Word sources use ordinary runs + superscripts rather than OMML.
// Only the assistant opts into typesetting those explicit arithmetic runs.
// Chinese prose, option labels, dates and the original fallback stay intact.
function markLinearFormulas(root: HTMLElement): void {
  let run: Node[] = []
  const flush = () => {
    if (!run.length) return
    const original = run.map(node => {
      if (node instanceof HTMLElement) return node.outerHTML
      const span = document.createElement('span')
      span.textContent = node.textContent
      return span.innerHTML
    }).join('')
    const pattern = /(?:<sup>[+\-−A-Za-z0-9]+<\/sup>|<sub>[A-Za-z0-9]+<\/sub>|\\(?:[A-Za-z]+|[\\,;:!{}%#$_& ])|&(?:lt|gt);|(?!(?:[A-D][.．、]))[A-Za-z0-9πθ√±∠△°+\-−×÷=<>≤≥≠⁰¹²³⁴-⁹₀-₉′″‴'’^_{}()[\]（）.,/|]|[ \t])+/g
    const updated = original.replace(pattern, run => mapLinearExpressions(run, fragment => {
      const prefix = fragment.match(/^[ .\t]*/)?.[0] ?? ''
      const suffix = fragment.match(/(?<!\\)[ \t]*$/)?.[0] ?? ''
      const formula = fragment.slice(prefix.length, fragment.length - suffix.length)
      if (/&lt;\/?[A-Za-z]+\s+[A-Za-z]+=/.test(formula)) return fragment
      const hasScripts = /<su[pb]>/.test(formula)
      if (!hasScripts
        && !/[=+×÷≤≥≠⁰¹²³⁴-⁹₀-₉√±∠△′″‴^_]|\\[A-Za-z]+|&(?:lt|gt);|(?<![A-Za-z0-9])[a-z]\s*[-−]|[-−]\s*[a-z](?![A-Za-z0-9])/.test(formula)) return fragment
      if (!/[A-Za-z0-9πθ]/.test(formula)) return fragment
      const text = document.createElement('span')
      text.innerHTML = formula.replace(/<sup>([^<]+)<\/sup>/g, '^{$1}').replace(/<sub>([^<]+)<\/sub>/g, '_{$1}')
      const expression = text.textContent ?? ''
      if (/[=+×÷≤≥≠<>]$/.test(expression)) return fragment
      const latex = convertRadicals(hasScripts ? expression.replace(/（/g, '(').replace(/）/g, ')') : expression)
        // 连续下划线是填空占位符；原样进 KaTeX 会因裸 _ 解析失败而退化成纯文本。
        .replace(/_{2,}/g, (run) => `\\underline{\\hspace{${(run.length * 0.45).toFixed(2)}em}}`)
        .replace(/−/g, '-')
        .replace(/×/g, '\\times ').replace(/÷/g, '\\div ').replace(/≤/g, '\\leq ').replace(/≥/g, '\\geq ')
        .replace(/≠/g, '\\ne ').replace(/π/g, '\\pi ').replace(/θ/g, '\\theta ')
        .replace(/±/g, '\\pm ').replace(/∠/g, '\\angle ').replace(/△/g, '\\triangle ')
      if (/[√（）]/.test(latex)) return fragment
      const span = document.createElement('span')
      span.className = 'qm'
      span.dataset.latex = latex
      span.innerHTML = formula
      return prefix + span.outerHTML + suffix
    }))
    if (updated !== original) {
      const template = document.createElement('template')
      template.innerHTML = updated
      run[0]!.parentNode!.insertBefore(template.content, run[0]!)
      run.forEach(node => node.parentNode?.removeChild(node))
    }
    run = []
  }
  for (const node of [...root.childNodes]) {
    if (node.nodeType === Node.TEXT_NODE || (node instanceof HTMLElement && /^(SUP|SUB)$/.test(node.tagName))) run.push(node)
    else {
      flush()
      if (node instanceof HTMLElement && !node.classList.contains('qm') && !/^(IMG|BR)$/.test(node.tagName)) markLinearFormulas(node)
    }
  }
  flush()
}

function handleClick(event: MouseEvent): void {
  const image = (event.target as HTMLElement).closest('img')
  if (image instanceof HTMLImageElement && image.src) {
    emit('open-image', image.src)
  }
}

function handleImageError(event: Event): void {
  const image = event.target
  if (!(image instanceof HTMLImageElement)) return
  const placeholder = document.createElement('span')
  placeholder.className = 'question-html__image-fallback'
  placeholder.textContent = '图片暂时无法读取。'
  image.replaceWith(placeholder)
}

onMounted(hydrateFormulas)
watch([renderedHtml, () => props.typesetText, () => props.inline], hydrateFormulas, { flush: 'post' })
</script>

<template>
  <!-- Controlled HTML or escaped plain text; dynamic tag is always native span/div. -->
  <!-- eslint-disable vue/no-v-html, vue/no-v-text-v-html-on-component -->
  <component
    :is="inline ? 'span' : 'div'"
    ref="host"
    class="question-html"
    :class="{ 'question-html--inline': inline, 'question-html--wrap': inline && wrap }"
    v-html="renderedHtml"
    @click="handleClick"
    @error.capture="handleImageError"
  />
  <!-- eslint-enable vue/no-v-html, vue/no-v-text-v-html-on-component -->
</template>

<style scoped>
.question-html {
  min-width: 0;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

.question-html :deep(.qm) {
  white-space: nowrap;
}

.question-html :deep(.qm--display) {
  display: block;
  margin: 6px 0;
  text-align: center;
}
.question-html--inline {
  white-space: nowrap;
}
.question-html--inline.question-html--wrap {
  white-space: normal;
}
.question-html--inline :deep(.qm--display) {
  display: inline;
  margin: 0;
}

.question-html :deep(.calculation-parts) {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: .4em 1.25em;
  margin-block: .35em;
}

@media screen {
  .question-html :deep(.calculation-parts) { overflow-x: auto; }
}

.question-html :deep(.calculation-part) {
  display: grid;
  grid-template-columns: 3.2em minmax(0, 1fr);
  align-items: baseline;
  flex: 1 0 max-content;
  min-inline-size: calc(50% - .625em);
  max-inline-size: 100%;
}

.question-html :deep(.calculation-label) { white-space: nowrap; font-variant-numeric: tabular-nums; }
.question-html :deep(.calculation-body) { min-width: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.question-html :deep(.calculation-body .qm) { white-space: normal; }
.question-html :deep(.calculation-body .qm--display),
.question-html :deep(.calculation-body .katex-display),
.question-html :deep(.calculation-body .katex-display > .katex),
.question-html :deep(.calculation-body .katex-display > .katex > .katex-html) {
  display: inline;
  margin: 0;
  text-align: start;
  white-space: normal;
}

.question-html :deep(.katex) {
  font-size: 1.04em;
}

.question-html :deep(img) {
  background: none;
  border: 0;
  border-radius: 0;
  cursor: zoom-in;
  display: inline-block;
  height: auto;
  margin: 4px 6px 4px 0;
  max-width: 100%;
  object-fit: contain;
  padding: 0;
  vertical-align: middle;
}

.question-html :deep(img:not([width])) {
  max-height: min(220px, 34vh);
}

.question-html :deep(img.qimg--float-right) {
  clear: right;
  float: right;
  margin: 4px 0 8px 18px;
  max-height: 240px;
  max-width: min(45%, 300px);
}

.question-html :deep(img.qimg--float-left) {
  clear: left;
  float: left;
  margin: 4px 18px 8px 0;
  max-height: 240px;
  max-width: min(45%, 300px);
}

.question-html :deep(img.qimg--block) {
  display: block;
  margin: 8px auto;
  max-height: 260px;
}

.question-html :deep(table) {
  border-collapse: collapse;
  font-variant-numeric: lining-nums tabular-nums;
  margin: 8px 0;
  max-width: 100%;
  white-space: normal;
}

.question-html :deep(:is(td, th)) {
  border: 1px solid var(--color-preview-table-border);
  min-width: 0;
  overflow-wrap: anywhere;
  padding: var(--question-cell-padding, 7px 10px);
  text-align: left;
  vertical-align: top;
}

.question-html__image-fallback {
  color: var(--color-text-muted);
  display: inline-block;
  font-size: var(--font-size-dense);
  padding: 4px 6px;
}
</style>
