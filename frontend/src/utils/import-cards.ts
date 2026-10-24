import type { ImportCardPage, ImportCardRegion } from '../api/score-import'

export interface CardUpload { file: File; path: string }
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

export function sameCardSide(a: ImportCardPage, b: ImportCardPage): boolean {
  return Boolean(a.card_side && a.card_side === b.card_side
    && Math.abs((a.width / a.height) / (b.width / b.height) - 1) <= .02)
}

export function cardSideLabel(page: ImportCardPage): string {
  return page.card_side === 'front' ? '正面' : page.card_side === 'back' ? '反面' : '第 ' + page.page_number + ' 页'
}

export interface StudentCards { key: string; studentId: number | null; name: string; className: string; pages: ImportCardPage[] }
export function studentCards(pages: ImportCardPage[]): StudentCards[] {
  const groups = new Map<string, StudentCards>()
  for (const page of pages) {
    const key = page.student_id ? 'student-' + page.student_id : 'page-' + page.id
    let group = groups.get(key)
    if (!group) {
      group = { key, studentId: page.student_id, name: page.student_name || '学生待对应', className: page.class_name || '', pages: [] }
      groups.set(key, group)
    }
    group.pages.push(page)
  }
  for (const group of groups.values()) group.pages.sort((a, b) =>
    (a.card_side === 'front' ? 0 : a.card_side === 'back' ? 1 : 2) - (b.card_side === 'front' ? 0 : b.card_side === 'back' ? 1 : 2) || a.id - b.id)
  return [...groups.values()]
}
