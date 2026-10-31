<script setup lang="ts">
import { ConfigProvider } from 'tdesign-vue-next'
import { attachControlPopup } from './lib/utils'
import ApplicationErrorBoundary from './components/ApplicationErrorBoundary.vue'
import ConfirmDialogHost from './components/design-system/ConfirmDialogHost.vue'
import AppShell from './layouts/AppShell.vue'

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
      <AppShell />
      <ConfirmDialogHost />
    </ConfigProvider>
  </ApplicationErrorBoundary>
</template>
