import axios, { type AxiosError, type AxiosInstance } from 'axios'
import { ElMessage } from 'element-plus'

import type { ErrorResponse } from '@/types/api'

const TOKEN_KEY = 'eda_access_token'

export const tokenStorage = {
  get(): string | null {
    return localStorage.getItem(TOKEN_KEY)
  },
  set(token: string): void {
    localStorage.setItem(TOKEN_KEY, token)
  },
  clear(): void {
    localStorage.removeItem(TOKEN_KEY)
  },
}

const http: AxiosInstance = axios.create({
  baseURL: '/api/v1',
  timeout: 30_000,
})

http.interceptors.request.use((config) => {
  const token = tokenStorage.get()
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

http.interceptors.response.use(
  (response) => response,
  (error: AxiosError<ErrorResponse>) => {
    const detail = error.response?.data?.error
    const status = error.response?.status

    if (status === 401) {
      tokenStorage.clear()
      if (window.location.pathname !== '/login') {
        window.location.assign('/login')
      }
    }

    ElMessage.error(detail ? `${detail.message}（${detail.code}）` : '网络异常，请稍后重试')
    return Promise.reject(error)
  },
)

export default http
