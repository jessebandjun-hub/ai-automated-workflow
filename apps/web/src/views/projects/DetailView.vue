<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  addMember,
  fetchContextStatus,
  fetchProject,
  listConfigVersions,
  listMembers,
  reindexProject,
  reviewProjectConfig,
  submitProjectConfig,
  syncProject,
} from '@/api/projects'
import { useAuthStore } from '@/stores/auth'
import type { ConfigVersion, ContextStatus, Project, ProjectMember, ProjectRole } from '@/types/project'

const route = useRoute()
const auth = useAuthStore()

const projectId = computed(() => String(route.params.projectId ?? ''))
const isPlatformAdmin = computed(() => auth.user?.platform_role === 'platform_admin')

const loading = ref(false)
const project = ref<Project | null>(null)
const versions = ref<ConfigVersion[]>([])
const members = ref<ProjectMember[]>([])
const contextStatus = ref<ContextStatus | null>(null)
const syncing = ref(false)

const configVisible = ref(false)
const configSubmitting = ref(false)
const configYaml = ref('')

const memberVisible = ref(false)
const memberSubmitting = ref(false)
const memberForm = reactive<{ external_id: string; name: string; role: ProjectRole }>({
  external_id: '',
  name: '',
  role: 'developer',
})

const roleOptions: ProjectRole[] = ['maintainer', 'approver', 'developer', 'viewer']

const latestYaml = computed(() => versions.value[0]?.project_yaml ?? '')

async function loadProject(): Promise<void> {
  project.value = await fetchProject(projectId.value)
}

async function loadVersions(): Promise<void> {
  versions.value = await listConfigVersions(projectId.value)
}

async function loadMembers(): Promise<void> {
  members.value = await listMembers(projectId.value)
}

async function loadContext(): Promise<void> {
  contextStatus.value = await fetchContextStatus(projectId.value)
}

async function loadAll(): Promise<void> {
  loading.value = true
  try {
    await Promise.all([loadProject(), loadVersions(), loadMembers(), loadContext()])
  } finally {
    loading.value = false
  }
}

function openConfigDialog(): void {
  configYaml.value = latestYaml.value
  configVisible.value = true
}

async function submitConfig(): Promise<void> {
  if (!configYaml.value.trim()) {
    ElMessage.warning('请填写 project.yaml')
    return
  }
  configSubmitting.value = true
  try {
    const version = await submitProjectConfig(projectId.value, configYaml.value)
    configVisible.value = false
    ElMessage.success(`配置 v${version.version} 已提交，等待管理员审核`)
    await Promise.all([loadProject(), loadVersions()])
  } finally {
    configSubmitting.value = false
  }
}

async function handleReview(version: ConfigVersion, decision: 'approve' | 'reject'): Promise<void> {
  let comment: string | undefined
  if (decision === 'reject') {
    const result = await ElMessageBox.prompt('请填写驳回原因', `驳回配置 v${version.version}`, {
      confirmButtonText: '驳回',
      cancelButtonText: '取消',
      inputPattern: /\S+/,
      inputErrorMessage: '驳回原因不能为空',
    })
    comment = result.value
  }
  await reviewProjectConfig(projectId.value, { version: version.version, decision, comment })
  ElMessage.success(decision === 'approve' ? `配置 v${version.version} 已生效` : `配置 v${version.version} 已驳回`)
  await Promise.all([loadProject(), loadVersions()])
}

let timer: number | undefined
let disposed = false
onUnmounted(() => {
  disposed = true
  window.clearTimeout(timer)
})

async function handleSync(full: boolean): Promise<void> {
  if (syncing.value) return
  syncing.value = true
  try {
    const result = full ? await reindexProject(projectId.value) : await syncProject(projectId.value)
    ElMessage.info(`已受理 ${result.commit.slice(0, 12)}，正在同步索引`)
    const deadline = Date.now() + 120000
    async function poll(): Promise<void> {
      if (disposed) return
      try {
        await loadContext()
        if (disposed) return
        const job = contextStatus.value?.sync
        if (job?.id === result.sync_id && job.status !== 'running') {
          if (job.status === 'succeeded') ElMessage.success('索引已更新')
          else ElMessage.error('索引未完成，请检查索引状态后重试')
        } else if (Date.now() < deadline) {
          timer = window.setTimeout(poll, 2500)
          return
        } else ElMessage.warning('尚未收到完成结果，稍后请刷新项目状态')
      } catch {
        // 请求错误已由统一拦截器提示，停止轮询。
      }
      syncing.value = false
    }
    await poll()
  } catch {
    syncing.value = false
  }
}

function openMemberDialog(): void {
  memberForm.external_id = ''
  memberForm.name = ''
  memberForm.role = 'developer'
  memberVisible.value = true
}

async function submitMember(): Promise<void> {
  if (!memberForm.external_id.trim()) {
    ElMessage.warning('请填写成员标识')
    return
  }
  memberSubmitting.value = true
  try {
    await addMember(projectId.value, {
      external_id: memberForm.external_id,
      role: memberForm.role,
      name: memberForm.name || undefined,
    })
    memberVisible.value = false
    ElMessage.success('成员已添加')
    await loadMembers()
  } finally {
    memberSubmitting.value = false
  }
}

onMounted(loadAll)
</script>

<template>
  <div
    v-loading="loading"
    class="detail"
  >
    <el-card v-if="project">
      <template #header>
        <div class="header">
          <div class="title">
            {{ project.name }}
            <el-tag
              class="tag"
              :type="project.config_status === 'active' ? 'success' : 'warning'"
            >
              {{ project.config_status }}
            </el-tag>
            <el-tag
              v-if="project.pending_version"
              class="tag"
              type="warning"
            >
              待审核 v{{ project.pending_version }}
            </el-tag>
          </div>
          <div class="actions">
            <el-button @click="loadAll">
              刷新
            </el-button>
            <el-button
              :loading="syncing"
              @click="handleSync(false)"
            >
              同步并增量索引
            </el-button>
            <el-button
              :loading="syncing"
              type="warning"
              @click="handleSync(true)"
            >
              全量重建索引
            </el-button>
          </div>
        </div>
      </template>

      <el-descriptions
        :column="2"
        border
      >
        <el-descriptions-item label="项目标识">
          {{ project.project_id }}
        </el-descriptions-item>
        <el-descriptions-item label="默认分支">
          {{ project.default_branch }}
        </el-descriptions-item>
        <el-descriptions-item label="仓库地址">
          {{ project.repository_url }}
        </el-descriptions-item>
        <el-descriptions-item label="受保护分支">
          {{ project.protected_branches.join('、') || '-' }}
        </el-descriptions-item>
        <el-descriptions-item label="隐私级别">
          {{ project.privacy_level }}
        </el-descriptions-item>
        <el-descriptions-item label="生效配置版本">
          v{{ project.config_version }}
        </el-descriptions-item>
        <el-descriptions-item
          label="描述"
          :span="2"
        >
          {{ project.description || '-' }}
        </el-descriptions-item>
      </el-descriptions>
    </el-card>

    <el-card class="section">
      <el-tabs>
        <el-tab-pane label="配置版本与审核">
          <div class="toolbar">
            <el-button
              type="primary"
              @click="openConfigDialog"
            >
              提交配置变更
            </el-button>
            <span class="hint">任何字段变更都需重新审核，审核通过前已生效配置不变。</span>
          </div>
          <el-table
            :data="versions"
            border
          >
            <el-table-column
              prop="version"
              label="版本"
              width="90"
            >
              <template #default="{ row }">
                v{{ row.version }}
              </template>
            </el-table-column>
            <el-table-column
              prop="review_decision"
              label="审核结论"
              width="120"
            >
              <template #default="{ row }">
                <el-tag
                  :type="row.review_decision === 'approved' ? 'success' : row.review_decision === 'rejected' ? 'danger' : 'warning'"
                >
                  {{ row.review_decision }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column
              prop="submitted_by"
              label="提交人"
              min-width="140"
            />
            <el-table-column
              prop="reviewed_by"
              label="审核人"
              min-width="140"
            />
            <el-table-column
              prop="review_comment"
              label="审核意见"
              min-width="180"
              show-overflow-tooltip
            />
            <el-table-column
              prop="created_at"
              label="提交时间"
              min-width="180"
            />
            <el-table-column
              label="操作"
              width="170"
              fixed="right"
            >
              <template #default="{ row }">
                <template v-if="isPlatformAdmin && row.review_decision === 'pending'">
                  <el-button
                    link
                    type="primary"
                    @click="handleReview(row, 'approve')"
                  >
                    通过
                  </el-button>
                  <el-button
                    link
                    type="danger"
                    @click="handleReview(row, 'reject')"
                  >
                    驳回
                  </el-button>
                </template>
                <span v-else>-</span>
              </template>
            </el-table-column>
          </el-table>
        </el-tab-pane>

        <el-tab-pane label="成员">
          <div class="toolbar">
            <el-button
              type="primary"
              @click="openMemberDialog"
            >
              添加成员
            </el-button>
          </div>
          <el-table
            :data="members"
            border
          >
            <el-table-column
              prop="external_id"
              label="成员标识"
              min-width="160"
            />
            <el-table-column
              prop="name"
              label="姓名"
              min-width="140"
            />
            <el-table-column
              prop="role"
              label="角色"
              width="120"
            />
            <el-table-column
              prop="created_at"
              label="加入时间"
              min-width="180"
            />
          </el-table>
        </el-tab-pane>

        <el-tab-pane label="上下文与索引">
          <el-alert
            v-if="contextStatus?.sync && contextStatus.sync.status !== 'succeeded'"
            :closable="false"
            :type="contextStatus.sync.status === 'running' ? 'info' : 'error'"
            :title="contextStatus.sync.status === 'running' ? '已提交索引请求，等待 Worker 完成' : '上次索引未完成，请检查分支或重新同步'"
          />
          <el-descriptions
            v-if="contextStatus"
            :column="3"
            border
          >
            <el-descriptions-item label="基线分支">
              {{ contextStatus.branch }}
            </el-descriptions-item>
            <el-descriptions-item label="文档数">
              {{ contextStatus.document_count }}
            </el-descriptions-item>
            <el-descriptions-item label="最后同步时间">
              {{ contextStatus.last_synced_at ?? '-' }}
            </el-descriptions-item>
          </el-descriptions>
          <el-table
            :data="contextStatus?.indexes ?? []"
            border
            class="section"
          >
            <el-table-column
              prop="index_type"
              label="索引"
              width="120"
            />
            <el-table-column
              prop="version"
              label="版本"
              min-width="180"
            />
            <el-table-column
              prop="commit"
              label="Commit"
              min-width="160"
              show-overflow-tooltip
            />
            <el-table-column
              label="状态"
              width="120"
            >
              <template #default="{ row }">
                <el-tag
                  :type="row.status === 'succeeded' ? 'success' : row.status === 'failed' ? 'danger' : 'warning'"
                >
                  {{ row.status }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column
              prop="attempt"
              label="尝试次数"
              width="100"
            />
            <el-table-column
              prop="finished_at"
              label="完成时间"
              min-width="180"
            />
            <el-table-column
              prop="error_message"
              label="错误"
              min-width="200"
              show-overflow-tooltip
            />
          </el-table>
        </el-tab-pane>

        <el-tab-pane label="生效配置">
          <pre class="config">{{ JSON.stringify(project, null, 2) }}</pre>
        </el-tab-pane>
      </el-tabs>
    </el-card>

    <el-dialog
      v-model="configVisible"
      title="提交配置变更"
      width="720px"
    >
      <el-input
        v-model="configYaml"
        type="textarea"
        :rows="18"
      />
      <template #footer>
        <el-button @click="configVisible = false">
          取消
        </el-button>
        <el-button
          type="primary"
          :loading="configSubmitting"
          @click="submitConfig"
        >
          提交审核
        </el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="memberVisible"
      title="添加成员"
      width="480px"
    >
      <el-form
        :model="memberForm"
        label-width="96px"
      >
        <el-form-item label="成员标识">
          <el-input
            v-model="memberForm.external_id"
            placeholder="钉钉 unionid / userid"
          />
        </el-form-item>
        <el-form-item label="姓名">
          <el-input v-model="memberForm.name" />
        </el-form-item>
        <el-form-item label="角色">
          <el-select v-model="memberForm.role">
            <el-option
              v-for="role in roleOptions"
              :key="role"
              :label="role"
              :value="role"
            />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="memberVisible = false">
          取消
        </el-button>
        <el-button
          type="primary"
          :loading="memberSubmitting"
          @click="submitMember"
        >
          添加
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.detail {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.title {
  font-size: 16px;
  font-weight: 600;
}

.tag {
  margin-left: 8px;
}

.actions {
  display: flex;
  gap: 8px;
}

.section {
  margin-top: 4px;
}

.toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
}

.hint {
  color: #909399;
  font-size: 12px;
}

.config {
  margin: 0;
  max-height: 480px;
  overflow: auto;
  font-size: 12px;
}
</style>
