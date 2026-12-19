import { apiClient } from './client'
import { hasExactKeys, isRecord } from './validation'

export const MODEL_PROFILE_LIMITS = {
  name: 80,
  url: 2048,
  model: 200,
  apiKey: 8192,
  concurrentRequests: 100,
  requestsPerMinute: 10000,
  maxAutoRetries: 5,
  requestTimeoutSeconds: 1200,
} as const

export type RequestSpeedMode = 'automatic' | 'conservative' | 'custom'
export type ModelTaskKey =
  | 'question_generation'
  | 'general'

export const REASONING_EFFORT_LABELS = {
  none: '关闭（none）',
  no_think: '关闭（no_think）',
  minimal: '最低（minimal）',
  low: '低（low）',
  medium: '中（medium）',
  high: '高（high）',
  xhigh: '更高（xhigh）',
  max: '最高（max）',
} as const
export type ReasoningEffort = keyof typeof REASONING_EFFORT_LABELS

export const PROTOCOL_LABELS = {
  responses: 'OpenAI Responses',
  chat_completions: 'OpenAI Chat Completions',
  gemini: 'Gemini generateContent',
  anthropic: 'Claude Messages',
} as const
export type ModelProtocol = keyof typeof PROTOCOL_LABELS
export interface ProviderPreset {
  name: string
  base_url: string
  protocol: ModelProtocol
  models: Record<string, ReasoningEffort[]>
  text_only_models: string[]
  schema_text_only: boolean
  schema_in_prompt: boolean
}

export interface ModelTaskBinding {
  profile_name: string | null
  model: string
  reasoning_effort: string | null
}

export type ModelTaskBindings = Record<ModelTaskKey, ModelTaskBinding>

export function copyModelTaskBindings(
  bindings: ModelTaskBindings,
): ModelTaskBindings {
  return {
    question_generation: { ...bindings.question_generation },
    general: { ...bindings.general },
  }
}

export interface ModelProfile {
  name: string
  provider_id: string
  api_protocol: ModelProtocol
  base_url: string
  has_api_key: boolean
  ocr_model: string
  grading_model: string
  config_base_url: string
  has_config_api_key: boolean
  config_model: string
  class_teacher_model: string
  request_speed_mode: RequestSpeedMode
  max_concurrent_requests: number
  requests_per_minute: number
  max_auto_retries: number | null
  request_timeout_seconds: number | null
}

export interface ModelProfilesState {
  profiles: ModelProfile[]
  active_profile_name: string | null
  active_profile: ModelProfile | null
  task_bindings: ModelTaskBindings
  math_generation_enabled: boolean
  openai_reasoning_efforts: Record<string, ReasoningEffort[]>
  provider_presets: Record<string, ProviderPreset>
}

export type ModelExecutionLimitingReason =
  | 'configured'
  | 'provider_overload'
  | 'recovering'

export interface ModelExecutionStatus {
  mode: RequestSpeedMode
  configured_max_in_flight: number
  effective_max_in_flight: number
  requests_per_minute: number
  active: number
  queued: number
  peak_active: number
  physical_request_count: number
  limiting_reason: ModelExecutionLimitingReason
}

export interface ModelProfileUpsertInput {
  name: string
  provider_id: string
  api_protocol: ModelProtocol
  base_url: string
  api_key?: string
  ocr_model: string
  grading_model: string
  config_base_url: string
  config_api_key?: string
  config_model: string
  class_teacher_model?: string
  request_speed_mode: RequestSpeedMode
  max_concurrent_requests: number
  requests_per_minute: number
  max_auto_retries?: number | null
  request_timeout_seconds?: number | null
}

export interface ModelProfileSaveOptions {
  requireApiKey?: boolean
  signal?: AbortSignal
}

export class ModelProfileInputError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'ModelProfileInputError'
  }
}

const PROFILE_KEYS = [
  'name',
  'provider_id',
  'api_protocol',
  'base_url',
  'has_api_key',
  'ocr_model',
  'grading_model',
  'config_base_url',
  'has_config_api_key',
  'config_model',
  'class_teacher_model',
  'request_speed_mode',
  'max_concurrent_requests',
  'requests_per_minute',
  'max_auto_retries',
  'request_timeout_seconds',
] as const



function normalizeKeyName(key: string): string {
  return key
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .replace(/([A-Z]+)([A-Z][a-z])/g, '$1_$2')
    .replace(/[^a-z0-9]+/gi, '_')
    .toLowerCase()
}

function assertNoReturnedSecrets(value: unknown): void {
  if (Array.isArray(value)) {
    value.forEach(assertNoReturnedSecrets)
    return
  }
  if (!isRecord(value)) return
  for (const [key, child] of Object.entries(value)) {
    const normalized = normalizeKeyName(key)
    const compact = normalized.replace(/_/g, '')
    if (compact === 'apikey' || compact === 'configapikey') {
      throw new Error('Model profile response exposed a secret field')
    }
    assertNoReturnedSecrets(child)
  }
}

function isBoundedText(
  value: unknown,
  minimum: number,
  maximum: number,
): value is string {
  return typeof value === 'string'
    && value.length >= minimum
    && value.length <= maximum
    && !/[\u0000-\u001f\u007f]/.test(value)
}

function isModelEndpoint(value: string, allowBlank: boolean): boolean {
  if (allowBlank && value === '') return true
  if (value === 'local://assistant') return true
  try {
    const parsed = new URL(value)
    return (parsed.protocol === 'http:' || parsed.protocol === 'https:')
      && parsed.username === ''
      && parsed.password === ''
      && parsed.search === ''
      && parsed.hash === ''
  } catch {
    return false
  }
}

function isModelProfile(value: unknown): value is ModelProfile {
  if (!isRecord(value) || !hasExactKeys(value, PROFILE_KEYS)) return false
  return (
    isBoundedText(value.name, 1, MODEL_PROFILE_LIMITS.name)
    && isBoundedText(value.provider_id, 1, 32)
    && isModelProtocol(value.api_protocol)
    && isBoundedText(value.base_url, 0, MODEL_PROFILE_LIMITS.url)
    && isModelEndpoint(value.base_url, true)
    && typeof value.has_api_key === 'boolean'
    && isBoundedText(value.ocr_model, 0, MODEL_PROFILE_LIMITS.model)
    && isBoundedText(value.grading_model, 0, MODEL_PROFILE_LIMITS.model)
    && isBoundedText(value.config_base_url, 0, MODEL_PROFILE_LIMITS.url)
    && isModelEndpoint(value.config_base_url, true)
    && typeof value.has_config_api_key === 'boolean'
    && isBoundedText(value.config_model, 0, MODEL_PROFILE_LIMITS.model)
    && isBoundedText(value.class_teacher_model, 0, MODEL_PROFILE_LIMITS.model)
    && (
      value.request_speed_mode === 'automatic'
      || value.request_speed_mode === 'conservative'
      || value.request_speed_mode === 'custom'
    )
    && Number.isInteger(value.max_concurrent_requests)
    && Number(value.max_concurrent_requests) >= 1
    && Number(value.max_concurrent_requests)
      <= MODEL_PROFILE_LIMITS.concurrentRequests
    && Number.isInteger(value.requests_per_minute)
    && Number(value.requests_per_minute) >= 1
    && Number(value.requests_per_minute)
      <= MODEL_PROFILE_LIMITS.requestsPerMinute
    && (
      value.max_auto_retries === null
      || (
        Number.isInteger(value.max_auto_retries)
        && Number(value.max_auto_retries) >= 0
        && Number(value.max_auto_retries)
          <= MODEL_PROFILE_LIMITS.maxAutoRetries
      )
    )
    && (
      value.request_timeout_seconds === null
      || (
        Number.isInteger(value.request_timeout_seconds)
        && Number(value.request_timeout_seconds) >= 30
        && Number(value.request_timeout_seconds)
          <= MODEL_PROFILE_LIMITS.requestTimeoutSeconds
      )
    )
  )
}

function profilesMatch(left: ModelProfile, right: ModelProfile): boolean {
  return PROFILE_KEYS.every((key) => left[key] === right[key])
}

export function decodeModelProfilesState(value: unknown): ModelProfilesState {
  assertNoReturnedSecrets(value)
  if (
    !isRecord(value)
    || !hasExactKeys(value, [
      'profiles',
      'active_profile_name',
      'active_profile',
      'task_bindings',
      'math_generation_enabled',
      'openai_reasoning_efforts',
      'provider_presets',
    ])
    || !Array.isArray(value.profiles)
    || !value.profiles.every(isModelProfile)
    || !(value.active_profile === null || isModelProfile(value.active_profile))
    || typeof value.math_generation_enabled !== 'boolean'
    || !isModelTaskBindings(value.task_bindings)
    || !isReasoningEffortMap(value.openai_reasoning_efforts)
    || !isProviderMap(value.provider_presets)
    || !(
      value.active_profile_name === null
      || isBoundedText(
        value.active_profile_name,
        1,
        MODEL_PROFILE_LIMITS.name,
      )
    )
  ) {
    throw new Error('Invalid model profile state')
  }

  const profiles = value.profiles as ModelProfile[]
  const activeProfileName = value.active_profile_name as string | null
  const activeProfile = value.active_profile as ModelProfile | null
  const names = new Set(profiles.map(({ name }) => name))
  const listedActiveProfile = activeProfileName === null
    ? null
    : profiles.find(({ name }) => name === activeProfileName) ?? null
  if (
    names.size !== profiles.length
    || (activeProfileName === null) !== (activeProfile === null)
    || (listedActiveProfile === null && activeProfileName !== null)
    || (
      listedActiveProfile !== null
      && activeProfile !== null
      && !profilesMatch(listedActiveProfile, activeProfile)
    )
  ) {
    throw new Error('Inconsistent model profile state')
  }

  return {
    profiles: profiles.map((profile) => ({ ...profile })),
    active_profile_name: activeProfileName,
    active_profile: activeProfile === null ? null : { ...activeProfile },
    task_bindings: copyModelTaskBindings(value.task_bindings as ModelTaskBindings),
    math_generation_enabled: value.math_generation_enabled,
    openai_reasoning_efforts: value.openai_reasoning_efforts,
    provider_presets: value.provider_presets,
  }
}

function isReasoningEffort(value: unknown): value is ReasoningEffort {
  return typeof value === 'string' && Object.prototype.hasOwnProperty.call(REASONING_EFFORT_LABELS, value)
}

function isReasoningEffortMap(value: unknown): value is Record<string, ReasoningEffort[]> {
  return isRecord(value) && Object.values(value).every(
    levels => Array.isArray(levels) && levels.every(isReasoningEffort),
  )
}

function isModelProtocol(value: unknown): value is ModelProtocol {
  return typeof value === 'string' && Object.hasOwn(PROTOCOL_LABELS, value)
}

function isProviderMap(value: unknown): value is Record<string, ProviderPreset> {
  return isRecord(value) && Object.values(value).every(preset =>
    isRecord(preset) && typeof preset.name === 'string' && typeof preset.base_url === 'string'
    && isModelProtocol(preset.protocol) && isReasoningEffortMap(preset.models)
    && typeof preset.schema_text_only === 'boolean' && typeof preset.schema_in_prompt === 'boolean'
    && Array.isArray(preset.text_only_models) && preset.text_only_models.every(model => typeof model === 'string'))
}

function isModelTaskBindings(value: unknown): value is ModelTaskBindings {
  if (!isRecord(value) || !hasExactKeys(value, [
    'question_generation', 'general',
  ])) return false
  return Object.values(value).every((binding) => (
    isRecord(binding)
    && hasExactKeys(binding, ['profile_name', 'model', 'reasoning_effort'])
    && (binding.profile_name === null || isBoundedText(binding.profile_name, 1, MODEL_PROFILE_LIMITS.name))
    && isBoundedText(binding.model, 0, MODEL_PROFILE_LIMITS.model)
    && (binding.reasoning_effort === null || isBoundedText(binding.reasoning_effort, 1, 40))
  ))
}

const EXECUTION_STATUS_KEYS = [
  'mode',
  'configured_max_in_flight',
  'effective_max_in_flight',
  'requests_per_minute',
  'active',
  'queued',
  'peak_active',
  'physical_request_count',
  'limiting_reason',
] as const

function isNonnegativeInteger(value: unknown): value is number {
  return Number.isInteger(value) && Number(value) >= 0
}

export function decodeModelExecutionStatus(
  value: unknown,
): ModelExecutionStatus {
  assertNoReturnedSecrets(value)
  if (
    !isRecord(value)
    || !hasExactKeys(value, EXECUTION_STATUS_KEYS)
    || !(
      value.mode === 'automatic'
      || value.mode === 'conservative'
      || value.mode === 'custom'
    )
    || !Number.isInteger(value.configured_max_in_flight)
    || Number(value.configured_max_in_flight) < 1
    || Number(value.configured_max_in_flight)
      > MODEL_PROFILE_LIMITS.concurrentRequests
    || !Number.isInteger(value.effective_max_in_flight)
    || Number(value.effective_max_in_flight) < 1
    || Number(value.effective_max_in_flight)
      > Number(value.configured_max_in_flight)
    || !Number.isInteger(value.requests_per_minute)
    || Number(value.requests_per_minute) < 1
    || Number(value.requests_per_minute)
      > MODEL_PROFILE_LIMITS.requestsPerMinute
    || !isNonnegativeInteger(value.active)
    || !isNonnegativeInteger(value.queued)
    || !isNonnegativeInteger(value.peak_active)
    || !isNonnegativeInteger(value.physical_request_count)
    || !(
      value.limiting_reason === 'configured'
      || value.limiting_reason === 'provider_overload'
      || value.limiting_reason === 'recovering'
    )
  ) {
    throw new Error('Invalid model execution status')
  }
  return {
    mode: value.mode,
    configured_max_in_flight: Number(value.configured_max_in_flight),
    effective_max_in_flight: Number(value.effective_max_in_flight),
    requests_per_minute: Number(value.requests_per_minute),
    active: value.active,
    queued: value.queued,
    peak_active: value.peak_active,
    physical_request_count: value.physical_request_count,
    limiting_reason: value.limiting_reason,
  }
}

function normalizeBoundedText(
  value: string,
  label: string,
  maximum: number,
  required = true,
): string {
  const normalized = value.trim()
  if (required && normalized === '') {
    throw new ModelProfileInputError(`请填写${label}。`)
  }
  if (normalized.length > maximum) {
    throw new ModelProfileInputError(`${label}过长，请缩短后再保存。`)
  }
  if (/[\u0000-\u001f\u007f]/.test(normalized)) {
    throw new ModelProfileInputError(`${label}包含无法使用的字符。`)
  }
  return normalized
}

function normalizeUrl(
  value: string,
  label: string,
  required: boolean,
): string {
  const normalized = normalizeBoundedText(
    value,
    label,
    MODEL_PROFILE_LIMITS.url,
    required,
  )
  if (normalized === '') return ''
  if (!isModelEndpoint(normalized, false)) {
    throw new ModelProfileInputError(
      `${label}需要填写本机助手地址或 HTTP(S) 地址，且不能包含账号或密码。`,
    )
  }
  return normalized
}

function normalizeApiKey(value: string | undefined, label: string): string {
  const normalized = value?.trim() ?? ''
  if (normalized.length > MODEL_PROFILE_LIMITS.apiKey) {
    throw new ModelProfileInputError(`${label}过长，请检查后重新粘贴。`)
  }
  if (/[\r\n\u0000]/.test(normalized)) {
    throw new ModelProfileInputError(`${label}包含换行或无法使用的字符。`)
  }
  return normalized
}

function normalizeInteger(
  value: number,
  label: string,
  maximum: number,
): number {
  if (!Number.isInteger(value) || value < 1 || value > maximum) {
    throw new ModelProfileInputError(`${label}需要填写 1–${maximum} 的整数。`)
  }
  return value
}

function normalizeOptionalInteger(
  value: number | null,
  label: string,
  maximum: number,
  minimum = 0,
): number | null {
  if (value === null) return null
  if (!Number.isInteger(value) || value < minimum || value > maximum) {
    throw new ModelProfileInputError(
      `${label}需要填写 ${minimum}–${maximum} 的整数，或留空使用默认。`,
    )
  }
  return value
}

export function normalizeModelProfileInput(
  input: ModelProfileUpsertInput,
  requireApiKey = false,
): ModelProfileUpsertInput {
  const apiKey = normalizeApiKey(input.api_key, 'API 密钥')
  const configApiKey = normalizeApiKey(input.config_api_key, '高级配置密钥')
  if (requireApiKey && apiKey === '') {
    throw new ModelProfileInputError('新配置需要填写 API 密钥。')
  }
  const requestSpeedMode = input.request_speed_mode
  if (
    requestSpeedMode !== 'automatic'
    && requestSpeedMode !== 'conservative'
    && requestSpeedMode !== 'custom'
  ) {
    throw new ModelProfileInputError('请选择有效的 AI 请求速度模式。')
  }

  const normalized: ModelProfileUpsertInput = {
    provider_id: input.provider_id,
    api_protocol: input.api_protocol,
    name: normalizeBoundedText(
      input.name,
      '配置名称',
      MODEL_PROFILE_LIMITS.name,
    ),
    base_url: normalizeUrl(input.base_url, 'API 地址', true),
    ocr_model: normalizeBoundedText(
      input.ocr_model,
      '旧版姓名识别模型',
      MODEL_PROFILE_LIMITS.model,
      false,
    ),
    grading_model: normalizeBoundedText(
      input.grading_model,
      '批改模型',
      MODEL_PROFILE_LIMITS.model,
      false,
    ),
    config_base_url: normalizeUrl(
      input.config_base_url,
      '考试配置与题库标注 API 地址',
      false,
    ),
    config_model: normalizeBoundedText(
      input.config_model,
      '考试配置与题库标注模型',
      MODEL_PROFILE_LIMITS.model,
      false,
    ),
    class_teacher_model: normalizeBoundedText(
      input.class_teacher_model ?? '',
      '班主任工作台模型',
      MODEL_PROFILE_LIMITS.model,
      false,
    ),
    request_speed_mode: requestSpeedMode,
    max_concurrent_requests: normalizeInteger(
      input.max_concurrent_requests,
      '最多同时请求数',
      MODEL_PROFILE_LIMITS.concurrentRequests,
    ),
    requests_per_minute: normalizeInteger(
      input.requests_per_minute,
      '每分钟请求数',
      MODEL_PROFILE_LIMITS.requestsPerMinute,
    ),
    max_auto_retries:
      input.max_auto_retries === undefined
        ? undefined
        : normalizeOptionalInteger(
            input.max_auto_retries,
            '允许自动重试次数',
            MODEL_PROFILE_LIMITS.maxAutoRetries,
          ),
    request_timeout_seconds:
      input.request_timeout_seconds === undefined
        ? undefined
        : normalizeOptionalInteger(
            input.request_timeout_seconds,
            '单次请求超时（秒）',
            MODEL_PROFILE_LIMITS.requestTimeoutSeconds,
            30,
          ),
  }
  if (apiKey !== '') normalized.api_key = apiKey
  if (configApiKey !== '') normalized.config_api_key = configApiKey
  return normalized
}

function requireProfilePathName(name: string): string {
  const normalized = normalizeBoundedText(
    name,
    '配置名称',
    MODEL_PROFILE_LIMITS.name,
  )
  if (/[\\/]/.test(normalized)) {
    throw new ModelProfileInputError('配置名称不能包含斜杠。')
  }
  return encodeURIComponent(normalized)
}

export const modelProfilesApi = {
  getState(signal?: AbortSignal): Promise<ModelProfilesState> {
    return apiClient.request('/api/model-profiles', {
      decode: decodeModelProfilesState,
      signal,
    })
  },

  saveProfile(
    profileName: string,
    input: ModelProfileUpsertInput,
    options: ModelProfileSaveOptions = {},
  ): Promise<ModelProfilesState> {
    const pathName = requireProfilePathName(profileName)
    const normalized = normalizeModelProfileInput(input, options.requireApiKey)
    const body: Record<string, string | number | boolean | null> = {
      provider_id: normalized.provider_id,
      api_protocol: normalized.api_protocol,
      create_only: !!options.requireApiKey,
      base_url: normalized.base_url,
      ocr_model: normalized.ocr_model,
      grading_model: normalized.grading_model,
      config_base_url: normalized.config_base_url,
      config_model: normalized.config_model,
      class_teacher_model: normalized.class_teacher_model ?? '',
      request_speed_mode: normalized.request_speed_mode,
      max_concurrent_requests: normalized.max_concurrent_requests,
      requests_per_minute: normalized.requests_per_minute,
    }
    if (normalized.max_auto_retries !== undefined) {
      body.max_auto_retries = normalized.max_auto_retries
    }
    if (normalized.request_timeout_seconds !== undefined) {
      body.request_timeout_seconds = normalized.request_timeout_seconds
    }
    if (normalized.api_key !== undefined) body.api_key = normalized.api_key
    if (normalized.config_api_key !== undefined) {
      body.config_api_key = normalized.config_api_key
    }
    return apiClient.request(`/api/model-profiles/${pathName}`, {
      method: 'PUT',
      body,
      decode: decodeModelProfilesState,
      signal: options.signal,
    })
  },

  activateProfile(
    profileName: string,
    signal?: AbortSignal,
  ): Promise<ModelProfilesState> {
    const pathName = requireProfilePathName(profileName)
    return apiClient.request(`/api/model-profiles/${pathName}/activate`, {
      method: 'POST',
      decode: decodeModelProfilesState,
      signal,
    })
  },

  deleteProfile(
    profileName: string,
    signal?: AbortSignal,
  ): Promise<ModelProfilesState> {
    const pathName = requireProfilePathName(profileName)
    return apiClient.request(`/api/model-profiles/${pathName}`, {
      method: 'DELETE',
      decode: decodeModelProfilesState,
      signal,
    })
  },

  saveTaskBindings(
    bindings: ModelTaskBindings,
    signal?: AbortSignal,
  ): Promise<ModelProfilesState> {
    for (const [role, binding] of Object.entries(bindings)) {
      if (role === 'question_generation' && !binding.profile_name && !binding.model && !binding.reasoning_effort) continue
      if (!binding.profile_name || !binding.model.trim()) {
        throw new ModelProfileInputError('请选择通用模型，并补全已分配的命题模型名称。')
      }
    }
    return apiClient.request('/api/model-profiles/routing/task-bindings', {
      method: 'PUT',
      body: bindings,
      decode: decodeModelProfilesState,
      signal,
    })
  },

  getExecutionStatus(
    profileName: string,
    signal?: AbortSignal,
  ): Promise<ModelExecutionStatus> {
    const pathName = requireProfilePathName(profileName)
    return apiClient.request(
      `/api/model-profiles/${pathName}/execution-status`,
      {
        decode: decodeModelExecutionStatus,
        signal,
      },
    )
  },
}
