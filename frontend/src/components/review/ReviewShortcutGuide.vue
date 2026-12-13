<script setup lang="ts">
import { Keyboard } from '@lucide/vue'
import { ref } from 'vue'
import { onClickOutside } from '@vueuse/core'

withDefaults(defineProps<{ mode?: 'batch' | 'deep' }>(), { mode: 'batch' })
const guide = ref<HTMLDetailsElement>()
function dismiss(restoreFocus = false): void {
  if (!guide.value?.open) return
  guide.value.open = false
  if (restoreFocus) guide.value.querySelector('summary')?.focus()
}
onClickOutside(guide, () => dismiss())
</script>

<template>
  <details ref="guide" class="review-shortcut-guide fx-disclosure-popover" :class="`review-shortcut-guide--${mode}`"
    @keydown.esc.stop.prevent="dismiss(true)" @focusout="dismiss()">
    <summary><Keyboard :size="14" aria-hidden="true" />快捷键</summary>
    <dl class="review-shortcut-guide__list">
      <template v-if="mode === 'batch'">
        <div>
          <dt><kbd>←</kbd> / <kbd>→</kbd></dt>
          <dd>在题号条切换题目</dd>
        </div>
        <div>
          <dt><i class="review-shortcut-guide__swatch" aria-hidden="true" /></dt>
          <dd>红色给分框表示待核或需要人工评分</dd>
        </div>
        <div>
          <dt><kbd>Tab</kbd> / <kbd>Shift+Tab</kbd></dt>
          <dd>下一个 / 上一个红色给分框</dd>
        </div>
        <div>
          <dt><kbd>Enter</kbd></dt>
          <dd>下一个红框，本批末尾确认本题整个筛选范围</dd>
        </div>
        <div>
          <dt><kbd>J</kbd> / <kbd>K</kbd></dt>
          <dd>定位下一份 / 上一份答卷</dd>
        </div>
        <div>
          <dt><kbd>/</kbd></dt>
          <dd>搜索学生</dd>
        </div>
        <div>
          <dt><kbd>Esc</kbd></dt>
          <dd>退出给分框</dd>
        </div>
      </template>
      <template v-else>
        <div>
          <dt>数字</dt>
          <dd>给分</dd>
        </div>
        <div>
          <dt><kbd>Tab</kbd></dt>
          <dd>下一步</dd>
        </div>
        <div>
          <dt><kbd>Enter</kbd></dt>
          <dd>确认</dd>
        </div>
        <div>
          <dt><kbd>←</kbd> / <kbd>→</kbd></dt>
          <dd>从成绩明细进入时，同一学生换题</dd>
        </div>
        <div>
          <dt><kbd>↑</kbd> / <kbd>↓</kbd></dt>
          <dd>换人</dd>
        </div>
        <div>
          <dt><kbd>Esc</kbd></dt>
          <dd>退出给分框</dd>
        </div>
      </template>
    </dl>
  </details>
</template>
