<script setup lang="ts">
import { computed } from 'vue'
import { shortNodeName } from './model'
import type { StandingRosterSummary } from './standing-roster-summary'

const props = defineProps<{
  summary: StandingRosterSummary
  targetLabel: string
  examScope: string
}>()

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
      <div>
        <h3 id="standing-roster-heading">名单总览</h3>
        <p class="standing-inspector-meta">当前筛选 · {{ summary.total }} 人</p>
      </div>
    </header>

    <div class="standing-inspector-body">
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

        <section v-if="summary.common.length" aria-labelledby="standing-common-heading">
          <div class="standing-inspector-section-head">
            <h4 id="standing-common-heading">共同关注{{ targetLabel }}</h4><small>需关注 / 有作答</small>
          </div>
          <ul class="standing-roster-targets">
            <li v-for="target in summary.common" :key="target.node.knowledge_key">
              <span class="standing-target-identity"><span>{{ shortNodeName(target.node) }}</span><small>{{ target.chapter }}</small></span>
              <span class="standing-roster-count"><strong>{{ target.concern }}</strong> / {{ target.observed }} 人</span>
            </li>
          </ul>
        </section>

        <section aria-labelledby="standing-movement-heading">
          <div class="standing-inspector-section-head">
            <h4 id="standing-movement-heading">近期位次</h4><small>{{ examScope }}</small>
          </div>
          <dl class="standing-roster-movement">
            <div v-for="status in movement" :key="status.key">
              <dt>{{ status.label }}</dt><dd :class="`is-${status.key}`">{{ status.count }} <small>人</small></dd>
            </div>
          </dl>
        </section>
      </template>
      <p v-else class="standing-inspector-empty">当前筛选下没有学生可汇总。</p>
    </div>
  </aside>
</template>
