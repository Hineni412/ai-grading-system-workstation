// 只供首次打开页面的只读请求使用。一个入口最多保留一份，交给页面后即移除。
// 保存、冲突恢复和手动刷新继续走原接口。
const pending = new Set<AbortController>()

export function discardEntryReads() {
  for (const controller of pending) controller.abort()
  pending.clear()
}

export function entryRead<Args extends unknown[], T>(
  fetch: (signal: AbortSignal, ...args: Args) => Promise<T>,
  keyOf: (...args: Args) => string = (...args) => JSON.stringify(args),
) {
  type Entry = { key: string; controller: AbortController; request: Promise<T>; value?: T }
  let entry: Entry | undefined
  let opened = false

  async function prepare(...args: Args) {
    if (opened) throw new DOMException('Already opened', 'AbortError')
    const key = keyOf(...args)
    if (entry?.key === key) return entry.request
    entry?.controller.abort()
    const controller = new AbortController()
    pending.add(controller)
    const timer = setTimeout(() => controller.abort(), 45_000)
    controller.signal.addEventListener('abort', () => {
      clearTimeout(timer)
      pending.delete(controller)
      if (entry?.controller === controller) entry = undefined
    }, { once: true })
    try {
      const request = fetch(controller.signal, ...args)
      entry = { key, request, controller }
      const value = await request
      if (entry?.controller === controller) entry.value = value
      return value
    } catch (error) {
      controller.abort()
      throw error
    }
  }

  // 已有结果时允许组件在首次渲染前直接采用，省掉先挂载加载态再销毁的开销。
  function take(...args: Args): T | undefined {
    if (!entry || entry.value === undefined || entry.key !== keyOf(...args)) return
    const saved = entry
    opened = true
    saved.controller.abort()
    return saved.value
  }

  // 角标和详情共用相同的统计。角标只查看，留给详情首次打开时接收。
  async function peek(...args: Args): Promise<T | undefined> {
    const saved = entry
    if (saved?.key !== keyOf(...args)) return
    const result = await saved.request.catch(() => undefined)
    return saved.controller.signal.aborted ? undefined : result
  }

  async function read(signal: AbortSignal = new AbortController().signal, ...args: Args): Promise<T> {
    signal.throwIfAborted()
    opened = true
    const saved = entry
    if (saved && saved.key === keyOf(...args)) {
      entry = undefined
      const cancel = () => saved.controller.abort()
      signal.addEventListener('abort', cancel, { once: true })
      try {
        const value = await saved.request
        if (!saved.controller.signal.aborted) return value
      } catch { /* 后台请求失败时由当前页按正常路径读取。 */ }
      finally {
        signal.removeEventListener('abort', cancel)
        cancel()
      }
      signal.throwIfAborted()
    } else {
      saved?.controller.abort()
    }
    return fetch(signal, ...args)
  }

  return { prepare, read, take, peek }
}
