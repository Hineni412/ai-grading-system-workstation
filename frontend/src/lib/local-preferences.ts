// 本机界面偏好或可从服务器重建的索引。业务草稿及待确认操作须单独处理写入失败。
export function readLocalPreference(key: string): string | null {
  try { return localStorage.getItem(key) } catch { return null }
}

export function writeLocalPreference(key: string, value: string | null): boolean {
  try {
    if (value === null) localStorage.removeItem(key)
    else localStorage.setItem(key, value)
    return true
  } catch { return false }
}
