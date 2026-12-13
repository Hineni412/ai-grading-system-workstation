<script setup lang="ts">
import { ref } from 'vue'
import StatePanel from '../design-system/StatePanel.vue'

// 由调用处按图片地址重建，翻卷时不残留上一张图片或其失败提示。
defineProps<{ src: string; alt: string; zoom?: number }>()
const state = ref<'loading' | 'ready' | 'error'>('loading')
</script>

<template>
  <StatePanel v-if="state === 'error'" compact kind="error" title="原卷图片暂时无法显示"
    retry-label="重新加载图片" @retry="state = 'loading'" />
  <template v-else>
    <p v-if="state === 'loading'" class="scan-image-loading" role="status">正在读取原卷…</p>
    <img v-show="state === 'ready'" :src="src" :alt="alt" :draggable="false"
      :style="zoom ? { width: zoom * 100 + '%' } : undefined"
      decoding="async" @load="state = 'ready'" @error="state = 'error'">
  </template>
</template>

<style scoped>
.scan-image-loading { margin: var(--space-4); color: var(--color-text-secondary); text-align: center; }
</style>
