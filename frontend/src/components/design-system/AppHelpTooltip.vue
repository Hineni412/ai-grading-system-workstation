<script setup lang="ts">
import { ref } from 'vue'
import { CircleHelp } from '@lucide/vue'
import { Button } from '../ui/button'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '../ui/tooltip'

withDefaults(defineProps<{
  label?: string
}>(), { label: '口径说明' })
const open = ref(false)
</script>

<template>
  <span class="app-help-tooltip">
    <TooltipProvider :delay-duration="120">
      <Tooltip v-model:open="open" disable-closing-trigger :ignore-non-keyboard-focus="false">
        <TooltipTrigger as-child>
          <Button class="app-icon-button" variant="ghost" size="icon" data-variant="ghost"
            type="button" :aria-label="label" @click.stop="open = true">
            <CircleHelp :size="18" :stroke-width="1.8" aria-hidden="true" />
          </Button>
        </TooltipTrigger>
        <TooltipContent class="app-help-tooltip__content" align="end" :side-offset="6" :collision-padding="12">
          <strong class="app-help-tooltip__title">{{ label }}</strong>
          <slot />
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  </span>
</template>

<style>
.app-help-tooltip { display:inline-flex; flex:none; vertical-align:middle; }
.app-help-tooltip__content.app-help-tooltip__content {
  z-index:80;
  width:max-content;
  max-width:min(440px,calc(100vw - 24px));
  max-height:min(480px,60vh,var(--reka-tooltip-content-available-height));
  overflow-y:auto;
  overflow-wrap:anywhere;
  padding:var(--space-3) var(--space-4);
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
.app-help-tooltip__title { display:block; margin-bottom:var(--space-2); font-weight:var(--font-weight-semibold); }
.app-help-tooltip__content p { margin:0; }
.app-help-tooltip__content p + p,
.app-help-tooltip__content li + li { margin-top:var(--space-2); }
.app-help-tooltip__content ul { margin:0; padding-left:var(--space-4); list-style:disc; }
.app-help-tooltip__content svg { background:var(--color-bg-surface); fill:var(--color-bg-surface); }
</style>
