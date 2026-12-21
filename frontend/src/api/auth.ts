import type { AuthActionResult, AuthStatus, VerifyResult } from './generated/apiTypes'
import { api } from './typedApi'

export const getAuthStatus = async (): Promise<AuthStatus> => api('GET /api/auth/status')

export const verifyPassword = async (password: string): Promise<VerifyResult> =>
  api('POST /api/auth/verify', { body: { password } })

export const setAppPassword = async (currentPassword: string, newPassword: string): Promise<AuthActionResult> =>
  api('POST /api/auth/set', { body: { current_password: currentPassword, new_password: newPassword } })

export const clearAppPassword = async (currentPassword: string): Promise<AuthActionResult> =>
  api('POST /api/auth/clear', { body: { current_password: currentPassword } })
