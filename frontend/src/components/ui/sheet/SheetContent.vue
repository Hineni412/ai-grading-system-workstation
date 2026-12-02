<script setup lang="ts">
import type { DialogContentEmits, DialogContentProps } from "reka-ui"
import type { HTMLAttributes } from "vue"
import { reactiveOmit } from "@vueuse/core"
import {
  DialogClose,
  DialogContent,
  DialogPortal,
  useForwardPropsEmits,
} from "reka-ui"
import { cn, restoreOverlayFocus } from "@/lib/utils"
import SheetOverlay from "./SheetOverlay.vue"
import AppIconButton from "../../design-system/AppIconButton.vue"

interface SheetContentProps extends DialogContentProps {
  class?: HTMLAttributes["class"]
  overlayClass?: HTMLAttributes["class"]
  side?: "top" | "right" | "bottom" | "left"
  showClose?: boolean
}

defineOptions({
  inheritAttrs: false,
})

const props = withDefaults(defineProps<SheetContentProps>(), {
  side: "right",
  showClose: true,
})
const emits = defineEmits<DialogContentEmits>()

const delegatedProps = reactiveOmit(props, "class", "overlayClass", "side", "showClose")

const forwarded = useForwardPropsEmits(delegatedProps, emits)
let opener: HTMLElement | null = null
function rememberOpener(event: Event) {
  const active = document.activeElement
  if (active instanceof HTMLElement && active !== document.body && !(event.target instanceof Node && event.target.contains(active))) {
    opener = active
  }
}
</script>

<template>
  <DialogPortal>
    <SheetOverlay :class="overlayClass" />
    <DialogContent
      data-slot="sheet-content"
      :data-side="side"
      :class="cn(
        'bg-background fixed z-50 flex flex-col gap-4 shadow-(--shadow-overlay)',
        side === 'right'
          && 'inset-y-0 right-0 h-full w-3/4 border-l sm:max-w-sm',
        side === 'left'
          && 'inset-y-0 left-0 h-full w-3/4 border-r sm:max-w-sm',
        side === 'top'
          && 'inset-x-0 top-0 h-auto border-b',
        side === 'bottom'
          && 'inset-x-0 bottom-0 h-auto border-t',
        props.class)"
      @open-auto-focus="rememberOpener"
      v-bind="{ ...$attrs, ...forwarded }"
      @close-auto-focus="restoreOverlayFocus($event, opener)"
    >
      <slot />

      <DialogClose v-if="showClose" as-child>
        <AppIconButton label="关闭" icon="close" class="absolute top-1.5 right-4" />
      </DialogClose>
    </DialogContent>
  </DialogPortal>
</template>
