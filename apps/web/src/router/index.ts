import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'

import AppLayout from '@/layout/AppLayout.vue'
import { tokenStorage } from '@/api/http'

const routes: RouteRecordRaw[] = [
  {
    path: '/login',
    name: 'login',
    component: () => import('@/views/LoginView.vue'),
    meta: { public: true, title: '登录' },
  },
  {
    path: '/',
    component: AppLayout,
    redirect: '/dashboard',
    children: [
      {
        path: 'dashboard',
        name: 'dashboard',
        redirect: '/tasks',
      },
      {
        path: 'projects',
        name: 'projects',
        component: () => import('@/views/projects/IndexView.vue'),
        meta: { title: '项目管理' },
      },
      {
        path: 'projects/:projectId',
        name: 'project-detail',
        component: () => import('@/views/projects/DetailView.vue'),
        meta: { title: '项目详情' },
      },
      {
        path: 'tasks',
        name: 'tasks',
        component: () => import('@/views/tasks/IndexView.vue'),
        meta: { title: '任务列表' },
      },
      {
        path: 'tasks/:taskNo',
        name: 'task-detail',
        component: () => import('@/views/tasks/DetailView.vue'),
        meta: { title: '任务详情' },
      },
      {
        path: 'approvals',
        name: 'approvals',
        component: () => import('@/views/approvals/IndexView.vue'),
        meta: { title: '审批中心' },
      },
      {
        path: 'agents',
        name: 'agents',
        component: () => import('@/views/agents/IndexView.vue'),
        meta: { title: 'Agent 管理' },
      },
      {
        path: 'analytics',
        name: 'analytics',
        component: () => import('@/views/analytics/IndexView.vue'),
        meta: { title: '效能分析' },
      },
    ],
  },
  { path: '/:pathMatch(.*)*', redirect: '/dashboard' },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.beforeEach((to) => {
  const authenticated = tokenStorage.get() !== null
  if (to.meta.public) {
    return authenticated ? { path: '/dashboard' } : true
  }
  return authenticated ? true : { path: '/login', query: { redirect: to.fullPath } }
})

export default router
