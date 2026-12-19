<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogOverlay,
  AlertDialogPortal,
  AlertDialogRoot,
  AlertDialogTitle,
} from 'reka-ui'
import AppButton from './AppButton.vue'
import { confirmRequest, settleConfirm } from '../../composables/useConfirm'
import { restoreOverlayFocus } from '../../lib/utils'

const cancelButton = ref<{ focus?: () => void } | null>(null)
const confirmButton = ref<{ focus?: () => void } | null>(null)

const isAlert = computed(() => confirmRequest.value?.kind === 'alert')
const activated = ref(!!confirmRequest.value)
let opener: HTMLElement | null = null
watch(confirmRequest, request => {
  if (request) activated.value = true
  const active = document.activeElement
  if (request && active instanceof HTMLElement && !active.closest('.app-confirm')) {
    opener = active === document.body ? null : active
  }
}, { flush: 'sync' })

function onOpenChange(open: boolean) {
  if (!open && confirmRequest.value) settleConfirm(false)
}

function onOpenAutoFocus(event: Event) {
  event.preventDefault()
  const target = confirmRequest.value?.danger ? cancelButton.value : confirmButton.value
  target?.focus?.()
}

function onConfirm() {
  settleConfirm(true)
}

function onCancel() {
  settleConfirm(false)
}
</script>

<template>
  <AlertDialogRoot v-if="activated" :open="!!confirmRequest" @update:open="onOpenChange">
    <AlertDialogPortal>
      <AlertDialogOverlay class="app-confirm-overlay fx-overlay" />
      <AlertDialogContent
        v-if="confirmRequest"
        :key="confirmRequest.id"
        class="app-confirm fx-dialog"
        v-bind="confirmRequest.message ? {} : { 'aria-describedby': undefined }"
        data-testid="app-confirm-dialog"
        @open-auto-focus="onOpenAutoFocus"
        @close-auto-focus="restoreOverlayFocus($event, opener)"
      >
        <AlertDialogTitle class="app-confirm__title">{{ confirmRequest.title }}</AlertDialogTitle>
        <AlertDialogDescription v-if="confirmRequest.message" class="app-confirm__message">
          {{ confirmRequest.message }}
        </AlertDialogDescription>
        <label v-for="option in confirmRequest.options" :key="option.label" class="app-confirm__option">
          <input type="checkbox" :checked="option.checked"
            @change="option.onChange(($event.target as HTMLInputElement).checked)" />
          {{ option.label }}
        </label>
        <footer class="app-confirm__footer">
          <AppButton v-if="!isAlert" ref="cancelButton" variant="secondary" @click="onCancel">{{ confirmRequest.cancelLabel }}</AppButton>
          <AppButton ref="confirmButton" :variant="confirmRequest.danger ? 'danger' : 'primary'" @click="onConfirm">{{ confirmRequest.confirmLabel }}</AppButton>
        </footer>
      </AlertDialogContent>
    </AlertDialogPortal>
  </AlertDialogRoot>
</template>

<style>
.app-confirm-overlay {
  position: fixed;
  inset: 0;
  z-index: var(--layer-confirmation-mask);
  background: var(--color-overlay-mask);
}

.app-confirm {
  position: fixed;
  top: 50%;
  left: 50%;
  translate: -50% -50%;
  z-index: var(--layer-confirmation);
  width: min(440px, calc(100vw - 2 * var(--space-5)));
  max-height: calc(100dvh - 2 * var(--space-7));
  display: flex;
  flex-direction: column;
  background: var(--color-bg-surface);
  color: var(--color-text-primary);
  border-radius: var(--radius-overlay);
  box-shadow: var(--shadow-overlay);
}

.app-confirm__title {
  margin: 0;
  padding: var(--space-6) var(--space-6) 0;
  font-size: var(--font-size-h2);
  overflow-wrap: anywhere;
  font-weight: var(--font-weight-semibold);
}

.app-confirm__message {
  margin: 0;
  padding: var(--space-2) var(--space-6) 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  white-space: pre-line;
  color: var(--color-text-secondary);
  font-size: var(--font-size-body);
  line-height: var(--line-height-relaxed);
  overflow-wrap: anywhere;
}

.app-confirm__option {
  display: flex;
  align-items: baseline;
  gap: var(--space-2);
  padding: var(--space-3) var(--space-6) 0;
  font-size: var(--font-size-body);
}

.app-confirm__footer {
  display: flex;
  flex-wrap: wrap;
  flex: none;
  justify-content: flex-end;
  gap: var(--space-2);
  margin-top: var(--space-5);
  padding: var(--space-3) var(--space-6);
  background: var(--color-bg-app);
  border-radius: 0 0 var(--radius-overlay) var(--radius-overlay);
}
</style>
