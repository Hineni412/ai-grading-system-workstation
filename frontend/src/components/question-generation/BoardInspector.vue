<script setup lang="ts">
import { ref, watch } from 'vue'
import { X } from '@lucide/vue'
import AppButton from '../design-system/AppButton.vue'
import { figureModes, figureNames, type FigureTarget } from '../../api/question-generation'
import type { BoardCard, BoardRun, Content, History, Plan } from '../../api/question-generation'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import GenerationTraining from '../question-bank/GenerationTraining.vue'
const edit = defineModel<Content>('edit')
const props = defineProps<{pane:string; active?:BoardCard; preview?:Plan; history?:History; busy:boolean; phase:string; runs:BoardRun[]}>()
const drawing = ref<FigureTarget>('stem')
const instruction = ref('')
watch(() => [props.pane,props.active?.id], () => {
  drawing.value = props.active?.content.figureErrors?.explanation && !props.active.content.figureErrors.stem ? 'explanation' : 'stem'
  instruction.value = ''
},{immediate:true})
const emit = defineEmits<{draw:[key:FigureTarget,text:string]; close:[]; send:[]; revise:[]; publish:[basket:boolean]; decide:[action:string]; locate:[id:string]; restore:[content:Content]; cancel:[id:string]; receive:[id:string]}>()
const titles: Record<string,string> = {figure:'数学配图',edit:'修订题目',confirm:'发送前确认',review:'复核与标注',history:'题目链与来源',remove:'移出白板',runs:'最近的生题任务'}
const labels: Record<string,string> = {done:'已完成',partial:'部分成功',failed:'未完成',cancelled:'已取消',unknown:'结果未知，请先对账',queued:'排队中',running:'处理中'}
</script>

<template>
  <aside class="gen-panel gen-right gen-inspector">
    <header>{{ titles[pane] }}<button aria-label="关闭" @click="emit('close')"><X :size="17" /></button></header>
    <section v-if="pane==='confirm' && preview">
      <h3>{{ phase==='figure'?'绘制'+preview.slots[0]:phase==='check'?'复核答案并做 AI 标注':'生成 '+preview.slots.length+' 道子题' }}</h3>
      <strong>命题模型 · {{ preview.models.question_generation }}</strong>
      <p>最多 {{ preview.limit }} 次请求 · {{ preview.image?'包含一张题图':'不附图' }}</p>
      <p v-if="phase==='check'">命题模型只看题面独立求解。系统比对答案，通过后由通用模型 {{ preview.models.general }} 标注并关联知识点。</p>
      <p v-else-if="phase==='figure'">新图通过本地校验后，保存为题卡新版本。原图可在题目链查看。</p>
      <template v-else>
        <p v-if="preview.figure_plan">
          <template v-if="preview.figure_plan.stem_figure===preview.figure_plan.explanation_figure">数学配图 · {{ figureModes[preview.figure_plan.stem_figure] }}</template>
          <template v-else>题干图 · {{ figureModes[preview.figure_plan.stem_figure] }}　解析图 · {{ figureModes[preview.figure_plan.explanation_figure] }}</template>
          <template v-if="preview.figure_plan.figure_instruction"><br />{{ preview.figure_plan.figure_instruction }}</template>
        </p>
        <p>{{ preview.slots.join(' · ') }}</p>
        <h4>教学目标</h4><p>{{ preview.goal || '沿用母题考点' }}</p>
        <p v-if="preview.learning?.target_step">失分步骤 · {{ preview.learning.target_step }}</p>
        <p v-if="preview.learning?.correct_requirement">判定依据 · {{ preview.learning.correct_requirement }}</p>
        <h4>出题偏好</h4><p>{{ preview.preferences }}</p>
      </template>
      <img v-if="preview.image" :src="preview.image" alt="将附带的源题图" />
      <details>
        <summary>查看完整提示词 · 第 1 题</summary>
        <p v-if="preview.slots.length > 1">每题单独发送，后续请求按题型调整，并补入已生成的题干去重。</p>
        <strong>系统消息</strong><pre>{{ preview.system }}</pre>
        <strong>用户消息</strong><pre>{{ preview.preview }}</pre>
      </details>
      <p>请确认材料没有个人信息。没有明确报价时费用未知。</p>
      <AppButton :disabled="busy" variant="primary" block @click="emit('send')">确认发送</AppButton>
    </section>
    <section v-else-if="pane==='figure' && active" class="gen-figure-detail">
      <div class="gen-figure-tabs">
        <button v-for="(name,key) in figureNames" :key="key" :aria-pressed="key===drawing"
          @click="drawing=key; instruction=''">{{ name }}</button>
      </div>
      <p>{{ drawing==='stem' ? '学生可见，仅画已知条件。验题会附上这张图。' : '仅在答案中显示，可添加辅助线与关键推导。' }}</p>
      <template v-for="(item,key) in active.content.figures" :key="key">
        <template v-if="key===drawing && item">
          <img :src="'/api/question-generation/figures/'+item.sha" :alt="figureNames[key]+'预览'" />
          <p>{{ item.summary }}</p>
          <p v-for="note in [...item.issues,...item.assumptions]" :key="note" class="gen-alert">{{ note }}</p>
          <details><summary>查看绘图描述</summary><pre>{{ JSON.stringify(item.spec,null,2) }}</pre></details>
        </template>
      </template>
      <p v-if="!active.content.figures?.[drawing]">{{ active.content.figureErrors?.[drawing] || '本版暂未配图' }}</p>
      <template v-if="!active.question_id">
        <label>绘图要求<textarea v-model="instruction" rows="3" maxlength="300" placeholder="例如，用虚线标出对称轴" /></label>
        <p v-if="drawing==='stem' && active.content.figures?.explanation">更换题干图后，需要重新核对解析图。</p>
        <AppButton variant="primary" :disabled="busy" @click="emit('draw',drawing,instruction)">
          {{ active.content.figures?.[drawing]?'调整':'生成' }}{{ figureNames[drawing] }}
        </AppButton>
      </template>
    </section>
    <section v-else-if="pane==='runs'">
      <p v-if="!runs.length">当前白板还没有生题记录。</p>
      <div v-for="run in runs" :key="run.id" class="gen-record">
        <strong>{{ run.adopt ? run.basket?'采用并入篮':'采用入库' : run.phase==='check'?'复核与标注':run.phase==='figure'?'数学配图':'数学命题' }} · {{ run.adopt && run.status==='partial'?'待处理':labels[run.status] }}</strong>
        <p>请求 {{ run.calls }} 次</p>
        <p v-for="u in run.usage" :key="u.role">
          {{ u.role === 'general' ? '通用' : u.role === 'question_generation' ? '命题' : '历史模型' }} · {{ u.model }} · {{ u.calls }} 次
          <template v-if="u.tokens"> · {{ u.tokens }} tokens</template>
          <template v-if="u.unreported"> · {{ u.unreported }} 次用量待核实</template>
        </p>
        <div v-for="item in run.items" :key="item.slot">
          {{ item.slot+1 }} · {{ item.kind }}
          <button v-if="item.card_id" @click="emit('locate',item.card_id)">定位题卡</button>
          <span v-if="item.error || !item.card_id">{{ item.error || '未接收' }}</span>
        </div>
        <AppButton v-if="['running','queued'].includes(run.status)" @click="emit('cancel',run.id)">停止后续请求</AppButton>
        <AppButton v-else-if="run.status !== 'done' && run.calls && run.items.some(i=>!i.card_id)" :disabled="busy" @click="emit('receive',run.id)">本地接收 · 0 次模型请求</AppButton>
      </div>
    </section>
    <section v-else-if="pane==='remove'">
      <p>移出后，已入库的题、子题和生成记录仍然保留。</p>
      <AppButton variant="danger" @click="emit('decide','remove')">确认移出</AppButton>
    </section>
    <section v-else-if="pane==='edit' && edit">
      <label>题干<textarea v-model="edit.stem" rows="4" /></label>
      <label v-for="opt in edit.options" :key="opt.label">{{ opt.label }}<input v-model="opt.text" /></label>
      <label>答案<textarea v-model="edit.answer" /></label>
      <label>解析与建议分值<textarea v-model="edit.explanation" rows="6" /></label>
      <label><input v-model="edit.needsFigure" type="checkbox" /> 需要题图</label>
      <template v-for="(label,key) in figureNames" :key="key">
        <div v-if="edit.figures?.[key]">
          <img :src="'/api/question-generation/figures/'+edit.figures[key].sha" :alt="label" />
          <AppButton @click="delete edit.figures[key]">移除{{ label }}</AppButton>
        </div>
      </template>
      <p v-if="edit.figures">更改题面后须重新绘制配图，更改答案或解析会移除原解析图。</p>
      <p v-if="Object.keys(edit.figureErrors || {}).length">保存将取消本次失败的配图要求，题面仍依赖题图时必须补图。</p>
      <p>解答题至少注明两处（n分）。修改将保存为新版本，需重新核对和分析。</p>
      <AppButton variant="primary" :disabled="busy" @click="emit('decide','edit')">保存新版本</AppButton>
    </section>
    <section v-else-if="pane==='review' && active">
      <h3>答案与解析 · v{{ active.version }}</h3>
      <QuestionHtmlBlock :text="active.content.answer" typeset-text />
      <QuestionHtmlBlock :text="active.content.explanation" typeset-text />
      <img v-if="active.content.figures?.explanation" :src="'/api/question-generation/figures/'+active.content.figures.explanation.sha" alt="解析图" />
      <template v-if="active.result">
        <strong>{{ active.result.passed?'复核通过':'有分歧，请修改后重新核验' }}</strong>
        <p>独立解答 · {{ active.result.verdict.blindAnswer }}</p>
        <p>{{ active.result.verdict.blindSteps }}</p>
        <p v-if="active.result.verdict.diagnosis">{{ active.result.verdict.diagnosis }}</p>
        <AppButton v-if="!active.result.passed" variant="primary" @click="emit('revise')">修订这一版</AppButton>
        <GenerationTraining v-if="active.result.training" :notes="active.result.training" />
        <template v-if="active.result.tags">
          <h4>实际考查 · 难度 {{ active.result.tags.difficulty }}</h4>
          <p>{{ active.result.tags.reason }}</p>
          <p>{{ [...active.result.tags.method_tags,...active.result.tags.thought_tags,...active.result.tags.ability_tags,...active.result.tags.math_model_tags,...active.result.tags.special_type_tags].join(' · ') }}</p>
          <h4>判定点 {{ active.result.pending?'· 待补知识关联':'' }}</h4>
          <div v-for="(part,i) in active.result.evidence?.parts" :key="i">
            <p v-for="(point,j) in part.evidence_points" :key="j">{{ j+1 }}. {{ point.target }} {{ point.fine_term_links.map(l => l.fine_term_name).join('、') }}</p>
          </div>
          <div v-if="active.reviewed && !active.question_id" class="gen-row">
            <AppButton :disabled="busy" @click="emit('publish',false)">入库</AppButton>
            <AppButton :disabled="busy" variant="primary" @click="emit('publish',true)">入库并加入组卷篮</AppButton>
          </div>
        </template>
      </template>
    </section>
    <section v-else-if="pane==='history' && history">
      <template v-if="history.origin">
        <h4>AI 变式 · 第 {{ history.origin.slot+1 }} 道</h4>
        <p>{{ history.origin.params.goal || '沿用母题目标' }}</p>
        <p v-if="history.origin.learning?.target_step">失分步骤 · {{ history.origin.learning.target_step }}</p>
        <p v-if="history.origin.learning?.correct_requirement">判定依据 · {{ history.origin.learning.correct_requirement }}</p>
        <p>{{ history.origin.model }} · {{ history.origin.created }}</p>
        <details><summary>命题参数与提示词版本</summary><pre>{{ history.origin.template }} · {{ history.origin.upstream.slice(0,8) }}{{ '\n' + JSON.stringify(history.origin.params,null,2) }}</pre></details>
      </template>
      <h4>同一母题下的分支</h4>
      <button v-for="n in history.tree" :key="n.id" class="gen-node" @click="emit('locate',n.id)">
        <b>{{ n.parent_id ? '从 '+n.parent_id.slice(0,5)+' v'+n.parent_version+' 派生 → ' : '根题 ' }}{{ n.id.slice(0,5) }} · {{ n.question_id?'#'+n.question_id:'未入库' }}</b>
        <QuestionHtmlBlock :text="n.preview" typeset-text />
      </button>
      <h4>内容版本</h4>
      <details v-for="v in history.versions" :key="v.version"><summary>v{{ v.version }}</summary>
        <template v-if="v.review?.models">
          <p>独立验题 · {{ v.review.models.question_generation }}</p>
          <p v-if="v.review.usage.some(u => u.role==='general')">题库标注 · {{ v.review.models.general }}</p>
          <small>{{ v.review.template }}</small>
        </template>
        <QuestionHtmlBlock :text="v.content.stem" typeset-text />
        <QuestionHtmlBlock :text="v.content.answer" typeset-text />
        <QuestionHtmlBlock :text="v.content.explanation" typeset-text />
        <template v-for="(item,key) in v.content.figures" :key="key">
          <div v-if="item">
            <b>{{ figureNames[key] }}</b> · {{ item.summary }} <small v-if="item.reference">参考已有配图</small>
            <p v-if="item.instruction">{{ item.instruction }}</p>
            <img :src="'/api/question-generation/figures/'+item.sha" :alt="figureNames[key]" loading="lazy" />
          </div>
        </template>
        <AppButton v-if="!active?.question_id && v.version!==active?.version" @click="emit('restore',{...v.content,restoreVersion:v.version})">恢复为新稿</AppButton>
      </details>
    </section>
  </aside>
</template>
