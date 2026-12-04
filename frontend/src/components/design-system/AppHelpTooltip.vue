<script lang="ts">
import { shallowRef } from 'vue'

const activeHelp = shallowRef<symbol>()
</script>

<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
import { attachControlPopup } from '../../lib/utils'
import { CircleHelp } from '@lucide/vue'
import { Button } from '../ui/button'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '../ui/tooltip'

withDefaults(defineProps<{
  label?: string
}>(), { label: '口径说明' })
const id = Symbol()
function setOpen(open: boolean) {
  if (open) activeHelp.value = id
  else if (activeHelp.value === id) activeHelp.value = undefined
}
onBeforeUnmount(() => setOpen(false))
const anchor = ref<HTMLElement>()
</script>

<template>
  <span ref="anchor" class="app-help-tooltip">
    <TooltipProvider :delay-duration="120">
      <Tooltip :open="activeHelp === id" @update:open="setOpen" disable-closing-trigger :ignore-non-keyboard-focus="false">
        <TooltipTrigger as-child>
          <Button class="app-icon-button" variant="ghost" size="icon" data-size="compact" data-variant="ghost"
            type="button" :aria-label="label" @click.stop="setOpen(true)">
            <CircleHelp :size="18" :stroke-width="1.8" aria-hidden="true" />
          </Button>
        </TooltipTrigger>
        <TooltipContent :portal-to="anchor && attachControlPopup(anchor)" class="app-help-tooltip__content" align="end" :side-offset="6" :collision-padding="12">
          <div class="app-help-tooltip__body">
            <strong class="app-help-tooltip__title">{{ label }}</strong>
            <slot />
          </div>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  </span>
</template>

<style>
.app-help-tooltip { display:inline-flex; flex:none; vertical-align:middle; }
.app-help-tooltip__content.app-help-tooltip__content {
  display:flex;
  z-index:80;
  width:max-content;
  max-width:min(440px,calc(100vw - 24px));
  max-height:min(480px,60vh,var(--reka-tooltip-content-available-height));
  overflow-wrap:anywhere;
  padding:0;
  border:1px solid var(--color-border-default);
  border-radius:var(--radius-control);
  background:var(--color-bg-surface);
  color:var(--color-text-primary);
  box-shadow:var(--shadow-overlay);
  font-size:var(--font-size-caption);
  line-height:var(--line-height-body);
  text-align:left;
  text-wrap:pretty;
}
.app-help-tooltip__content[data-state="closed"] { display:none; }
.app-help-tooltip__body {
  overflow-y:auto;
  padding:var(--space-3) var(--space-4);
}
.app-help-tooltip__title { display:block; margin-bottom:var(--space-2); font-weight:var(--font-weight-semibold); }
.app-help-tooltip__content p { margin:0; }
.app-help-tooltip__content p + p,
.app-help-tooltip__content li + li { margin-top:var(--space-2); }
.app-help-tooltip__content :is(ul, ol) { margin:0; padding-left:var(--space-4); }
.app-help-tooltip__content ul { list-style:disc; }
.app-help-tooltip__content ol { list-style:decimal; }
.app-help-tooltip__content :is(ul, ol) + p,
.app-help-tooltip__content p + :is(ul, ol) { margin-top:var(--space-2); }
.app-help-tooltip__content svg { background:var(--color-bg-surface); fill:var(--color-bg-surface); }
</style>
