// Check runtime imports between application modules. Export the same graph with --dot.
import { readdirSync, readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'
import { parse } from 'vue/compiler-sfc'

const root = fileURLToPath(new URL('../src/', import.meta.url))
const files = readdirSync(root, { recursive: true })
  .map(file => file.replaceAll('\\', '/'))
  .filter(file => /\.(?:vue|tsx?|mts)$/.test(file)
    && !/(^|\/)(__tests__|test)\//.test(file) && !/\.(spec|test)\.tsx?$/.test(file))
  .sort()
const graph = new Map(files.map(file => [file, new Set()]))

function resolveImport(source, id) {
  if (!id.startsWith('.') && !id.startsWith('@/')) return
  const relative = id.startsWith('@/') ? id.slice(2) : path.posix.join(path.posix.dirname(source), id)
  const base = path.posix.normalize(relative).replace(/\/$/, '')
  const candidates = [base]
  for (const extension of ['.ts', '.tsx', '.mts', '.vue']) {
    candidates.push(base + extension, base + '/index' + extension)
  }
  if (base.endsWith('.js')) candidates.push(base.slice(0, -3) + '.ts', base.slice(0, -3) + '.tsx')
  if (base.endsWith('.mjs')) candidates.push(base.slice(0, -4) + '.mts')
  return candidates.find(candidate => graph.has(candidate))
}

function runtimeImport(statement) {
  if (!ts.isImportDeclaration(statement) && !ts.isExportDeclaration(statement)) return
  if (!statement.moduleSpecifier || !ts.isStringLiteral(statement.moduleSpecifier)) return
  const clause = ts.isImportDeclaration(statement) ? statement.importClause : statement
  if (clause?.isTypeOnly) return
  // With verbatimModuleSyntax, inline type specifiers still load the source module.
  return statement.moduleSpecifier.text
}

for (const file of files) {
  const content = readFileSync(path.join(root, file), 'utf8')
  let scripts = [content]
  if (file.endsWith('.vue')) {
    const { descriptor, errors } = parse(content, { filename: file })
    if (errors.length) throw new Error(`Cannot parse ${file}: ${errors[0]}`)
    scripts = []
    for (const block of [descriptor.script, descriptor.scriptSetup]) {
      if (block?.src) {
        const target = resolveImport(file, block.src)
        if (target) graph.get(file).add(target)
      } else if (block) scripts.push(block.content)
    }
  }
  for (const script of scripts) {
    const tree = ts.createSourceFile(file, script, ts.ScriptTarget.Latest, false,
      file.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS)
    for (const statement of tree.statements) {
      const id = runtimeImport(statement)
      const target = id && resolveImport(file, id)
      if (target) graph.get(file).add(target)
    }
  }
}

const visited = new Set()
const active = new Set()
function check(file) {
  if (active.has(file)) {
    const chain = [...active]
    throw new Error(`Frontend import cycle: ${[...chain.slice(chain.indexOf(file)), file].join(' -> ')}`)
  }
  if (visited.has(file)) return
  active.add(file)
  for (const target of graph.get(file)) check(target)
  active.delete(file)
  visited.add(file)
}

if (process.argv.includes('--dot')) {
  console.log('digraph imports {')
  for (const [file, targets] of graph) {
    console.log(`  "${file}";`)
    for (const target of targets) console.log(`  "${file}" -> "${target}";`)
  }
  console.log('}')
} else {
  for (const file of files) check(file)
  console.log(`Checked ${files.length} frontend modules for static runtime import cycles.`)
}
