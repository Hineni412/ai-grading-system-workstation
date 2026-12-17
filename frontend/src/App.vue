<script setup lang="ts">
import ConfigProvider from 'tdesign-vue-next/es/config-provider'
import { RouterView, useRoute } from 'vue-router'
import { attachControlPopup } from './lib/utils'
import ApplicationErrorBoundary from './components/ApplicationErrorBoundary.vue'
import ConfirmDialogHost from './components/design-system/ConfirmDialogHost.vue'
import AppShell from './layouts/AppShell.vue'

// 首次路由懒加载期间也不挂载业务外壳，展示中心不读取考试、任务或本机草稿。
const route = useRoute()
const openingShowcase = /^\/design-system\/?$/i.test(window.location.pathname)

// 选择浮层留在所属弹窗内，避免外层焦点约束把选项当成外部点击。
const uiConfig = {
  attach: {
    popup: attachControlPopup,
  },
}
</script>

<template>
  <ApplicationErrorBoundary>
    <ConfigProvider :global-config="uiConfig">
      <RouterView v-if="route.name === 'design-system' || (openingShowcase && !route.matched.length)" />
      <AppShell v-else />
      <ConfirmDialogHost />
    </ConfigProvider>
  </ApplicationErrorBoundary>
</template>
