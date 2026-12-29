export interface CurrentUser {
  user_id: string
  external_id: string
  name: string
  platform_role: string
}

export interface TokenResponse {
  access_token: string
  token_type: string
  expires_in: number
  user: CurrentUser
}

export interface ErrorDetail {
  code: string
  message: string
  details: Record<string, unknown>
  request_id: string | null
  retryable: boolean
}

export interface ErrorResponse {
  error: ErrorDetail
}

export interface Page<T> {
  total: number
  page: number
  page_size: number
  items: T[]
}
