<script lang="ts">
import { reviewLessonsApi, type ClassroomDeck } from '../../api/review-lessons'

interface LessonPlayerController {
  destroy(): void
}
interface LessonPlayerOptions {
  mode: 'embedded' | 'classroom'
}
declare global {
  interface Window {
    LessonPlayer?: { mount(root: HTMLElement, deck: ClassroomDeck, opts: LessonPlayerOptions): LessonPlayerController }
  }
}

let playerAssetsPromise: Promise<void> | null = null
async function loadPlayerAssets(sessionId: number): Promise<void> {
  if (window.LessonPlayer) return
  if (playerAssetsPromise) return playerAssetsPromise
  playerAssetsPromise = (async () => {
    const katex = (await import('katex')).default
    await import('katex/dist/katex.min.css')
    ;(window as unknown as { katex: unknown }).katex = katex
    const base = reviewLessonsApi.assetUrl(sessionId, '')
    if (!document.getElementById('lesson-player-css')) {
      const link = document.createElement('link')
      link.id = 'lesson-player-css'; link.rel = 'stylesheet'
      link.href = base + 'player.css'
      document.head.appendChild(link)
    }
    for (const name of ['player_dom.js', 'player.js']) {
      if (window.LessonPlayer) break
      await new Promise<void>((resolve, reject) => {
        const s = document.createElement('script')
        s.src = base + name
        s.onload = () => resolve()
        s.onerror = () => { s.remove(); reject(new Error('课堂播放器加载失败。')) }
        document.head.appendChild(s)
      })
    }
  })().catch((error: unknown) => { playerAssetsPromise = null; throw error })
  return playerAssetsPromise
}
</script>
<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import StatePanel from '../design-system/StatePanel.vue'

const props = defineProps<{
  sessionId: number; deck: ClassroomDeck
} & LessonPlayerOptions>()
const host = ref<HTMLElement | null>(null)
const loadError = ref('')
const loading = ref(false)
let controller: LessonPlayerController | null = null
let generation = 0

async function mount() {
  const current = ++generation
  loading.value = true
  loadError.value = ''
  destroy()
  try {
    await loadPlayerAssets(props.sessionId)
    if (current !== generation || !host.value) return
    if (!window.LessonPlayer) {
      playerAssetsPromise = null
      throw new Error('未加载课堂播放器')
    }
    controller = window.LessonPlayer.mount(host.value, props.deck, { mode: props.mode })
  } catch {
    if (current === generation) loadError.value = '课堂播放器加载失败。'
  } finally {
    if (current === generation) loading.value = false
  }
}
function destroy() { controller?.destroy(); controller = null }
onMounted(() => { void mount() })
watch(() => [props.deck, props.mode, props.sessionId] as const, () => { void mount() })
onBeforeUnmount(() => { generation++; destroy() })
</script>

<template>
  <StatePanel v-if="loadError" compact kind="error" :title="loadError" retry-label="重试" @retry="mount" />
  <StatePanel v-else-if="loading" compact kind="loading" title="正在加载课堂播放器" />
  <div ref="host" class="lesson-player-host" />
</template>
