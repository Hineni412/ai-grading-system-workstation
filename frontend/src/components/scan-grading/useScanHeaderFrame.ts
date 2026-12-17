import { shallowRef, watch } from 'vue'
import { fetchRegionWorkspace, type RegionWorkspace } from '../../api/template-regions'

const nameIds = new Set(['__student_name__', 'student_name', 'name', '姓名', '姓名区域'])

// 坐标是样卷像素，显示时按正面原图的宽、高分别换算。只读正式框，不使用未提交的草稿。
function headerFrame(workspace: RegionWorkspace) {
  const page = workspace.template.pages.front
  const name = workspace.formal_regions.find(region => region.page === 'front'
    && nameIds.has((region.mapped_question_id || region.detected_question_id || '').trim()))
  if (!workspace.template.is_confirmed || !name || name.w <= 0 || name.h <= 0) return null
  const left = Math.max(0, name.x - name.w * 0.15)
  const top = Math.max(0, name.y - name.h * 0.25)
  // 短姓名框向右带出相邻的班级栏，已经覆盖整行的框只留少量边距。
  const extra = Math.max(name.w * 0.15, Math.min(name.w * 1.6, page.width * 0.55 - name.w))
  const width = Math.min(page.width, name.x + name.w + extra) - left
  const height = Math.min(page.height, name.y + name.h * 1.25) - top
  if (width <= 0 || height <= 0) return null
  return {
    aspectRatio: String(width / height),
    '--paper-width': (page.width / width) * 100 + '%',
    '--paper-height': (page.height / height) * 100 + '%',
    '--paper-left': -(left / width) * 100 + '%',
    '--paper-top': -(top / height) * 100 + '%',
    '--name-offset-y': -((name.y + name.h / 2) / page.height) * 100 + '%',
  }
}

export type ScanHeaderFrame = ReturnType<typeof headerFrame>

export function useScanHeaderFrame(session: () => number | null) {
  const frame = shallowRef<ScanHeaderFrame>(null)
  watch(session, async (id, _, onCleanup) => {
    frame.value = null
    if (!id) return
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    try {
      const workspace = await fetchRegionWorkspace(id, controller.signal)
      if (!controller.signal.aborted && workspace.session_id === id) frame.value = headerFrame(workspace)
    } catch { /* 旧场次或样卷不可读时展示卷首。 */ }
  }, { immediate: true })
  return frame
}
