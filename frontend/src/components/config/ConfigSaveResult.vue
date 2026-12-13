<script setup lang="ts">
import AppButton from '../design-system/AppButton.vue'
import { ref, watch } from 'vue'
import type { ConfigEditorIssue } from '../../api/config-workspace'
import type { ConfigSaveStatus } from '../../stores/config-workspace'

const props = withDefaults(defineProps<{
  status?: ConfigSaveStatus
  templateNotice?: string
  bankSaved?: boolean
  receiptMissing?: boolean
  failureReason?: string
  reloading?: boolean
  reloadError?: boolean
  issues?: ConfigEditorIssue[]
}>(), {
  status: 'idle',
  templateNotice: '',
  bankSaved: false,
  receiptMissing: false,
  failureReason: '',
  reloading: false,
  reloadError: false,
  issues: () => [],
})

const emit = defineEmits<{ reload: []; check: []; continue: []; close: [] }>()
const confirmingReload = ref(false)

watch(() => props.status, () => { confirmingReload.value = false })
</script>

<template>
  <div v-if="status === 'success'" class="config-save-result config-save-result--success app-notice" role="status">
    <strong>评分依据已保存。</strong>
    <span v-if="templateNotice">{{ templateNotice }}</span>
  </div>
  <div v-else-if="status === 'unchanged'" class="config-save-result app-notice" role="status">
    评分依据无需更新。
  </div>
  <div v-else-if="status === 'failure'" class="config-save-result config-save-result--failure app-notice" role="alert">
    <strong>本次修改未保存。</strong>
    <span v-if="bankSaved">题库判定资料已保存。本场评分依据尚未保存。</span>
    <span>本地修改已保留，可以修正问题后再次保存。</span>
    <span v-if="failureReason">{{ failureReason }}</span>
    <ul v-if="issues.length" class="config-save-result__issues">
      <li v-for="(issue, index) in issues" :key="index">{{ issue.message }}</li>
    </ul>
  </div>
  <div v-else-if="status === 'conflict' || status === 'newer_revision'" class="config-save-result config-save-result--conflict app-notice" role="alert">
    <strong>{{ status === 'newer_revision' ? '系统已有较新版本，本次保存结果尚未核对。' : '系统已有较新版本，本地修改尚未保存。' }}</strong>
    <span v-if="bankSaved">原操作的题库判定资料已保存。</span>
    <span v-if="!confirmingReload">可以继续核对本地修改，或重新加载服务器版本。</span>
    <span v-else>重新加载后，本地修改将被丢弃，且不会自动合并。</span>
    <span v-if="reloadError">最新版本暂时无法读取。草稿已保留。</span>
    <AppButton v-if="status === 'newer_revision' && !confirmingReload" name="核对本次保存" variant="secondary" @click="emit('check')">核对本次保存</AppButton>
    <AppButton v-if="!confirmingReload" type="button" name="重新加载最新版本" variant="secondary" @click="confirmingReload = true">重新加载最新版本</AppButton>
    <template v-else>
      <AppButton type="button" :disabled="reloading" @click="confirmingReload = false">保留本地修改</AppButton>
      <AppButton type="button" name="确认丢弃并重新加载" variant="danger" :loading="reloading" loading-label="正在读取最新版本" @click="emit('reload')">确认丢弃并重新加载</AppButton>
    </template>
  </div>
  <div v-else-if="status === 'unknown' || status === 'same_revision' || status === 'checking'" class="config-save-result config-save-result--conflict app-notice" role="status">
    <strong>{{ status === 'checking' ? '正在核对本次保存…' : '尚未核对到本次保存结果。' }}</strong>
    <span v-if="receiptMissing">系统尚未找到原保存记录。可以再次核对，或退出本次核对并查看当前版本。</span>
    <span v-else>可以在本页再次核对。</span>
    <AppButton name="核对本次保存" variant="secondary" :loading="status === 'checking'" @click="emit('check')">核对本次保存</AppButton>
    <AppButton v-if="status === 'same_revision'" name="继续本次保存" variant="primary" @click="emit('continue')">继续本次保存</AppButton>
    <AppButton v-if="receiptMissing" name="退出本次核对" variant="ghost" @click="emit('close')">退出本次核对</AppButton>
  </div>
  <div v-else-if="status === 'bank_saved'" class="config-save-result config-save-result--conflict app-notice" role="status">
    <strong>题库判定资料已保存。本场评分依据待保存。</strong>
    <span v-if="failureReason">{{ failureReason }}</span>
    <AppButton name="继续保存本场评分依据" variant="primary" @click="emit('continue')">继续保存本场评分依据</AppButton>
  </div>
</template>
