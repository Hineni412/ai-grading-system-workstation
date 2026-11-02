<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ArchiveRestore, BrushCleaning, ChevronDown } from '@lucide/vue'
import { Button } from '../ui/button'
import AppButton from '../design-system/AppButton.vue'
import type { StorageOverview } from '../../api/ops'
import { formatBytes } from '../../lib/format'

const props = defineProps<{ storage: StorageOverview; busy: boolean }>()
const emit = defineEmits<{
  clean: [category: { key: string; label: string }]
  manageBackups: []
  goOriginals: []
  cleanLegacy: []
  manageAi: []
}>()
const router = useRouter()
const expanded = ref<Record<string, boolean>>({})
const groups = [
  { key: 'exam', label: '考试阅卷', categories: ['originals', 'grading_database', 'reports'] },
  { key: 'bank', label: '题库与训练', categories: ['question_bank', 'bank_database'] },
  { key: 'system', label: '系统文件', categories: ['cache', 'backups', 'update_copies', 'other'] },
]
const categoryColors: Record<string, string> = {
  originals: 'var(--settings-space-originals)',
  grading_database: 'var(--settings-space-grading-database)',
  reports: 'var(--settings-space-reports)',
  question_bank: 'var(--settings-space-bank)',
  bank_database: 'var(--settings-space-bank-database)',
  cache: 'var(--settings-space-cache)',
  backups: 'var(--settings-space-backups)',
  update_copies: 'var(--settings-space-update-copies)',
  other: 'var(--color-border-strong)',
}
const categoryDescriptions: Record<string, string> = {
  originals: '扫描 PDF 和每位学生的答卷图片',
  grading_database: '分数、每题得分、识别出的作答文字和复核记录',
  reports: '导出的报告和成绩表，报告正文单独保留',
  question_bank: 'Word 原卷、题目图片、个性化训练卷等文件',
  bank_database: '题目、知识标准各版本、知识点关联和训练记录',
  cache: '加快打开速度的计算结果，清理后自动重建，不影响成绩和题目',
  backups: '可用来恢复数据，新备份成功后自动清理旧备份',
  update_copies: '更新或恢复时留下的数据库副本，成功后只保留最近一次',
  other: '样卷模板、配置、运行日志等',
}
const byKey = computed(() => new Map(props.storage.categories.map(c => [c.key, c])))
const visibleGroups = computed(() => groups
  .map(group => ({
    ...group,
    items: group.categories.map(key => byKey.value.get(key)).filter((item): item is NonNullable<typeof item> => Boolean(item && item.bytes > 0)),
  }))
  .map(group => ({ ...group, bytes: group.items.reduce((sum, item) => sum + item.bytes, 0) }))
  .filter(group => group.items.length > 0))
function color(key: string): string { return categoryColors[key] ?? 'var(--color-border-strong)' }
function toggle(key: string) { expanded.value[key] = !expanded.value[key] }
function action(key: string): 'originals' | 'clean' | 'backups' | null {
  if (key === 'originals') return 'originals'
  if (key === 'backups') return 'backups'
  if (['cache', 'reports', 'update_copies'].includes(key)) return 'clean'
  return null
}
function links(key: string): Array<{ label: string; run: () => void }> {
  if (key === 'question_bank' || key === 'bank_database') {
    return [{ label: '去题库管理', run: () => void router.push('/question-bank?tab=paper') }]
  }
  if (key === 'grading_database') {
    return [{ label: '去考试管理', run: () => void router.push('/sessions') }]
  }
  if (key === 'other') {
    return [
      { label: '管理样卷', run: () => void router.push('/sessions') },
      { label: '管理 AI 服务', run: () => emit('manageAi') },
    ]
  }
  return []
}
function runAction(key: string, label: string) {
  const kind = action(key)
  if (kind === 'originals') emit('goOriginals')
  else if (kind === 'backups') emit('manageBackups')
  else if (kind === 'clean') emit('clean', { key, label })
}
</script>

<template>
  <p v-if="storage.unreadable_count" class="settings-note">有 {{ storage.unreadable_count }} 处文件暂时无法读取，空间统计未包含这些文件。</p>
  <div class="settings-space-overview">
    <div>
      <p class="settings-space-total">业务数据共 {{ formatBytes(storage.total_bytes) }}</p>
      <p class="settings-note settings-space-scope">仅统计业务数据，不含程序和开发临时文件。</p>
    </div>
    <div class="settings-space-bar" aria-hidden="true"><i v-for="category in storage.categories" :key="category.key" :title="`${category.label} ${formatBytes(category.bytes)}`" :style="{ width: `${storage.total_bytes ? category.bytes / storage.total_bytes * 100 : 0}%`, background: color(category.key) }" /></div>
  </div>
  <div class="settings-space-groups">
  <section v-for="group in visibleGroups" :key="group.key" class="settings-space-group">
    <h3>{{ group.label }} · {{ formatBytes(group.bytes) }}</h3>
    <div class="settings-space-cards">
      <article v-for="category in group.items" :key="category.key" class="settings-space-card" :style="{ '--storage-category-color': color(category.key) }">
        <div class="settings-space-card__row">
          <button v-if="category.parts.length" type="button" class="settings-space-card__head" :aria-expanded="Boolean(expanded[category.key])" @click="toggle(category.key)">
            <span class="settings-space-card__name">{{ category.label }}</span>
            <span class="settings-space-card__size">{{ formatBytes(category.bytes) }}</span>
            <ChevronDown :size="15" :stroke-width="1.8" class="settings-space-card__chevron" :class="{ 'is-open': expanded[category.key] }" aria-hidden="true" />
          </button>
          <div v-else class="settings-space-card__head is-static">
            <span class="settings-space-card__name">{{ category.label }}</span>
            <span class="settings-space-card__size">{{ formatBytes(category.bytes) }}</span>
          </div>
          <Button v-if="action(category.key)" variant="outline" size="icon-sm" type="button"
            :title="action(category.key) === 'originals' ? '腾出空间' : action(category.key) === 'backups' ? '管理备份' : `清理${category.label}`"
            :aria-label="action(category.key) === 'originals' ? '腾出空间' : action(category.key) === 'backups' ? '管理备份' : `清理${category.label}`"
            :disabled="busy" @click="runAction(category.key, category.label)">
            <ArchiveRestore v-if="action(category.key) === 'backups'" :size="16" :stroke-width="1.8" aria-hidden="true" />
            <BrushCleaning v-else :size="16" :stroke-width="1.8" aria-hidden="true" />
          </Button>
        </div>
        <p v-if="categoryDescriptions[category.key]" class="settings-space-card__desc">{{ categoryDescriptions[category.key] }}</p>
        <div v-if="category.parts.length && expanded[category.key]" class="settings-space-card__parts">
          <div v-for="part in category.parts" :key="part.key" class="settings-space-card__part"><span>{{ part.label }}</span><span>{{ formatBytes(part.bytes) }}</span></div>
          <div v-if="links(category.key).length" class="settings-space-card__links">
            <AppButton v-for="link in links(category.key)" :key="link.label" variant="ghost" size="small" @click="link.run">{{ link.label }}</AppButton>
          </div>
        </div>
      </article>
    </div>
  </section>
  </div>
  <div v-if="storage.legacy_annotations.bytes" class="settings-inline settings-legacy"><span class="settings-note">旧批注图 {{ formatBytes(storage.legacy_annotations.bytes) }} · 已不再使用，可清理</span><AppButton variant="ghost" :disabled="busy" @click="emit('cleanLegacy')">清理</AppButton></div>
</template>
