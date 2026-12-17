<script setup lang="ts">
import {computed} from 'vue'
import {MessageSquarePlus,ArrowRight,Plus,ChevronRight} from '@lucide/vue'
import MathText from '@/components/question-bank/QuestionHtmlBlock.vue'
import {displayFields,format,chunks,type Row} from './model'
import {same} from './model'
const {row}=defineProps<{row: Row}>()
import { useReview } from './review'
const s=useReview()
const marked=computed(()=>s.stage==='marked')
const item=computed(()=>marked.value?s.rowChanges.get(row.row_id):s.noteById.get(row.row_id))
const g=computed(()=>marked.value?s.rowChanges.get(row.row_id):null)
const selected=computed(()=>s.open&&(marked.value?(g.value&&g.value.id===s.currentItem?.id):s.selected===row.row_id))
const before=computed(()=>g.value?.before||[])
const last=computed(()=>before.value[before.value.length - 1]?.row_id===row.row_id)
const newScore=computed(()=>g.value?.after[before.value.findIndex(r=>r.row_id===row.row_id)]?.score)
const excluded=computed(()=>g.value&&!s.accepted.includes(g.value.id))
const structural=computed(()=>!excluded.value&&!!g.value?.structural)
const field=computed(()=>g.value&&!g.value.structural&&!g.value.message&&g.value.kind!=='分值'&&displayFields.find(([key])=>key!=='score'&&!same(row[key],g.value!.after[before.value.findIndex(r=>r.row_id===row.row_id)]?.[key])))
const changedText=computed(()=>field.value?chunks(g.value!.after[before.value.findIndex(r=>r.row_id===row.row_id)]?.[field.value[0]]).map(t=>format(t,(field.value||['score'])[0])).join('、'):'')
function activate(){
 if(marked.value){if(g.value)s.inspect(g.value)}
 else s.annotate(row.row_id)
}
</script>
<template>
  <button v-if="!marked||item" class="nbtn pin" :class="{filled:item,active:selected,excluded,structural}" :title="item?.text||'写批注'"
    :aria-label="(marked?'查看对照 ':'写批注 ')+row.question_id+' '+row.part_label+' '+row.step_id" @click="activate">
    <span v-if="item">{{item.no}}</span><MessageSquarePlus v-else :size="15"/>
  </button>
  <span v-if="marked&&!g&&s.manualIds.has(row.row_id)" class="kept-score" title="未单独批注，沿用手改分值">保留手改</span>
  <button v-if="g" class="nbtn score-diff" :class="{removed:structural,excluded}" @click="activate" :title="g.message||'查看对照'">
    <template v-if="g.message">待补充</template>
    <template v-else-if="g.matched">一致</template>
    <template v-else-if="g.structural">{{g.kind}}<ChevronRight :size="13"/></template>
    <template v-else-if="field&&row.score===newScore"><span>{{field[1]}}</span></template>
    <template v-else><ArrowRight :size="13"/><b>{{newScore}}</b></template>
  </button>
  <template v-if="g&&structural&&last">
    <button v-for="r in g.after" :key="r.row_id" class="nbtn inserted" :class="{excluded}" @click="activate">
      <Plus :size="15"/><b>{{r.step_id}}</b><span><MathText :text="r.core_goal" inline wrap typeset-text/></span>
      <span v-if="r.required_elements?.length" class="new-rule"><MathText :text="r.required_elements.join(' ')" inline wrap typeset-text/></span>
      <strong>{{r.score}} 分</strong>
    </button>
  </template>
  <button v-if="field&&!excluded" class="nbtn inserted rule-ins" @click="activate"><Plus :size="15"/><b>{{field[1]}}</b><span><MathText :text="changedText" inline wrap typeset-text/></span></button>
</template>
