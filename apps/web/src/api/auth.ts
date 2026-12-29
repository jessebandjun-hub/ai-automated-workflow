import http from '@/api/http'
import type { CurrentUser, TokenResponse } from '@/types/api'

export interface LoginPayload {
  external_id: string
  name: string
}

export async function login(payload: LoginPayload): Promise<TokenResponse> {
  const { data } = await http.post<TokenResponse>('/auth/login', payload)
  return data
}

export async function fetchCurrentUser(): Promise<CurrentUser> {
  const { data } = await http.get<CurrentUser>('/auth/me')
  return data
}
