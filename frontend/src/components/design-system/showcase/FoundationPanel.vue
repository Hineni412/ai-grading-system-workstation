<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Palette, ArrowRight, Check, Type, Grid2X2, Timer } from '@lucide/vue'
import { densities } from './examples'

defineProps<{ mini?: boolean }>()
defineEmits<{ more: [] }>()
const palette = [
  ['鸢尾蓝', 'accent', '主操作、当前选择'], ['工作区', 'bg-app', '页面背景'],
  ['内容面', 'bg-surface', '表格与面板'], ['主要文字', 'text-primary', '正文与标题'],
  ['次要文字', 'text-secondary', '说明文字'], ['AI 初评', 'ai', '模型建议'],
  ['教师确认', 'teacher', '教师最终决定'], ['待复核', 'warning', '需要人工确认'],
  ['错误', 'danger', '操作失败或人机冲突'], ['边框', 'border-default', '控件边界'],
] as const
const index = ref(0)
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
