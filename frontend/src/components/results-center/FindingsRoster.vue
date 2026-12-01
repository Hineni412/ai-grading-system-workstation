<script setup lang="ts">
import { FileSearch } from '@lucide/vue'
import { ref, useId } from 'vue'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import type { RosterStudent } from './CauseDetailDrawer.vue'

defineProps<{ members: RosterStudent[]; label: string }>()
const emit = defineEmits<{ open: [studentId: number, event: MouseEvent] }>()
const expanded = ref(false)
const listId = useId()
</script>

<template>
  <div class="finding-roster">
    <div class="finding-roster__line">
      <div class="finding-roster__text"><slot /></div>
      <div v-if="members.length" class="finding-roster__actions">
        <AppButton variant="disclosure" size="small" :aria-label="`${label}，${members.length} 人名单`"
          :aria-controls="listId" :aria-expanded="expanded" @click="expanded = !expanded">{{ members.length }} 人</AppButton>
        <AppIconButton size="small" :label="`看作答 · ${label}，${members.length} 人`" title="看作答"
          aria-haspopup="dialog" @click="emit('open', members[0]!.student_id, $event)">
          <FileSearch :size="16" :stroke-width="1.8" aria-hidden="true" />
        </AppIconButton>
      </div>
      <span v-else class="finding-roster__zero">0 人</span>
    </div>
    <div :id="listId">
      <Transition name="fx-disclosure">
        <div v-if="expanded" class="finding-roster__names">
          <AppButton v-for="student in members" :key="student.student_id" variant="ghost" size="small"
            aria-haspopup="dialog" @click="emit('open', student.student_id, $event)">{{ student.student_name }}</AppButton>
        </div>
      </Transition>
    </div>
  </div>
</template>

<style scoped>
.finding-roster { min-width: 0; }
.finding-roster__line { display: flex; align-items: center; justify-content: space-between; gap: var(--space-2); }
.finding-roster__text { min-width: 0; overflow-wrap: anywhere; }
.finding-roster__actions, .finding-roster__names { display: flex; align-items: center; gap: var(--space-1); }
.finding-roster__actions { flex: none; }
.finding-roster__names { flex-wrap: wrap; max-height: 9rem; overflow: auto; }
.finding-roster__names:not(:empty) { margin-top: var(--space-2); padding: var(--space-1); background: var(--color-bg-subtle); border-radius: var(--radius-control); }
.finding-roster__zero { white-space: nowrap; color: var(--color-text-secondary); font-size: var(--font-size-caption); }
</style>
