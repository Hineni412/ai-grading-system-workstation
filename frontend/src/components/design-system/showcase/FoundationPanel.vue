<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Palette, ArrowRight, Check, ChevronRight, ListChecks, Type, Grid2X2, Timer, ChartNoAxesColumn } from '@lucide/vue'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import StatusBadge from '../StatusBadge.vue'
import { OVERVIEW_BANDS } from '../../results-center/results-overview'
import { densities, examples, statuses } from './examples'

defineProps<{ mini?: boolean }>()
defineEmits<{ more: [] }>()
const palette = [
  ['鸢尾蓝', 'accent', '主操作、当前选择'], ['工作区', 'bg-app', '页面背景'],
  ['内容面', 'bg-surface', '表格与面板'], ['主要文字', 'text-primary', '正文与标题'],
  ['次要文字', 'text-secondary', '说明文字'], ['AI 初评', 'ai', '模型建议'],
  ['教师确认', 'teacher', '教师最终决定'], ['待复核', 'warning-mark', '用黄色标记需要人工确认的内容，文字用深色'],
  ['错误', 'danger', '操作失败或人机冲突'], ['边框', 'border-default', '控件边界'],
] as const
const bandShares = [22, 26, 20, 16, 16]
const index = ref(0)
const topics = ['二元一次方程组', '一次函数的图象', '分式的化简']
const topic = ref(topics[0])
const students = ref(examples.slice(0, 6).map(({ name }, i) => ({ name, checked: [0, 1, 4].includes(i) })))
const steps = [['消元', '两式相加，消去未知数 y。'], ['回代', '把 x 的值代入原方程，求出 y。']] as const
const expanded = ref(0)
const types = [['页面标题', 'h2', '成绩中心'], ['区块标题', 'h3', '班级对比'], ['题面', 'question', '解方程 x² − 5x + 6 = 0'], ['正文', 'body', '按题号核对学生作答'], ['表格', 'dense', '第 16 题考查二次函数'], ['辅助', 'caption', '共 80 份答卷']] as const
const corners = [['标签', 'tag'], ['控件', 'control'], ['面板', 'panel'], ['弹窗', 'overlay']] as const
const motions = [['悬停', 'fast'], ['状态切换', 'base'], ['页面', 'page'], ['抽屉', 'drawer']] as const
const tokens = ref<Record<string, string>>({})
const selected = computed(() => palette[index.value]!)
onMounted(() => {
  const css = getComputedStyle(document.documentElement)
  const keys = [...palette.map(p => 'color-' + p[1]), ...types.map(t => 'font-size-' + t[1]),
    ...corners.map(r => 'radius-' + r[1]), ...motions.map(m => 'duration-' + m[1])]
  tokens.value = Object.fromEntries(keys.map(k => [k, css.getPropertyValue('--' + k).trim().toUpperCase()]))
})
</script>

<template>
  <section class="yz-card">
    <div class="yz-head"><h2><Palette />{{ mini ? '基础配色' : '颜色与用途' }}</h2>
      <button v-if="mini" class="yz-link" @click="$emit('more')">全部色值 <ArrowRight /></button>
    </div>
    <div class="yz-palette">
      <button v-for="([name, key], i) in palette.slice(0, mini ? 5 : 10)" :key="key"
        :aria-pressed="index === i" @click="index = i">
        <span :style="{background: 'var(--color-' + key + ')'}"><Check v-if="index === i" :size="16" /></span>
        <b>{{ name }}</b><code>{{ tokens['color-' + key] }}</code>
      </button>
    </div>
    <div class="yz-token-info" aria-live="polite"><i :style="{background: 'var(--color-' + selected[1] + ')'}" />
      {{ selected[2] }} <code>--color-{{ selected[1] }}</code>
    </div>
  </section>
  <template v-if="!mini">
    <section class="yz-card">
      <div class="yz-head"><h2><ListChecks />选中与展开</h2></div>
      <div class="yz-grid yz-selection">
        <div role="group" aria-label="选择题型">
          <h3>选择题型</h3>
          <button v-for="name in topics" :key="name" class="app-choice-mark" :aria-pressed="topic === name" @click="topic = name">{{ name }}</button>
        </div>
        <div role="group" aria-label="选择学生">
          <h3>勾选学生</h3>
          <div class="yz-roster">
            <TCheckbox v-for="student in students" :key="student.name" v-model="student.checked"
              class="app-student-option" :class="{ 'is-selected': student.checked }">
              {{ student.name }}
            </TCheckbox>
          </div>
        </div>
        <div>
          <h3>展开评分点</h3>
          <template v-for="([goal, rule], i) in steps" :key="goal">
            <button :aria-expanded="expanded === i" @click="expanded = expanded === i ? -1 : i">
              <ChevronRight :size="14" aria-hidden="true" /><strong>S{{ i + 1 }}</strong>{{ goal }}
            </button>
            <p v-if="expanded === i">{{ rule }}</p>
          </template>
        </div>
      </div>
    </section>
    <section class="yz-card">
      <div class="yz-head"><h2><ChartNoAxesColumn />状态与分数分布</h2></div>
      <div class="yz-line">
        <StatusBadge v-for="status in statuses" :key="status.tone" v-bind="status" />
      </div>
      <p class="yz-muted">班级对比和工作台共用五档分数色。每档用一种纯色，图例与色条同色。</p>
      <span class="overview__bandbar">
        <i v-for="(band, i) in OVERVIEW_BANDS" :key="band.id" :data-band="band.id"
          :style="{ width: bandShares[i] + '%' }">{{ bandShares[i] }}%</i>
      </span>
      <p class="overview__legend">
        <span v-for="band in OVERVIEW_BANDS" :key="band.id">
          <i :data-band="band.id" aria-hidden="true"></i>{{ band.label }} {{ band.range }}
        </span>
      </p>
    </section>
    <div class="yz-pair">
      <section class="yz-card">
        <div class="yz-head"><h2><Type />文字层级</h2></div>
        <div v-for="[kind, key, sample] in types" :key="key" class="yz-type">
          <span>{{ kind }}</span><span :style="{fontSize: 'var(--font-size-' + key + ')', fontFamily: key === 'question' ? 'var(--font-family-document)' : undefined}">{{ sample }}</span>
          <code>{{ tokens['font-size-' + key]?.toLowerCase() }}</code>
        </div>
      </section>
      <section class="yz-card">
        <div class="yz-head"><h2><Grid2X2 />圆角与间距</h2></div>
        <div class="yz-corners">
          <div v-for="[name, key] in corners" :key="key" :style="{borderRadius: 'var(--radius-' + key + ')'}">
            {{ name }}<b>{{ tokens['radius-' + key]?.toLowerCase() }}</b>
          </div>
        </div>
        <div v-for="(label,i) in ['图文间距','组内间距','区块间距','内容留白']" :key="label" class="yz-type">
          <span>{{ label }}</span><i :style="{width:'calc(var(--space-' + (i+1) + ') * 8)'}" /><code>{{ (i+1)*4 }}px</code>
        </div>
      </section>
    </div>
    <section class="yz-card">
      <div class="yz-head"><h2><Timer />动效与密度</h2></div>
      <div class="yz-line"><span v-for="[name, key] in motions" :key="key">{{ name }}　{{ tokens['duration-' + key]?.toLowerCase() }}</span></div>
      <p class="yz-muted">{{ densities.map(d => d.label + ' · ' + d.usage).join('　　 ') }}</p>
    </section>
  </template>
</template>
