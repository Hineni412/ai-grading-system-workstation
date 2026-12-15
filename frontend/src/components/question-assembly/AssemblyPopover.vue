<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
import { PopoverContent, PopoverPortal, PopoverRoot, PopoverTrigger } from 'reka-ui'

const props = defineProps<{
  name: string
  label: string
  triggerClass: string
  disabled?: boolean
  hover?: boolean
}>()

// All disclosures within one assistant share the same open key.
const active = defineModel<string>({ required: true })
const content = ref<HTMLElement | null>(null)
let timer: ReturnType<typeof setTimeout> | undefined
let preview = false

function change(open: boolean) {
  clearTimeout(timer)
  if (open) {
    preview = false
    active.value = props.name
  } else if (active.value === props.name) active.value = ''
}

function enter(event: PointerEvent) {
  if (!props.hover || event.pointerType !== 'mouse') return
  clearTimeout(timer)
  if (active.value) return
  timer = setTimeout(() => {
    if (active.value) return
    preview = true
    active.value = props.name
  }, 280)
}

function leave() {
  clearTimeout(timer)
  if (!preview) return
  timer = setTimeout(() => {
    if (preview && !content.value?.contains(document.activeElement)) change(false)
  }, 180)
}

function focusContent(event: Event) {
  if (preview) event.preventDefault()
  else {
    const selected = content.value?.querySelector<HTMLElement>('[aria-pressed="true"], input:checked:not(:disabled)')
    if (selected) {
      event.preventDefault()
      selected.focus()
    }
  }
}

onBeforeUnmount(() => change(false))
</script>

<template>
  <PopoverRoot :open="active === name" @update:open="change">
    <PopoverTrigger :class="triggerClass" :disabled="disabled" :aria-label="label" :title="label"
      @pointerenter="enter" @pointerleave="leave">
      <slot name="trigger" />
    </PopoverTrigger>
    <PopoverPortal>
      <PopoverContent class="ca-pop fx-popover fx-disclosure-popover" :aria-label="label"
        align="center" side="bottom" :side-offset="6" :collision-padding="12" avoid-collisions
        @open-auto-focus="focusContent" @close-auto-focus="event => { if (preview) event.preventDefault() }"
        @escape-key-down="preview = false" @pointerenter="enter" @pointerleave="leave">
        <div ref="content" class="ca-pop-body">
          <slot />
        </div>
      </PopoverContent>
    </PopoverPortal>
  </PopoverRoot>
</template>
