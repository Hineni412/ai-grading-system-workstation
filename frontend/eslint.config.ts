import { plugin as pluginShadcn } from '@shadcn/lint'
import { globalIgnores } from 'eslint/config'
import pluginPlaywright from 'eslint-plugin-playwright'
import pluginVue from 'eslint-plugin-vue'
import pluginVitest from '@vitest/eslint-plugin'
import { defineConfigWithVueTs, vueTsConfigs } from '@vue/eslint-config-typescript'

export default defineConfigWithVueTs(
  {
    name: 'app/files-to-lint',
    files: ['**/*.{vue,ts,mts,tsx}'],
  },
  globalIgnores([
    '**/dist/**',
    '**/coverage/**',
    '**/node_modules/**',
    '**/playwright-report/**',
    '**/test-results/**',
    'output/**',
    '**/.playwright-cli/**',
    // 本机生成的临时构建/预览产物，不是受检源码
    '**/.tmp-skill-build/**',
    '**/.tmp-skill-preview/**',
    // 与 Git 忽略的本地独立原型保持一致，正式前端源码仍全部检查。
    'prototypes/*.local/**',
    // 仓库根目录的历史一次性脚本（CommonJS），不参与前端源码规则校验
    '.aihot-study.tmp.cjs',
    'proto-screenshot.cjs',
  ]),
  ...pluginVue.configs['flat/essential'],
  vueTsConfigs.recommended,
  {
    ...pluginPlaywright.configs['flat/recommended'],
    files: ['e2e/**/*.{test,spec}.{js,ts,jsx,tsx}'],
  },
  {
    ...pluginVitest.configs.recommended,
    files: ['src/**/__tests__/*'],
  },
  {
    // shadcn-vue CLI 生成的 ui 组件沿用其官方单名约定（Button、Card 等），
    // 不在此处强制 multi-word 规则，避免重命名破坏全部引用。
    name: 'app/shadcn-ui-components',
    files: ['src/components/ui/**/*.vue'],
    rules: {
      'vue/multi-word-component-names': 'off',
    },
  },
  {
    name: 'app/design-system-styles',
    files: ['src/**/*.vue'],
    ignores: ['src/components/design-system/**', 'src/components/ui/**'],
    plugins: { shadcn: pluginShadcn },
    rules: {
      'shadcn/no-restyle': ['error', {
        componentImports: ['(?:^|/)design-system/(?:AppButton|AppSelect)\\.vue$'],
        deny: [],
        contracts: [
          { pattern: '^App(?:Button|Select)$', deny: ['spacing', 'shape'] },
        ],
      }],
      'shadcn/no-arbitrary-values': ['error', {
        deny: [
          'spacing', 'shape', 'font-size',
          'size-*', 'w-*', 'min-w-*', 'max-w-*', 'h-*', 'min-h-*', 'max-h-*',
        ],
      }],
    },
  },
  {
    name: 'app/tailwind-class-names',
    files: ['src/components/ui/**/*.{vue,ts}'],
    plugins: { shadcn: pluginShadcn },
    rules: {
      'shadcn/no-unknown-classes': ['error', {
        // app-input 的样式由 base.css 提供，其余三个类名标记组件根节点。
        allow: ['app-input', 'file-tree-folder', 'image-compare', 'typewriter-text'],
      }],
    },
  },
)
