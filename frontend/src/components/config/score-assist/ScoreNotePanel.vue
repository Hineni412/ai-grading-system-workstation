<script setup lang="ts">
import {computed,ref,watch,nextTick} from 'vue'
import {Sparkles,MessageSquarePlus,Trash2,Check,ChevronRight,ArrowRight,Send,Undo2,Info,MapPin,Columns2,PanelRightClose} from '@lucide/vue'
import MathText from '@/components/question-bank/QuestionHtmlBlock.vue'
import {titleFor,startText,summary} from './model'
import {sum,delta} from './model'
import { useReview } from './review'
const s=useReview()
const writing=computed(()=>s.stage==='notes')
const t=computed(()=>s.target)
const input=computed(()=>s.texts[s.selected]||'')
const safe=computed(()=>s.proposed.filter(g=>!g.conflict))
const all=computed(()=>safe.value.every(g=>s.accepted.includes(g.id)))
const conflict=computed(()=>s.proposed.some(g=>g.conflict))
const changed=computed(()=>s.total!==s.base)
const summaryText=computed(()=>!s.valid?'请先补全标红的分值。':conflict.value?'手改分值优先。单独勾选对应建议，可改用 AI 分值。':s.protectedCount?'已保留 '+s.protectedCount+' 处未单独批注的手动分值。':'只应用已勾选的建议，原版可随时对照。')
const list=ref<HTMLElement|null>(null)
watch(()=>s.here?.id,async ()=>{
  await nextTick()
  const holder=list.value, item=holder?.querySelector('.active')
  if(!item || !holder)return
  const a=holder.getBoundingClientRect(),b=item.getBoundingClientRect()
  if(b.top<a.top)holder.scrollTop+=b.top-a.top
  if(b.bottom>a.bottom)holder.scrollTop+=b.bottom-a.bottom
})
function setText(e:Event){s.write((e.target as HTMLTextAreaElement).value)}
function advance(e:KeyboardEvent){
 if(!e.isComposing&&!e.shiftKey){e.preventDefault();(e.currentTarget as HTMLTextAreaElement).blur()}
}
</script>
<template>
<aside class="journal" :class="{writing}" :aria-label="writing?'逐题批注':'修改清单'">
  <header class="journal-head">
    <Sparkles :size="17"/><h3>{{writing?'AI 修改':'AI 修改建议'}}</h3><span>{{writing?'逐题批注':'逐项核对'}}</span>
    <button class="nbtn small" aria-label="收起 AI 修改" @click="s.open=false"><PanelRightClose :size="16"/></button>
  </header>
  <p v-if="s.error" role="alert" class="score-error">{{s.error}}</p>
  <template v-if="writing">
    <div class="compose">
      <div class="spot"><MapPin :size="14"/><strong>{{t.label}}</strong><span>{{sum(t.rows)}} 分</span>
        <button class="nbtn text" v-if="!t.group&&t.parent!.rows.length>1" @click="s.annotate(t.parent!.id)">改为{{t.objective?'整组':'整问'}}批注</button>
      </div>
      <div class="excerpt" :title="titleFor(t)"><template v-if="!t.group&&t.objective">标准答案　</template><MathText :text="titleFor(t)" inline typeset-text/></div>
      <textarea :ref="s.storeEditor" class="app-input" :value="input" :placeholder="startText(t)" :aria-label="t.label+' 修改意见'" @input="setText" @keydown.enter="advance" maxlength="1500" :disabled="s.busy" rows="2"/>
      <div class="compose-meta"><span v-if="s.here"><Check :size="14"/>已记入清单</span><span v-else>输入即记录</span>点下一处，继续写批注</div>
    </div>
    <div class="notes-title">
      <b>待发送</b><span>{{s.notes.length}} 条</span>
      <button v-if="s.lastClear" class="nbtn text" @click="s.recover"><Undo2 :size="13"/>撤销移除</button>
      <button v-else-if="s.notes.length" class="nbtn text" @click="s.remove()">清空</button>
    </div>
    <div class="note-list" ref="list">
      <div v-for="n in s.notes" :key="n.id" class="note-entry" :class="{active:n.id===s.selected}">
        <button class="nbtn jump-note" :title="n.text" @click="s.annotate(n.id,true,true)">
          <i class="index">{{n.no}}</i><strong>{{n.target.label}}</strong><span>{{n.text}}</span>
        </button>
        <button class="nbtn small trash" :aria-label="'移除 '+n.target.label+' 批注'" @click="s.remove(n.id)"><Trash2 :size="14"/></button>
      </div>
      <div class="quiet" v-if="!s.notes.length"><MessageSquarePlus :size="23"/><b>分值可以直接改</b><span>需要 AI 帮忙时，点题号或步骤写批注。</span></div>
    </div>
    <footer class="note-actions">
      <button class="nbtn primary" :disabled="!s.notes.length||!s.valid||s.busy||s.unavailable" @click="s.send()"><Send :size="15"/>{{s.busy?'正在处理…':'统一发给 AI'}}{{s.notes.length?' · '+s.notes.length+' 条':''}}</button>
      <small v-if="!s.valid">请先补全标红的分值。</small>
      <small v-else-if="s.protectedCount">只发送批注项 · {{s.protectedCount}} 处手改未批注，不发送</small>
      <small v-else>发送前确认费用，返回后逐条核对</small>
    </footer>
  </template>
  <template v-else>
    <div class="receipt">
      <div class="forecast"><b>预计总分</b><span>{{s.base}}</span><ArrowRight :size="15"/><strong>{{s.total}} 分</strong><em :class="{off:changed}">{{changed?delta(+(s.total-s.base).toFixed(2))+' 分':'总分不变'}}</em></div>
      <div class="caption"><span>共 {{s.results.length}} 条建议</span><span>已选 {{s.chosen.length}} 条</span><button v-if="safe.length" class="nbtn text" @click="s.setAll(!all)">{{all?'取消全选':conflict?'全选无冲突项':'全选'}}</button></div>
    </div>
    <div class="change-list">
      <div v-for="g in s.results" :key="g.id" class="change-entry" :class="{active:s.currentItem?.id===g.id,skip:!s.accepted.includes(g.id)}">
        <Check v-if="g.matched" :size="15"/>
        <input v-else-if="!g.message" type="checkbox" :aria-label="'采用 '+g.target.label" :checked="s.accepted.includes(g.id)" @change="s.choose(g)">
        <Info v-else :size="15" class="warning"/>
        <button class="nbtn to-change" :title="g.text" @click="s.jump(g)">
          <b>{{g.no}}　{{g.target.label}}</b><span class="pill" :class="{attention:g.message||(g.conflict&&!s.accepted.includes(g.id))}">{{g.message?'待补充':g.matched?'已一致':g.conflict?(s.accepted.includes(g.id)?'采用 AI':'保留手改'):s.accepted.includes(g.id)?g.kind:'保留原版'}}</span>
          <span class="short" v-if="g.conflict">手动 {{g.old}} 分 · AI {{g.structural?g.kind+'为 ':''}}{{g.after.map(r=>r.score).join(' + ')}} 分</span>
          <span class="short" v-else>{{g.message||((g.matched||s.accepted.includes(g.id))?summary(g):'保留 '+g.old+' 分 · 未采用')}}</span>
        </button>
        <button class="nbtn small detail-link" :aria-label="'对照 '+g.target.label" title="详细对照" @click="s.inspect(g)"><Columns2 :size="16"/></button>
      </div>
    </div>
    <footer class="note-actions review-actions">
      <button class="nbtn alt" @click="s.inspect(s.currentItem)"><Columns2 :size="15"/>详细对照 <ChevronRight :size="14"/></button>
      <small>{{summaryText}}</small><small v-if="s.needsBank" class="warning">保存时会同步修改题库判定点。</small>
      <div class="apply-row"><button class="nbtn back" @click="s.revise(s.currentItem)">改批注</button><button class="nbtn primary" :disabled="!s.chosen.length||!s.valid||s.unavailable" @click="s.apply">应用到草稿 · {{s.chosen.length}} 项</button></div>
    </footer>
  </template>
</aside>
</template>
