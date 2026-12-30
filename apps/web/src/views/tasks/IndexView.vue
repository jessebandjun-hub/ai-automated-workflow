<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { listProjects } from '@/api/projects'
import { changeTask, createTask, enabledModels, labels, listTasks, type ModelOption, type Task } from '@/api/tasks'
import { useAuthStore } from '@/stores/auth'
import type { Project } from '@/types/project'

const router = useRouter()
const auth = useAuthStore()
const page = ref(1)
const total = ref(0)
const status = ref('')
const tasks = ref<Task[]>([])
const projects = ref<Project[]>([])
const project = ref('')
const models = ref<ModelOption[]>([])
const modelWarning = computed(() => {
  if (!models.value.length) return '尚未启用分析模型。请管理员在模型配置中启用 high 档模型后重新打开此窗口。'
  const selected = projects.value.find(p => p.project_id === project.value)
  if (selected?.privacy_level === 'no_egress' && !models.value.some(m => m.local)) {
    return '此项目仅允许本地分析，请先配置本地 high 档模型。'
  }
  return ''
})
const text = ref('')
const loading = ref(false)
const failed = ref(false)
const submitting = ref(false)
const open = ref(false)
const loadingProjects = ref(false)
let requestId = 0
let eventId = ''
let previousInput = ''

async function load(next = 1) {
  const id = ++requestId
  loading.value = true
  failed.value = false
  try {
    const result = await listTasks(next, status.value)
    if (id !== requestId) return
    page.value = next
    tasks.value = result.items
    total.value = result.total
  } catch {
    if (id === requestId) failed.value = true
  } finally {
    if (id === requestId) loading.value = false
  }
}

function canCreateTask(project: Project): boolean {
  return auth.user?.platform_role === 'platform_admin' || project.roles.some(role => role === 'maintainer' || role === 'developer')
}

function newEventId(): string {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  // 非 HTTPS 内网地址下 randomUUID 不可用，降级为 getRandomValues 生成 UUID v4
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 0x0f) | 0x40
  bytes[8] = (bytes[8] & 0x3f) | 0x80
  const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
}

async function compose() {
  open.value = true
  loadingProjects.value = true
  try {
    if (!auth.user) await auth.loadCurrentUser().catch(() => undefined)
    models.value = []
    models.value = await enabledModels()
    const options: Project[] = []
    for (let n = 1; ; n++) {
      const result = await listProjects({ page: n, page_size: 100, status: 'active' })
      options.push(...result.items.filter(p => p.config_status === 'active' && p.status === 'active' && canCreateTask(p)))
      if (n * 100 >= result.total) break
    }
    projects.value = options
    if (!options.some(p => p.project_id === project.value)) project.value = options.length === 1 ? options[0].project_id : ''
  } finally {
    loadingProjects.value = false
  }
}

async function submit() {
  if (submitting.value || loadingProjects.value || modelWarning.value || !project.value || !text.value.trim()) return
  submitting.value = true
  try {
    const input = JSON.stringify([project.value, text.value.trim()])
    if (input !== previousInput) {
      eventId = newEventId()
      previousInput = input
    }
    const task = await createTask(project.value, text.value.trim(), eventId)
    // 创建成功后即使启动失败，也跳转到同一任务，避免用户重复创建。
    try {
      if (task.status === 'created') await changeTask(task.task_no, 'start')
    } finally {
      await router.push(`/tasks/${task.task_no}`)
    }
  } finally {
    submitting.value = false
  }
}

onMounted(() => load())
</script>

<template>
  <section class="desk">
    <div class="toolbar">
      <el-select
        v-model="status"
        placeholder="全部状态"
        clearable
        style="width: 160px"
        @change="load()"
      >
        <el-option
          v-for="(label, key) in labels"
          :key="key"
          :label="label"
          :value="key"
        />
      </el-select>
      <el-button @click="load(page)">
        刷新
      </el-button>
      <el-button
        type="primary"
        class="new"
        @click="compose"
      >
        ＋ 新建任务
      </el-button>
    </div>
    <el-alert
      v-if="failed"
      title="列表加载失败，请刷新重试"
      type="error"
      :closable="false"
    />
    <el-table
      v-else
      v-loading="loading"
      :data="tasks"
      empty-text="暂无匹配的任务，可新建任务或切换筛选条件"
    >
      <el-table-column
        label="任务"
        min-width="260"
      >
        <template #default="{ row }">
          <router-link
            :to="`/tasks/${row.task_no}`"
            class="task-link"
          >
            <code>{{ row.task_no }}</code>{{ row.title }}
          </router-link>
        </template>
      </el-table-column>
      <el-table-column
        prop="project_name"
        label="项目"
        min-width="130"
      />
      <el-table-column
        label="当前阶段"
        width="125"
      >
        <template #default="{ row }">
          {{ labels[row.status] || row.status }}
        </template>
      </el-table-column>
      <el-table-column
        label="最后更新"
        width="190"
      >
        <template #default="{ row }">
          {{ new Date(row.updated_at).toLocaleString() }}
        </template>
      </el-table-column>
    </el-table>
    <el-pagination
      v-if="total > 20"
      :current-page="page"
      :page-size="20"
      :total="total"
      layout="prev, pager, next"
      @current-change="load"
    />
    <el-dialog
      v-model="open"
      title="新建研发任务"
      width="min(560px, 94vw)"
      :close-on-click-modal="false"
    >
      <el-form
        label-position="top"
        @submit.prevent="submit"
      >
        <el-form-item label="项目">
          <el-select
            v-model="project"
            filterable
            :loading="loadingProjects"
            placeholder="选择已生效的项目"
          >
            <el-option
              v-for="p in projects"
              :key="p.project_id"
              :value="p.project_id"
              :label="p.name"
            />
          </el-select>
          <router-link
            v-if="!loadingProjects && !projects.length"
            to="/projects"
          >
            暂无可用项目（需要维护者或开发者角色），前往项目管理
          </router-link>
        </el-form-item>
        <el-form-item label="要解决什么问题？">
          <el-input
            v-model="text"
            type="textarea"
            :rows="6"
            placeholder="描述现象、预期和已知线索。第一行将作为标题。"
          />
        </el-form-item>
        <el-alert
          v-if="!loadingProjects && modelWarning"
          type="warning"
          :closable="false"
          :title="modelWarning"
        />
        <el-button
          type="primary"
          native-type="submit"
          :loading="submitting"
          :disabled="loadingProjects || !!modelWarning || !project || !text.trim()"
        >
          创建并开始分析
        </el-button>
      </el-form>
    </el-dialog>
  </section>
</template>

<style scoped>
.desk { background: white; padding: 24px; border: 1px solid #dce4e6; border-radius: 8px; }
.toolbar { display: flex; align-items: center; gap: 8px; margin-bottom: 20px; }
.toolbar .new { margin-left: auto; }
.task-link { display: flex; gap: 14px; text-decoration: none; color: #153341; padding: 8px 0; }
.task-link:hover { color: #007860; text-decoration: underline; }
code { color: #63777f; white-space: nowrap; }
.el-pagination { justify-content: flex-end; margin-top: 18px; }
</style>
