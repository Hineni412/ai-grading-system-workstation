<script setup lang="ts">
import { ref, computed, onBeforeUnmount, onMounted, watch } from 'vue'
import { ChartColumn, Table2 } from '@lucide/vue'
import { useResizeObserver } from '@vueuse/core'
import { init, use, type ECharts } from 'echarts/core'
import { BarChart } from 'echarts/charts'
import { TooltipComponent, GridComponent } from 'echarts/components'
import { SVGRenderer } from 'echarts/renderers'
import AppClassFilter from '../AppClassFilter.vue'
import AppButton from '../AppButton.vue'
import ScoreTable from './ScoreTable.vue'
import ChoiceBar from './ChoiceBar.vue'
import { band, bands, densities, examples, type Density, type Example } from './examples'

use([BarChart, TooltipComponent, GridComponent, SVGRenderer])
const density = defineModel<Density>('density', { required: true })
defineEmits<{ inspect: [student: Example] }>()
const group = ref<string | null>(null)
const bucket = ref(-1)
const all = computed(() => examples.filter(x => !group.value || x.group === group.value))
const rows = computed(() => all.value.filter(x => bucket.value === -1 || band(x.total) === bucket.value))
const counts = computed(() => bands.map((_, i) => all.value.filter(x => band(x.total) === i).length))
const chart = ref<HTMLDivElement>()
let instance: ECharts | undefined
function update() {
  if (!chart.value || !instance) return
  const css = getComputedStyle(chart.value)
  const color = (name: string) => css.getPropertyValue('--' + name).trim()
  const radius = parseFloat(color('radius-tag'))
  instance.setOption({
    animation: false, textStyle: { fontFamily: css.fontFamily },
    grid: { top: 25, bottom: 30, left: 28, right: 16 },
    tooltip: { trigger: 'item', renderMode: 'richText', formatter: '{b} 分  ·  {c} 人' },
    xAxis: { type: 'category', data: bands, axisLabel: {color: color('yz-chart-axis')}, axisTick: { show: false }, axisLine: { lineStyle: { color: color('color-border-default') } } },
    yAxis: { type: 'value', minInterval: 1, splitLine: { lineStyle: { color: color('yz-chart-grid') } }, axisLabel: { color: color('yz-chart-axis') } },
    series: [{ type: 'bar', barMaxWidth: 62, label: { show: true, position: 'top', color: color('color-text-primary') },
      data: counts.value.map((value, i) => ({ value, itemStyle: { borderRadius: [radius, radius, 0, 0],
        color: color((bucket.value < 0 ? value === Math.max(...counts.value) : i === bucket.value) ? 'yz-chart-peak' : 'yz-chart-bar') } })) }],
  })
}
function pick(i: number) { bucket.value = bucket.value === i ? -1 : i }
onMounted(() => {
  instance = init(chart.value!, undefined, { renderer: 'svg' })
  instance.on('click', data => pick(data.dataIndex))
  update()
})
useResizeObserver(chart, () => instance?.resize())
watch([counts, bucket], update, { flush: 'post' })
onBeforeUnmount(() => instance?.dispose())
</script>

<template>
  <section class="yz-card">
    <div class="yz-head"><h2><ChartColumn />成绩分布</h2>
      <AppClassFilter v-model="group" :classes="['1', '2']" @change="bucket = -1" /></div>
    <div ref="chart" class="yz-chart" aria-hidden="true" />
    <div class="yz-line">
      <button v-for="(label, i) in bands" :key="label" class="yz-chip" :aria-pressed="bucket === i" @click="pick(i)">
        {{ label }} · {{ counts[i] }} 人
      </button>
    </div>
  </section>
  <section class="yz-card">
    <div class="yz-head"><h2><Table2 />成绩明细 · {{ rows.length }} 人</h2>
      <div class="yz-line">
        <AppButton v-if="bucket !== -1" size="small" variant="ghost" @click="bucket = -1">清除分段</AppButton>
        <ChoiceBar v-model="density" label="信息密度" :options="densities" />
      </div>
    </div>
    <ScoreTable :rows="rows" @inspect="$emit('inspect', $event)" />
    <p v-if="!rows.length" class="yz-muted">这个分数段没有学生。</p>
    <div class="yz-line yz-foot"><span class="yz-full">满分</span><span class="yz-partial">部分得分</span><span class="yz-zero">零分</span></div>
  </section>
</template>
