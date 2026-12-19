<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { Check, ChevronRight, Minus, Plus, Sparkles, X } from '@lucide/vue'
import AppButton from '../design-system/AppButton.vue'
import AppSelect from '../design-system/AppSelect.vue'
import { types, figureModes, type BoardCard, type Form, type Modifier, type Params } from '../../api/question-generation'

const props = defineProps<{ card: BoardCard; directions: Modifier[]; busy: boolean; model: string | null }>()
const emit = defineEmits<{ close: []; prepare: [params: Params, repair: boolean] }>()
const custom = ref(false)
const target = defineModel<string>('target')
const focus = computed(() => props.card.targets.find(t=>t.id === target.value))
const repair = ref(false)
const data = reactive<Params>({
  grade: '九年级', type_mix: { [props.card.content.type]: 2 }, modifiers: [], shift: 0,
  goal: '', extra: '', send_figure: false, figure_conditions: '',
  figure_mode: 'auto', figure_instruction: '',
})
const note = ref('')
const figureOptions = ref<HTMLDetailsElement>()
function revealOptions() {
  const el = figureOptions.value
  if (el?.open) el.scrollIntoView({ block: 'nearest' })
}
function prepare() {
  if (props.card.content.needsFigure && !data.send_figure && !data.figure_conditions.trim()) {
    note.value = '母题含图，请勾选参考母题图，或在「自定义」里填写图形条件。'
    if (figureOptions.value) figureOptions.value.open = true
    revealOptions()
    return
  }
  emit('prepare', { ...data, figure_instruction: data.figure_mode === 'off' ? '' : data.figure_instruction }, repair.value)
}
const selected = computed(() => types.filter(t => data.type_mix[t]))
const total = computed(() => selected.value.reduce((n, k) => n + (data.type_mix[k] ?? 0), 0))
const levels = ['基础', '中等', '提高']
const level = computed(() => levels[Math.max(0, Math.min(2, levels.indexOf(props.card.content.level) + data.shift))])
const labels = computed(() => data.modifiers.map(id => props.directions.find(m => m.id === id)?.label).join(' + '))
function toggle(kind: Form) {
  if (data.type_mix[kind]) {
    if (selected.value.length > 1) delete data.type_mix[kind]
    return
  }
  if (total.value >= 5) {
    const donor = [...selected.value].sort((a,b) => data.type_mix[b]! - data.type_mix[a]!)[0]
    if (!donor || data.type_mix[donor]! < 2) return
    data.type_mix[donor]!--
  }
  data.type_mix[kind] = 1
}
function blocked(m: Modifier) {
  return m.disallowedShifts?.includes(data.shift) || data.modifiers.some(id => m.conflictsWith.includes(id))
}
function shift(n: number) {
  data.shift = n
  const removed = props.directions.filter(m => m.disallowedShifts?.includes(n) && data.modifiers.includes(m.id))
  data.modifiers = data.modifiers.filter(id => !removed.some(m => m.id === id))
  note.value = removed.length ? '已移除不兼容方向 · ' + removed.map(m => m.label).join('、') : ''
  if (n && level.value === props.card.content.level) note.value += ' 已达边界，保留原档并调整推理要求'
}
function modifier(m: Modifier) {
  const active = data.modifiers.includes(m.id)
  note.value = !active && blocked(m) ? '已替换冲突的选项' : ''
  data.modifiers = data.modifiers.filter(id => id !== m.id && !m.conflictsWith.includes(id))
  if (!active) {
    if (m.disallowedShifts?.includes(data.shift)) data.shift = 0
    data.modifiers.push(m.id)
  }
}
</script>

<template>
  <div class="gen-builder">
    <header><Sparkles :size="18" /><strong>继续出题</strong><small>新增子题，本题不变</small><button aria-label="关闭出题面板" @click="emit('close')"><X :size="17" /></button></header>
    <div class="body">
      <div v-if="card.targets.length" class="learning">
        <label for="gen-target">本班错因</label>
        <AppSelect id="gen-target" v-model="target" clearable placeholder="选择错因（可选）"
          aria-label="选择训练错因" :options="card.targets.map(t=>({label:t.label+' · '+t.count+' 人',value:t.id}))" />
        <p v-if="focus?.target_step">失分步骤　{{ focus.target_step }}</p>
        <p v-if="focus?.correct_requirement">判定依据　{{ focus.correct_requirement }}</p>
      </div>
      <div v-if="custom" class="custom">
        <strong>当前母题 · 数学 · {{ card.content.type }}</strong>
        <p>{{ card.content.stem }}</p>
        <label>学段或年级<input v-model="data.grade" maxlength="20" /></label>
        <label>教学目标 <small>{{ data.goal.length }} / 200</small>
          <textarea v-model="data.goal" maxlength="200" placeholder="例如，配方后保持等式成立" />
        </label>
        <label>额外要求 <small>{{ data.extra.length }} / 300</small>
          <textarea v-model="data.extra" maxlength="300" placeholder="例如，要求写出分步推导过程" />
        </label>
        <label>图形条件 <small>{{ data.figure_conditions.length }} / 800</small>
          <textarea v-model="data.figure_conditions" maxlength="800" placeholder="仅填写已确认的几何关系与数据" />
        </label>
        <label><input v-model="repair" type="checkbox" /> 结构或绘图校验失败时，每题和每张图各允许修复一次</label>
        <p>题型、题数与难度以组合面板为准。输入内容不得包含学生姓名、学号等个人资料。</p>
      </div>
      <template v-else>
        <div class="caption">题型与数量 <small>先选题型，再定题数</small>
          <button @click="data.type_mix = { [card.content.type]: 2 }">恢复原题型</button>
        </div>
        <div class="segments">
          <button v-for="kind in types" :key="kind" :aria-pressed="!!data.type_mix[kind]" @click="toggle(kind)">
            <Check v-if="data.type_mix[kind]" :size="14" />{{ kind }}
          </button>
        </div>
        <div v-if="selected.length === 1" class="segments">
          <button v-for="n in 5" :key="n" :aria-pressed="total === n" @click="data.type_mix = { [selected[0]!]: n }">{{ n }} 道</button>
        </div>
        <div v-else class="quota">
          <div>各题型数量 <span>共 {{ total }} / 5 题</span></div>
          <div v-for="t in selected" :key="t"><b>{{ t }}</b>
            <button :aria-label="'减少'+t" :disabled="data.type_mix[t] === 1" @click="data.type_mix[t]!--"><Minus :size="13" /></button>
            {{ data.type_mix[t] }}
            <button :aria-label="'增加'+t" :disabled="total >= 5" @click="data.type_mix[t]!++"><Plus :size="13" /></button>
          </div>
        </div>
        <div class="caption">难度调整 <span>当前 {{ level }}</span></div>
        <div class="segments"><button v-for="(label,i) in ['降低一档','保持同档','提高一档']" :key="label"
          :aria-pressed="data.shift === i-1" @click="shift(i-1)">{{ label }}</button></div>
        <div class="caption">变式方向 <small>可多选</small><button @click="data.modifiers = []; note = ''">清空（{{ data.modifiers.length }}）</button></div>
        <div class="directions">
          <button v-for="m in directions" :key="m.id" :class="{ incompatible: blocked(m) }"
            :aria-pressed="data.modifiers.includes(m.id)" @click="modifier(m)">
            <span v-if="blocked(m)">互斥</span><Check v-if="data.modifiers.includes(m.id)" :size="15" />
            <b>{{ m.label }}</b><small>{{ m.hint }}</small>
          </button>
        </div>
      </template>
      <details ref="figureOptions" class="gen-fig-options" @toggle="revealOptions">
        <summary>
          <ChevronRight :size="15" aria-hidden="true" />数学配图
          <small>{{ figureModes[data.figure_mode] }}</small>
        </summary>
        <div class="segments" role="group" aria-label="配图方式">
          <button v-for="(label,key) in figureModes" :key="key" :aria-pressed="data.figure_mode===key"
            @click="data.figure_mode=key">{{ label }}</button>
        </div>
        <label v-if="card.content.needsFigure || card.content.figures?.stem"><input v-model="data.send_figure" type="checkbox" /> 参考母题图，发送前预览</label>
        <template v-if="data.figure_mode!=='off'">
          <textarea v-model="data.figure_instruction" rows="2" maxlength="300" aria-label="补充绘图要求"
            placeholder="补充绘图要求（选填），例如用虚线标出对称轴" />
          <small>{{ data.figure_mode==='auto'?'按题意为题干和解析配图':'题干和解析各配一张图' }}，每张图另用 1 次请求。</small>
        </template>
      </details>
    </div>
    <footer>
      <div><b>方案</b><span>{{ selected.map(t => data.type_mix[t] + ' ' + t).join(' · ') }} · {{ labels || (data.shift ? '调整难度' : '同类变式') }}</span></div>
      <small v-if="note">{{ note }}</small>
      <AppButton @click="custom = !custom">{{ custom ? '返回组合' : '自定义…' }}</AppButton>
      <AppButton block variant="primary" :disabled="busy || !model || !data.grade.trim()" @click="prepare">
        <template #leading><Sparkles :size="16" /></template>生成 {{ total }} 道子题
      </AppButton>
      <small>{{ model ? '下一步核对题设、配图要求和请求上限。' : '尚未启用命题模型，当前可以整理白板。' }}</small>
    </footer>
  </div>
</template>

<style scoped>
.gen-builder{display:flex;flex-direction:column;min-height:0;font-size:13px}
.gen-builder header,.gen-builder footer{flex-shrink:0}
header,.caption,.segments,.quota>div,footer>div{display:flex;align-items:center;gap:6px}
header{padding:12px 14px;border-bottom:1px solid var(--line);font-size:16px}
header>svg,.caption button,.caption span{color:var(--accent)}
header button,.caption button,.caption span,.quota span{margin-left:auto;font-size:12px;font-weight:400}
.body{padding:0 13px 10px;overflow:auto;overscroll-behavior:contain}
.learning{display:grid;gap:6px;margin-top:10px;padding:10px;background:var(--color-bg-subtle);border-radius:8px}
.learning label{font-weight:600}
.learning p{color:var(--color-text-secondary);font-size:12px;overflow-wrap:anywhere}
.caption{margin:13px 0 6px;font-weight:650}
.caption span{background:var(--tint);border-radius:10px;padding:2px 9px}
small{font-weight:400;color:var(--muted);font-size:12px}
.segments,.quota{background:#f2f4fa;border-radius:9px;padding:3px;gap:2px;margin-bottom:6px}
.segments button{flex:1;display:flex;align-items:center;justify-content:center;padding:6px 0;color:var(--muted)}
.segments [aria-pressed=true]{background:white;box-shadow:0 1px 4px #24335624;color:var(--accent);border-radius:6px;font-weight:650}
.quota,.directions{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:5px}
.quota{padding:8px}
.quota>div:first-child{grid-column:span 2;font-size:12px;color:var(--muted)}
.quota>div:not(:first-child){background:white;border:1px solid var(--line);padding:3px 6px;border-radius:6px}
.quota b{margin-right:auto}
.quota button{padding:4px 6px}
.directions button{display:block;padding:7px 9px;border:1px solid #ccd4e9;border-radius:8px;text-align:left}
.directions b{white-space:nowrap}
.directions small{display:block;margin-top:3px;line-height:1.3}
.directions [aria-pressed=true]{background:var(--tint);border-color:var(--accent);color:var(--accent)}
.directions span,.directions svg{float:right}
.incompatible{border-style:dashed!important;color:#747e96;background:#f8f9fc}
.incompatible span{color:#945200;background:#fff0cc;border-radius:8px;font-size:11px;padding-inline:6px}
footer{border-top:1px solid var(--line);padding:10px 13px;display:grid;grid-template-columns:auto 1fr;gap:8px}
footer>div,footer small{grid-column:span 2}
footer>div{background:#f5f6fb;padding:7px 9px;border-radius:7px;font-size:12px}
footer b{white-space:nowrap}
footer :deep(.t-button){width:100%}
.gen-fig-options{margin-top:10px;border-top:1px solid var(--line);padding-top:10px}
.gen-fig-options summary{display:flex;align-items:center;gap:5px;list-style:none;cursor:pointer;font-weight:600;padding:4px 0}
.gen-fig-options summary svg,.gen-fig-options summary small{color:var(--accent)}
.gen-fig-options summary small{margin-left:auto}
.gen-fig-options[open] summary svg{transform:rotate(90deg)}
.gen-fig-options .segments{margin-top:6px}
.gen-fig-options textarea{display:block;margin:8px 0 4px}
.gen-fig-options label{display:block;margin:8px 0}
.custom{display:grid;gap:12px;padding:12px 0}
.custom p{font-size:12px;color:var(--muted);max-height:90px;overflow:auto}
@media(max-height:790px){
  .gen-builder header{padding:8px 13px}
  .caption{margin:6px 0 4px}
  .segments button{padding:4px 0}
  .directions button{padding:4px 7px}
  .directions small{font-size:11px;margin-top:1px}
  .quota{padding:5px}
  footer{padding:7px 13px;gap:5px}
  footer>div{padding:4px 7px}
}
</style>
