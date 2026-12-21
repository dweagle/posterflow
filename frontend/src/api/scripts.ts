import type { AvailableScripts, HookConfigInput, HookSettings, HooksSaved, LabeledHook, ScriptLogging } from './generated/apiTypes'
import { api } from './typedApi'

// A hook with its job's name, as the backend answers it
export type HookConfig = LabeledHook

export const getAvailableScripts = (): Promise<AvailableScripts> => api('GET /api/scripts/available')

export const getHooks = (): Promise<HookSettings> => api('GET /api/scripts/hooks')

export const saveHooks = (hooks: Record<string, HookConfigInput>): Promise<HooksSaved> =>
  api('PUT /api/scripts/hooks', { body: { hooks } })

export const getScriptLogging = (): Promise<ScriptLogging> => api('GET /api/scripts/logging')

export const setScriptLogging = (enabled: boolean): Promise<ScriptLogging> =>
  api('PUT /api/scripts/logging', { body: { enabled } })
