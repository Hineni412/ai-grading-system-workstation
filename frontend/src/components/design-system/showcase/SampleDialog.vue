<script setup lang="ts">
import { ref } from 'vue'
import { Option as TOption } from 'tdesign-vue-next'
import AppDialog from '../AppDialog.vue'
import AppButton from '../AppButton.vue'
import AppSelect from '../AppSelect.vue'
import { vSelectInput } from '../../../lib/utils'

defineProps<{ danger?: boolean }>()
const open = defineModel<boolean>('open', { required: true })
const emit = defineEmits<{ confirm: [string] }>()
const scope = ref('当前学生')
</script>

<template>
  <AppDialog v-model:open="open" :title="danger ? '删除示例草稿？' : '确认暂存评分修改？'"
    description="仅演示操作反馈，不会写入考试数据。">
    <p v-if="danger">删除后可通过「重置示例」恢复。</p>
    <label v-else class="yz-fieldsingle">暂存范围
      <AppSelect v-model="scope" v-select-input aria-label="暂存范围">
        <TOption v-for="item in ['当前学生', '当前班级']" :key="item" :value="item" :label="item" />
      </AppSelect>
    </label>
    <template #footer>
      <AppButton @click="open = false">取消</AppButton>
      <AppButton :variant="danger ? 'danger' : 'primary'" @click="emit('confirm', scope); open = false">
        {{ danger ? '删除草稿' : '确认暂存' }}
      </AppButton>
    </template>
  </AppDialog>
</template>
