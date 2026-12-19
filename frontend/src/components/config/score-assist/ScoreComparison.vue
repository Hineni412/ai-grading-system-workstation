<script setup lang="ts">
import {computed,ref,watch,nextTick,onMounted} from 'vue'
import {Columns2,X,ArrowRight,ChevronLeft,ChevronRight,Check,Minus,Plus,MessageSquareText,Info,ChevronDown} from '@lucide/vue'
import MathText from '@/components/question-bank/QuestionHtmlBlock.vue'
import {displayFields,format,chunks,has,summary,type Field,type Row} from './model'
import {same} from './model'
import { useReview } from './review'
const s=useReview(), g=computed(()=>s.currentItem),body=ref<HTMLElement>(),exit=ref<HTMLButtonElement>(),dialog=ref<HTMLDialogElement>()
const isOn=computed(()=>s.accepted.includes(g.value.id))
const showAll=ref(false)
const source=computed(()=>g.value.before)
const output=computed(()=>g.value.after)
const sides=computed(()=>[source.value,output.value])
const changed=computed(()=>displayFields.filter(([key])=>!same(source.value.map(r=>r[key]).filter(has),output.value.map(r=>r[key]).filter(has))
  &&(key==='score'||key==='core_goal'||key==='required_elements'||!same(list(0,key),list(1,key)))))
const unchanged=computed(()=>displayFields.filter(f=>!changed.value.includes(f)&&source.value.some(r=>has(r[f[0]]))))
function list(i:number,k:Field){return [...new Set(sides.value[i]!.flatMap(r=>chunks(r[k])).filter(has))]}
function label(r:Row){return g.value.target.objective?r.question_id:r.step_id}
function different(side:number,key:Field,val:unknown){
  if(key==='score')return true
  return !list(1-side,key).includes(val)
}
function move(offset:number){
  const total=s.results.length
  s.jump(s.results[(s.current+offset+total)%total],false)
}
onMounted(()=>{ dialog.value?.showModal();exit.value?.focus({preventScroll:true}) })
watch(()=>s.current,async()=>{await nextTick();if(body.value)body.value.scrollTop=0})
</script>
<template>
<dialog class="compare-mask" ref="dialog" @cancel.prevent="s.backToPaper" @click.self="s.backToPaper" aria-label="原版与 AI 建议详细对照">
  <section class="compare-window" >
    <header class="compare-title"><Columns2 :size="18"/><h2>详细对照</h2><span>{{s.current+1}} / {{s.results.length}}</span>
      <button class="nbtn small" ref="exit" aria-label="返回原表" @click="s.backToPaper"><X :size="18"/></button>
    </header>
    <div class="check-main">
      <nav aria-label="逐条对照">
        <div>本轮修改 <span>{{s.chosen.length}} 项已选</span></div>
        <button class="nbtn check-item app-choice-mark" v-for="item in s.results" :key="item.id" :aria-current="item.id===g.id?'true':undefined" @click="s.jump(item,false)">
          <i class="index">{{item.no}}</i><b>{{item.target.label}}</b><Check v-if="s.accepted.includes(item.id)" :size="15"/><Minus v-else :size="15"/>
          <span>{{item.message?'待补充':item.matched||s.accepted.includes(item.id)?summary(item):item.conflict?'保留手改':'保留原版'}}</span>
        </button>
      </nav>
      <div class="document-diff">
        <div class="request-line"><div><strong>{{g.target.label}}</strong><span class="pill">{{g.kind}}</span>
          <span v-if="!g.message" class="unit-total">{{g.target.group&&g.target.objective?'本组':'本处'}} {{g.old}} 分 <ArrowRight :size="13"/> {{g.now}} 分</span></div>
          <p><MessageSquareText :size="15"/><span>{{g.text}}</span></p>
        </div>
        <div class="compare-cols" v-if="!g.message"><span>核对项</span><b>{{g.manual||g.conflict?'当前版本（含手动改分）':'原版'}}</b><b>AI 建议</b></div>
        <div class="revision-scroll" ref="body">
          <div class="need-input" v-if="g.message"><Info :size="18"/><p>{{g.message}}</p>
            <button class="nbtn alt" @click="s.revise(g)">返回批注补充</button>
          </div>
          <div class="need-input" v-else-if="g.matched"><Check :size="16"/>已与当前版本一致，无需重复应用。</div>
          <template v-else>
            <div class="diff-field" v-for="[key,name] in changed" :key="key">
              <strong>{{name}}</strong>
              <div v-for="(data,i) in sides" :key="i" class="diff-cell" :class="i?'suggested':'source'">
                <template v-for="r in data" :key="r.row_id">
                  <div class="version-line" v-if="has(r[key])">
                    <span v-if="g.structural||data.length>1" class="step-number">{{label(r)}}</span>
                    <div class="segments">
                      <div v-for="(v,n) in chunks(r[key])" :key="n" :class="{tinted:different(i,key,v),numeric:key==='score'}">
                        <component v-if="key!=='score'&&different(i,key,v)" :is="i?Plus:Minus" :size="13"/>
                        <MathText :text="format(v,key)" inline wrap typeset-text/>
                      </div>
                    </div>
                  </div>
                </template>
                <span v-if="!data.some(r=>has(r[key]))" class="blank">未设置</span>
              </div>
            </div>
            <button v-if="unchanged.length" class="nbtn unchanged" :aria-expanded="showAll" @click="showAll=!showAll"><ChevronDown :size="14"/>{{showAll?'收起':'展开'}}未变字段（{{unchanged.length}}）<span>{{unchanged.slice(0,4).map(([,name])=>name).join('、')}}{{unchanged.length>4?'等':''}}</span></button>
            <template v-if="showAll">
              <div class="same-line" v-for="[key,name] in unchanged" :key="key"><b>{{name}}</b><div>
                <div v-for="(v,i) of list(0,key)" :key="i"><MathText :text="format(v,key)" inline wrap typeset-text/></div>
              </div></div>
            </template>
          </template>
        </div>
        <div class="decision">
          <button class="nbtn text" @click="move(-1)" :disabled="s.results.length<2"><ChevronLeft :size="15"/>上一处</button>
          <button class="nbtn text" @click="move(1)" :disabled="s.results.length<2">下一处<ChevronRight :size="15"/></button>
          <div v-if="!g.message&&!g.matched"><button class="nbtn keep" :aria-pressed="!isOn" @click="isOn&&s.choose(g)"><Check v-if="!isOn" :size="14"/>{{g.conflict?'保留手改':'保留原版'}}</button>
            <button class="nbtn accept" :aria-pressed="isOn" @click="!isOn&&s.choose(g)"><Check v-if="isOn" :size="14"/>{{g.conflict?'采用 AI 建议':'采用建议'}}</button></div>
        </div>
      </div>
    </div>
    <footer class="compare-foot">
      <span v-if="s.needsBank" class="warning">保存时将同步题库判定点</span><span>预计总分</span><b>{{s.base}}</b><ArrowRight :size="14"/><strong>{{s.total}} 分</strong>
      <span :class="s.total===s.base?'balanced':'warning'">{{s.total===s.base?'总分不变':'与当前总分相差 '+Math.abs(+(s.total-s.base).toFixed(2))+' 分'}}</span>
      <button class="nbtn back" @click="s.backToPaper">回到原表</button>
      <button class="nbtn primary" :disabled="!s.chosen.length||!s.valid||s.unavailable" @click="s.apply">应用到草稿 · {{s.chosen.length}} 项</button>
    </footer>
  </section>
</dialog>
</template>
