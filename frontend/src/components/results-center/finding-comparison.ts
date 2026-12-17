import type { Finding } from '../../api/overview-findings'

function mathText(text: string) {
  return text.replace(/\\(?:left(?![a-z])|right(?![a-z])|[()[\]])|[$\s]/g, '').replace(/[−－]/g, '-')
    .replace(/＋/g, '+').replace(/（/g, '(').replace(/）/g, ')').replace(/＝/g, '=').replace(/[。；]$/, '')
    .replace(/\\(?:Longrightarrow|Rightarrow|longrightarrow|rightarrow|implies|to)|⇒|=>/g, '→')
    .replace(/\\leq?|<=/g, '≤').replace(/\\geq?|>=/g, '≥')
}

type Step = { before?: string; after: string; rule?: string }
interface Difference extends Step {
  prefix: string; wrong: string; suffix: string; expected: string; excerpt: boolean
}
const relation = /[=<>≤≥]/
const term = /^[+-]?(?:(?:\d+(?:\.\d+)?)?[a-zA-Z]|\d+(?:\.\d+)?)$/
function terms(text: string) {
  const parts = text.match(/[+-]?[^+-]+/g)
  return parts?.every(t => term.test(t)) && parts.join('') === text ? parts : undefined
}
function tokens(text: string) {
  const sides = text.split(/([=<>≤≥])/)
  const left = terms(sides[0]!)
  if (sides.length === 1) return left
  const right = terms(sides[2]!)
  if (sides.length === 3 && left && right) return [...left, sides[1]!, ...right]
}
function flip(value: string) {
  return value.startsWith('-') ? '+' + value.slice(1) : '-' + value.replace(/^\+/, '')
}

// 只推导能逐项验证的等价变形。不展开嵌套、乘除或省略了运算符的式子。
function expand(before: string): Step | undefined {
  const group = /([+-])\(([^()]+)\)/.exec(before)
  if (!group) return
  const inside = terms(group[2]!)
  if (!inside || inside.length < 2) return
  const prefix = before.slice(0, group.index)
  const suffix = before.slice(group.index + group[0].length)
  if ((prefix && !/[a-zA-Z0-9=<>≤≥]$/.test(prefix)) || (suffix && !/^[=<>≤≥+-]/.test(suffix))) return
  const minus = group[1] === '-'
  const changed = inside.map(v => minus ? flip(v) : v).join('')
  const leading = !prefix || relation.test(prefix.slice(-1))
  const middle = leading ? changed.replace(/^\+/, '') : changed.replace(/^(?![+-])/, '+')
  const after = prefix + middle + suffix
  if (!tokens(after)) return
  return { before, after, rule: minus ? '括号前是减号，括号内每一项都要变号。' : '括号前是加号，各项符号不变。' }
}

function transpose(before: string): Step | undefined {
  const [left, right, extra] = before.split('=')
  if (!left || !right || extra !== undefined) return
  const parts = terms(left)
  if (!parts || parts.length < 2 || !terms(right)) return
  const last = parts.pop()!
  if (/[a-z]/i.test(last) || !/[a-z]/i.test(parts.join(''))) return
  return { before, after: parts.join('') + '=' + right + flip(last), rule: '移到等号另一边的项要变号。' }
}

function sameVariable(a: string, b: string) {
  if (!term.test(a) || !term.test(b)) return false
  const variable = (s: string) => s.match(/[a-z]$/i)?.[0] ?? ''
  const coefficient = (s: string) => {
    const value = s.replace(/[a-z]$/i, '')
    return /^[+-]?$/.test(value) ? Number(value + '1') : Number(value)
  }
  const x = coefficient(a), y = coefficient(b)
  return variable(a) === variable(b) && Number.isFinite(x) && Number.isFinite(y) && x !== y
}

// 只比较同一步的同形算式。整行有多个差异或仅仅是等价写法时，不猜测错处。
function difference(ink: string, step: Step): Difference | undefined {
  const expected = tokens(step.after)
  if (!expected) return
  const actual = tokens(ink)
  if (actual && actual.length === expected.length) {
    const index = actual.findIndex((s, i) => s !== expected[i])
    if (index < 0 || actual.some((s, i) => i !== index && s !== expected[i])) return
    const wrong = actual[index]!, correct = expected[index]!
    const inequality = /^[<>≤≥]$/
    if (!sameVariable(wrong, correct) && !(inequality.test(wrong) && inequality.test(correct))) return
    return { ...step, prefix: actual.slice(0, index).join(''), wrong, suffix: actual.slice(index + 1).join(''),
      expected: correct, excerpt: false }
  }
  // 文字证据必须明确给出改错方向，且正确项在该步只出现一次。绝不补写学生未写的整行。
  const pairs = [...ink.matchAll(/(?:把|将)([+\-.\da-zA-Z]+)(?:误?写[成为]|误?抄[成为]|误?算[成为])([+\-.\da-zA-Z]+)(?=[，,。；;]|$)/g)]
  if (pairs.length !== 1) return
  const [, correct, wrong] = pairs[0]!
  if (!sameVariable(correct!, wrong!) || expected.filter(t => t === correct).length !== 1) return
  return { ...step, prefix: '', suffix: '', expected: correct!, wrong: wrong!, excerpt: true }
}

function matchStep(fact: Finding) {
  const ink = mathText(fact.ink)
  if (!ink || !fact.refs.length || ink.length > 600) return
  const lines = ink.split('→')
  if (lines.length > 2) return
  const actual = lines[lines.length - 1]!
  const candidates = new Map<string, Difference>()
  for (const ref of fact.refs) {
    if (ref.length > 600) continue
    const parts = mathText(ref).split('→')
    if (parts.includes(actual) || parts.some(part => expand(part)?.after === actual)) return
    for (const [i, part] of parts.entries()) {
      if (!part) continue
      const before = parts[i - 1]
      const steps: (Step | undefined)[] = [
        { before: before && (tokens(before) || expand(before)) ? before : undefined, after: part },
        expand(part),
        /移项/.test(ink + fact.goal + fact.title) ? transpose(part) : undefined,
      ]
      for (const step of steps) {
        if (!step || (lines.length === 2 && step.before !== lines[0])) continue
        const result = difference(actual, step)
        if (!result) continue
        const key = step.after
        if (!candidates.has(key) || step.rule) candidates.set(key, result)
      }
    }
  }
  if (candidates.size === 1) return candidates.values().next().value
}

function missingPair({ ink, refs, kind }: Finding) {
  if (refs.length !== 1 || kind !== '漏分类讨论/漏解') return
  const answer = refs[0]!
  const pairs = [...answer.matchAll(/[（(]\s*(\d+)\s*[,，]\s*(\d+)\s*[)）]/g)]
  if (pairs.length < 3 || /[\\$]/.test(answer)) return
  const text = ink.replace(/[①②③④⑤⑥⑦⑧⑨⑩\s]/g, '')
  if (/[.\-−/＋+×÷<>]/.test(text)) return
  const numbers = text.match(/\d+/g) ?? []
  if (numbers.length !== 2 * (pairs.length - 1)) return
  const actual = new Set<string>()
  for (let i = 0; i < numbers.length; i += 2) actual.add(numbers[i] + ',' + numbers[i + 1])
  const missing = pairs.filter(p => !actual.has(p[1] + ',' + p[2]))
  if (missing.length !== 1 || actual.size !== pairs.length - 1 || new Set(pairs.map(p => p[1] + ',' + p[2])).size !== pairs.length) return
  return missing[0]![0]
}

export function comparisonFor(fact: Finding) {
  if (!fact.ink || !fact.refs.length) return
  const missing = missingPair(fact)
  if (missing) return { missing }
  const step = matchStep(fact)
  if (step) return { step }
}
