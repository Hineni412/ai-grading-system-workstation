import { computed, onScopeDispose, ref, shallowRef, watch } from 'vue'
import { ApiError } from '../../api/errors'
import { trainingApi, type TrainingKeyStepTypeStatsResponse, type TrainingOverview } from '../../api/training'
import { useMasteryOverviewStore } from '../../stores/mastery-overview'

export type MasteryOrigin = 'overview' | 'assembly' | 'chapter-exam'

interface SourceOptions {
  volumeId: string | null
  scopeClassIds?: string[] | null
  origin: MasteryOrigin
}

type Snapshot = { overview: TrainingOverview; steps: TrainingKeyStepTypeStatsResponse }
type State = 'idle' | 'loading' | 'ready' | 'error' | 'pending'

export function useTypeMasterySource(props: SourceOptions, isOpen: () => boolean) {
  const store = useMasteryOverviewStore()
  const explicit = computed(() => props.scopeClassIds != null)
  const classes = computed(() => props.scopeClassIds != null
    ? [...new Set(props.scopeClassIds)].sort()
    : props.origin === 'assembly' || store.scopeSelection === 'all' ? [] : [store.scopeSelection])
  const scope = computed(() => {
    const ids = classes.value
    return ids.length
      ? { mode: 'class' as const, class_id: ids.length === 1 ? ids[0] : undefined, class_ids: ids, student_ids: [] }
      : { mode: 'all' as const, student_ids: [] }
  })
  const cache = new Map<string, Snapshot>()
  const local = shallowRef<TrainingOverview | null>(null)
  const steps = shallowRef<TrainingKeyStepTypeStatsResponse | null>(null)
  const state = ref<State>('idle')
  const stepState = ref<State>('idle')
  const pending = ref(false)
  const revision = ref(0)
  const requestKey = computed(() => isOpen() && props.volumeId
    ? JSON.stringify([props.volumeId, explicit.value ? classes.value : null]) : '')

  function invalidate(event: Event) {
    if (!/^\/api\/(question-bank|students|sessions|review|training\/(evidence|assessments|submissions))\b/.test(
      (event as CustomEvent<string>).detail)) return
    cache.clear()
    if (explicit.value && isOpen()) revision.value++
  }
  window.addEventListener('api-data-written', invalidate)
  onScopeDispose(() => window.removeEventListener('api-data-written', invalidate))

  function refresh() {
    if (explicit.value) {
      cache.delete(requestKey.value)
      revision.value++
    } else {
      void store.refresh(props.volumeId)
    }
  }

  watch([requestKey, revision], ([key], _, cleanup) => {
    const volume = props.volumeId
    if (!volume || !key) return
    if (!explicit.value) {
      // All classes in assembly must not inherit the last single-class dashboard filter.
      if (props.origin === 'assembly') store.scopeSelection = 'all'
      if (props.origin !== 'overview' || store.loadState === 'idle') void store.load(volume, false, false)
      store.ensureKeySteps(volume)
      return
    }
    const hit = cache.get(key)
    local.value = hit?.overview ?? null
    steps.value = hit?.steps ?? null
    pending.value = false
    state.value = stepState.value = hit ? 'ready' : 'idle'
    if (hit || !classes.value.length) return
    const controller = new AbortController()
    const { signal } = controller
    cleanup(() => controller.abort())
    const body = {
      scope: scope.value,
      exam_scope: { mode: 'semester' as const, session_ids: [], curriculum_volume_id: volume },
    }
    state.value = stepState.value = 'loading'
    function publication(marked: boolean) {
      if (!signal.aborted && marked) pending.value = true
    }
    function failed(error: unknown): State {
      if (error instanceof ApiError && error.code === 'training_mastery_pending') {
        pending.value = true
        return 'pending'
      }
      return 'error'
    }
    void Promise.all([
      trainingApi.overview(body, signal, publication).then(result => {
        if (!signal.aborted) { local.value = result; state.value = 'ready' }
      }, error => { if (!signal.aborted) state.value = failed(error) }),
      trainingApi.keyStepTypeStats(body, signal, publication).then(result => {
        if (!signal.aborted) { steps.value = result; stepState.value = 'ready' }
      }, error => { if (!signal.aborted) stepState.value = failed(error) }),
    ]).then(() => {
      if (signal.aborted || pending.value || !local.value || !steps.value) return
      const oldest = cache.keys().next().value
      if (cache.size >= 6 && oldest) cache.delete(oldest)
      cache.set(key, { overview: local.value, steps: steps.value })
    })
  }, { immediate: true })

  return {
    classes, scope, refresh,
    overview: computed(() => explicit.value ? local.value : store.overview),
    keyStepStats: computed(() => explicit.value ? steps.value : store.keyStepStats),
    loadState: computed(() => explicit.value ? state.value : store.loadState),
    keyStepState: computed(() => explicit.value ? stepState.value : store.keyStepState),
    publicationPending: computed(() => explicit.value ? pending.value
      : store.publicationPending || store.keyStepPublicationPending),
  }
}
