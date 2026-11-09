export function formatClassName(value: string | null | undefined): string {
  const name = (value ?? '').trim()
  if (!name) return '未分班'
  return /^\d+$/.test(name) ? `${name}班` : name
}

export function sortClassNames(names: readonly string[]): string[] {
  return [...new Set(names)].sort((left, right) => {
    const unassigned = (name: string) => !name.trim() || name === '未分班'
    return Number(unassigned(left)) - Number(unassigned(right))
      || left.localeCompare(right, 'zh-CN', { numeric: true })
  })
}
