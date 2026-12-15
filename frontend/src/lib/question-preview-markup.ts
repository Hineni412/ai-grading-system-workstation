export function restoreTableMarkup(html: string): string {
  const chunks: string[] = []
  let depth = 0
  let start = 0
  let offset = 0
  // Restore only bare table tags in complete tables. Text and other markup stay escaped.
  for (const tag of html.matchAll(/&lt;(\/?)table&gt;/gi)) {
    if (!tag[1]) {
      if (depth === 0) start = tag.index
      depth += 1
    } else if (depth > 0) {
      depth -= 1
      if (depth === 0) {
        const end = tag.index + tag[0].length
        chunks.push(html.slice(offset, start), html.slice(start, end)
          .replace(/&lt;(\/?(?:table|thead|tbody|tfoot|tr|th|td)|br\s*\/?)&gt;/gi, '<$1>')
          // Cells were escaped when the table was saved and again as fallback text.
          // Leave one encoding layer for the browser, including for TeX alignment &.
          .replace(/&amp;(lt|gt|amp);/gi, '&$1;'))
        offset = end
      }
    }
  }
  return chunks.join('') + html.slice(offset)
}
