import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { fetchCurrentUser, login as loginApi, type LoginPayload } from '@/api/auth'
import { tokenStorage } from '@/api/http'
import type { CurrentUser } from '@/types/api'

export const useAuthStore = defineStore('auth', () => {
  const token = ref<string | null>(tokenStorage.get())
  const user = ref<CurrentUser | null>(null)

  const isAuthenticated = computed(() => token.value !== null)

  async function login(payload: LoginPayload): Promise<void> {
    const response = await loginApi(payload)
    token.value = response.access_token
    user.value = response.user
    tokenStorage.set(response.access_token)
  }

  async function loadCurrentUser(): Promise<void> {
    user.value = await fetchCurrentUser()
  }

  function logout(): void {
    token.value = null
    user.value = null
    tokenStorage.clear()
  }

  return { token, user, isAuthenticated, login, loadCurrentUser, logout }
})
