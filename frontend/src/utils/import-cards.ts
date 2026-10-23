import type { ImportCardPage, ImportCardRegion } from '../api/score-import'

export interface CardUpload { file: File; path: string }
export interface CardLayout { source: ImportCardPage; pages: ImportCardPage[] }
export const isCardFile = (name: string) => /\.(pdf|png|jpe?g|tiff?|bmp|webp)$/i.test(name)

// Directory readers return batches. Read every batch, including nested folders.
export async function droppedCardFiles(data: DataTransfer): Promise<CardUpload[]> {
  const files = Array.from(data.files)
  const entries = Array.from(data.items).map(item => item.webkitGetAsEntry?.()).filter(entry => entry != null)
  async function collect(entry: FileSystemEntry): Promise<CardUpload[]> {
    if (entry.isFile) {
      const file = await new Promise<File>((resolve, reject) => (entry as FileSystemFileEntry).file(resolve, reject))
      return [{ file, path: entry.fullPath.replace(/^\//, '') }]
    }
    const reader = (entry as FileSystemDirectoryEntry).createReader()
    const result: CardUpload[] = []
    for (;;) {
      const batch = await new Promise<FileSystemEntry[]>((resolve, reject) => reader.readEntries(resolve, reject))
      if (!batch.length) return result
      for (const child of batch) result.push(...await collect(child))
    }
  }
  if (!entries.length) return files.map(file => ({ file, path: file.name }))
  const result: CardUpload[] = []
  for (const entry of entries) result.push(...await collect(entry))
  return result
}

export function scaleCardRegions(regions: ImportCardRegion[], source: ImportCardPage, target: ImportCardPage): ImportCardRegion[] {
  return regions.map(r => {
    const x = Math.round(r.x / source.width * target.width)
    const y = Math.round(r.y / source.height * target.height)
    return { question_id: r.question_id, x, y,
      w: Math.max(1, Math.round((r.x + r.w) / source.width * target.width) - x),
      h: Math.max(1, Math.round((r.y + r.h) / source.height * target.height) - y) }
  })
}

function normalizedRegions(page: ImportCardPage) {
  return page.regions.map(r => ({ question: r.question_id,
    bounds: [r.x / page.width, r.y / page.height, r.w / page.width, r.h / page.height] }))
    .sort((a, b) => a.question.localeCompare(b.question) || a.bounds[0]! - b.bounds[0]! || a.bounds[1]! - b.bounds[1]!)
}

export function cardLayouts(pages: ImportCardPage[]): CardLayout[] {
  const groups: CardLayout[] = []
  for (const page of pages) {
    if (!page.regions.length) continue
    const current = normalizedRegions(page)
    const group = groups.find(({ source }) => {
      if (Math.abs((source.width / source.height) / (page.width / page.height) - 1) > .02) return false
      const other = normalizedRegions(source)
      return other.length === current.length && other.every((region, i) => region.question === current[i]!.question
        && region.bounds.every((value, j) => Math.abs(value - current[i]!.bounds[j]!) <= .005))
    })
    if (group) group.pages.push(page)
    else groups.push({ source: page, pages: [page] })
  }
  return groups
}

export function cardQuestionLabel(page: ImportCardPage): string {
  const values = [...new Set(page.regions.map(r => r.question_id.replace(/^Q/, '')))]
  return values.length ? `第 ${values.slice(0, 6).join('、')}${values.length > 6 ? ' 等' : ''} 题` : '题区待识别'
}
