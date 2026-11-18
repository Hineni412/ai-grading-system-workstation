import { watch } from 'vue'
import { subscribeTaskUpdates } from '../../api/jobs'

export function useSemesterPublication(
  pendingVolume: () => string | null | undefined,
  reading: () => boolean,
  refresh: () => void,
): void {
  watch(pendingVolume, (volume, _previous, onCleanup) => {
    if (!volume) return
    let refreshQueued = false
    let needsCatchup = true
    function refreshWhenIdle() {
      if (!refreshQueued || reading() || pendingVolume() !== volume) return
      refreshQueued = false
      refresh()
    }
    const stop = watch(reading, refreshWhenIdle, { flush: 'post' })
    const unsubscribe = subscribeTaskUpdates(updates => {
      if (updates === null) {
        // A publication can land before the stream is ready or while it is disconnected.
        if (!needsCatchup) return
        needsCatchup = false
      } else if (!updates.some(update => update[0] === 'semester-mastery' && update[1] === volume)) {
        return
      }
      refreshQueued = true
      refreshWhenIdle()
    }, () => { needsCatchup = true })
    onCleanup(() => { stop(); unsubscribe() })
  }, { immediate: true, flush: 'sync' })
}
