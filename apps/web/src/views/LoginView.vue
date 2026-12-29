<script setup lang="ts">
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const router = useRouter()
const route = useRoute()

const form = reactive({
  external_id: '',
  name: '',
})
const loading = ref(false)

async function handleSubmit(): Promise<void> {
  loading.value = true
  try {
    await auth.login({ external_id: form.external_id, name: form.name })
    const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : '/dashboard'
    await router.push(redirect)
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="login">
    <el-card class="login-card">
      <template #header>
        <div class="login-title">
          Enterprise Dev Agent · 研发工作台
        </div>
      </template>

      <el-form
        :model="form"
        label-width="96px"
        @submit.prevent="handleSubmit"
      >
        <el-form-item label="钉钉用户 ID">
          <el-input
            v-model="form.external_id"
            placeholder="unionid 或 userid"
          />
        </el-form-item>
        <el-form-item label="姓名">
          <el-input
            v-model="form.name"
            placeholder="用于展示"
          />
        </el-form-item>
        <el-form-item>
          <el-button
            type="primary"
            :loading="loading"
            native-type="submit"
          >
            登录
          </el-button>
        </el-form-item>
      </el-form>

      <el-alert
        type="info"
        :closable="false"
        title="当前为开发模式登录，仅在 EDA_AUTH_DEV_MODE=true 时可用；钉钉免登在 P2 接入。"
      />
    </el-card>
  </div>
</template>

<style scoped>
.login {
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
}

.login-card {
  width: 420px;
}

.login-title {
  font-weight: 600;
}
</style>
