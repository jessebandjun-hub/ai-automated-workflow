<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { RouterView, useRoute, useRouter } from 'vue-router'

import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const menus = [
  { path: '/tasks', title: '研发任务' },
  { path: '/approvals', title: '审批中心' },
  { path: '/projects', title: '项目管理' },
]

const activePath = computed(() => `/${route.path.split('/')[1]}`)
const pageTitle = computed(() => String(route.meta.title ?? ''))

onMounted(() => {
  if (!auth.user) {
    auth.loadCurrentUser().catch(() => auth.logout())
  }
})

function handleLogout(): void {
  auth.logout()
  void router.push('/login')
}
</script>

<template>
  <el-container class="layout">
    <el-aside
      width="220px"
      class="aside"
    >
      <div class="brand">
        Enterprise Dev Agent
      </div>
      <el-menu
        :default-active="activePath"
        router
      >
        <el-menu-item
          v-for="menu in menus"
          :key="menu.path"
          :index="menu.path"
        >
          {{ menu.title }}
        </el-menu-item>
      </el-menu>
    </el-aside>

    <el-container>
      <el-header class="header">
        <span class="title">{{ pageTitle }}</span>
        <div class="user">
          <span>{{ auth.user?.name ?? '未登录' }}</span>
          <el-button
            link
            type="primary"
            @click="handleLogout"
          >
            退出
          </el-button>
        </div>
      </el-header>
      <el-main>
        <RouterView :key="route.path" />
      </el-main>
    </el-container>
  </el-container>
</template>

<style scoped>
.layout {
  height: 100%;
  --el-color-primary: #106956;
  --el-color-primary-light-3: #278572;
  --el-color-primary-light-9: #eef8f6;
}

@media (max-width: 760px) {
  .layout { flex-direction: column; }
  .layout .aside { width: 100%; flex-shrink: 0; }
  .brand { display: none; }
  .el-menu { display: flex; justify-content: space-evenly; }
  .el-main { padding: 8px; }
}

.aside {
  background-color: #fff;
  border-right: 1px solid #e4e7ed;
}

.brand {
  height: 56px;
  display: flex;
  align-items: center;
  padding: 0 20px;
  font-weight: 600;
  border-bottom: 1px solid #e4e7ed;
}

.header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  background-color: #fff;
  border-bottom: 1px solid #e4e7ed;
}

.title {
  font-size: 16px;
  font-weight: 600;
}

.user {
  display: flex;
  align-items: center;
  gap: 12px;
}
</style>
