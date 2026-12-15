<script setup lang="ts">
import { ChevronRight } from '@lucide/vue'
import { computed, ref, watch } from 'vue'
import { shortNodeName } from './model'
import type { StandingRosterSummary } from './standing-roster-summary'

const props = defineProps<{
  summary: StandingRosterSummary
  targetLabel: string
  examScope: string
}>()

const emit = defineEmits<{ openTarget: [key: string] }>()
const expanded = ref(false)
watch(() => props.summary, () => { expanded.value = false })
const remaining = computed(() => props.summary.allCommon.length - props.summary.common.length)
const needsAttention = computed(() => props.summary.coverage.weak + props.summary.coverage.unsteady)
const segments = computed(() => {
  const { weak, unsteady, stable, insufficient, unobserved } = props.summary.coverage
  return [
    { key: 'weak', label: '有明显薄弱', count: weak },
    { key: 'unsteady', label: '仅还不稳', count: unsteady },
    { key: 'stable', label: '未检出需关注项', count: stable },
    { key: 'insufficient', label: '仅证据不足', count: insufficient },
    { key: 'unobserved', label: '暂无作答', count: unobserved },
  ].filter(segment => segment.count > 0)
})
const movement = computed(() => {
  const { up, flat, down, insufficient } = props.summary.movement
  return [
    { key: 'up', label: '上升', count: up }, { key: 'flat', label: '持平', count: flat },
    { key: 'down', label: '下滑', count: down }, { key: 'insufficient', label: '场次不足', count: insufficient },
  ]
})
</script>

<template>
  <aside class="standing-inspector standing-roster-summary" aria-labelledby="standing-roster-heading">
    <header class="standing-inspector-head standing-roster-head">
      <h3 id="standing-roster-heading">名单总览</h3>
      <span class="standing-inspector-meta">当前筛选 · {{ summary.total }} 人</span>
    </header>

    <div class="standing-inspector-body standing-roster-body">
      <template v-if="summary.total">
        <section aria-labelledby="standing-coverage-heading">
          <div class="standing-inspector-section-head">
            <h4 id="standing-coverage-heading">需关注学生</h4><small>本册{{ targetLabel }}</small>
          </div>
          <p class="standing-roster-total"><strong>{{ needsAttention }}</strong><span> / {{ summary.total }} 人</span></p>
          <div class="standing-roster-meter" aria-hidden="true">
            <span v-for="segment in segments" :key="segment.key" :class="`is-${segment.key}`" :style="{ flexGrow: segment.count }"></span>
          </div>
          <ul class="standing-roster-legend">
            <li v-for="segment in segments" :key="segment.key">
              <i :class="`is-${segment.key}`" aria-hidden="true"></i>
              {{ segment.label }} <strong>{{ segment.count }}</strong>
            </li>
          </ul>
        </section>

        <section aria-labelledby="standing-movement-heading">
          <div class="standing-inspector-section-head">
            <h4 id="standing-movement-heading">近期位次</h4><small>{{ examScope }}</small>
          </div>
          <dl class="standing-roster-movement">
            <div v-for="status in movement" :key="status.key" :class="`is-${status.key}`">
              <dt>{{ status.label }}</dt>
              <dd>
                <span aria-hidden="true"><i :style="{ width: status.count / summary.total * 100 + '%' }"></i></span>
                <strong>{{ status.count }} <small>人</small></strong>
              </dd>
            </div>
          </dl>
        </section>

        <section v-if="summary.common.length" class="standing-roster-common" aria-labelledby="standing-common-heading">
          <div class="standing-inspector-section-head">
            <h4 id="standing-common-heading">共同关注{{ targetLabel }}</h4>
            <button v-if="remaining" type="button" class="app-text-action"
              :aria-expanded="expanded" @click="expanded = !expanded">
              {{ expanded ? '收起' : `展开其余 ${remaining} 项` }}
            </button>
          </div>
          <div class="standing-roster-columns" aria-hidden="true">
            <span>{{ targetLabel }}与章节</span><span>明显薄弱</span><span>还不稳</span><span>需关注 / 有作答</span>
          </div>
          <ul class="standing-roster-targets">
            <li v-for="target in expanded ? summary.allCommon : summary.common" :key="target.node.knowledge_key">
              <button type="button" class="standing-roster-columns" @click="emit('openTarget', target.node.knowledge_key)"
                :aria-label="`${shortNodeName(target.node)}，${target.chapter}，明显薄弱 ${target.weak} 人，还不稳 ${target.concern - target.weak} 人，需关注 ${target.concern} 人，有作答 ${target.observed} 人`">
                <span class="standing-target-identity"><span>{{ shortNodeName(target.node) }}</span><small>{{ target.chapter }}</small></span>
                <span :class="{ 'is-weak': target.weak }">{{ target.weak }}</span>
                <span :class="{ 'is-unsteady': target.concern > target.weak }">{{ target.concern - target.weak }}</span>
                <span class="standing-roster-count"><strong>{{ target.concern }}</strong> / {{ target.observed }} 人</span>
                <ChevronRight :size="14" aria-hidden="true" />
              </button>
            </li>
          </ul>
        </section>
      </template>
      <p v-else class="standing-inspector-empty">当前筛选下没有学生可汇总。</p>
    </div>
  </aside>
</template>
