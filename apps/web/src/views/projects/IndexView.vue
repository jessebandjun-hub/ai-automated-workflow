<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'

import { listProjects, registerProject } from '@/api/projects'
import type { Project } from '@/types/project'
import { useAuthStore } from '@/stores/auth'

const router = useRouter()

const loading = ref(false)
const projects = ref<Project[]>([])
const total = ref(0)

const filters = reactive({
  keyword: '',
  status: '',
  page: 1,
  page_size: 20,
})

const statusOptions = [
  { label: '全部状态', value: '' },
  { label: '待审核', value: 'pending_review' },
  { label: '已生效', value: 'active' },
  { label: '已停用', value: 'disabled' },
]

const registerVisible = ref(false)
const registering = ref(false)
const projectYaml = ref('')
const auth = useAuthStore()
const advanced = ref(false)
const repo = reactive({ url: '', branch: 'main', id: '', name: '', approver: '' })

function inferRepository() {
  const name = repo.url.trim().split(/[/:]/).pop()?.replace(/\.git$/, '') ?? ''
  if (!repo.name) repo.name = name
  if (!repo.id) repo.id = name.toLowerCase().replace(/[^a-z0-9-]+/g, '-').slice(0, 64)
}

function generateYaml() {
  const quote = JSON.stringify
  const owner = auth.user?.external_id
  return [
    'project:', `  id: ${quote(repo.id.trim())}`, `  name: ${quote(repo.name.trim())}`,
    'repository:', `  url: ${quote(repo.url.trim())}`, `  default_branch: ${quote(repo.branch.trim())}`,
    'owners:', `  maintainers: ${quote(owner ? [owner] : [])}`,
    `  approvers: ${quote(repo.approver.trim() ? [repo.approver.trim()] : [])}`,
    'context:', '  documents: ["README.md", "docs/**/*.md"]', '  code_include: ["src/**", "apps/**", "packages/**", "services/**", "tests/**"]',
    '  ignore: ["node_modules", "dist", ".env", "secrets"]',
    'privacy_level: no_egress',
  ].join('\n')
}

function toggleAdvanced() {
  if (!advanced.value) projectYaml.value = generateYaml()
  advanced.value = !advanced.value
}

async function load(): Promise<void> {
  loading.value = true
  try {
    const data = await listProjects({
      page: filters.page,
      page_size: filters.page_size,
      status: filters.status || undefined,
      keyword: filters.keyword || undefined,
    })
    projects.value = data.items
    total.value = data.total
  } finally {
    loading.value = false
  }
}

function handleSearch(): void {
  filters.page = 1
  void load()
}

function handlePageChange(page: number): void {
  filters.page = page
  void load()
}

function openDetail(row: Project): void {
  void router.push(`/projects/${row.project_id}`)
}

function openRegister(): void {
  Object.assign(repo, { url: '', branch: 'main', id: '', name: '', approver: '' })
  projectYaml.value = ''
  advanced.value = false
  registerVisible.value = true
}

async function submitRegister(): Promise<void> {
  if (!advanced.value) {
    if (!auth.user || !repo.url.trim() || !repo.branch.trim() || !repo.name.trim() || !/^[a-z0-9-]{3,64}$/.test(repo.id)) {
      ElMessage.warning('请填写仓库、分支、名称和有效的项目标识')
      return
    }
    projectYaml.value = generateYaml()
  }
  if (!projectYaml.value.trim()) {
    ElMessage.warning('请填写 project.yaml')
    return
  }
  registering.value = true
  try {
    const project = await registerProject(projectYaml.value)
    registerVisible.value = false
    ElMessage.success(`项目 ${project.project_id} 已提交，等待管理员审核`)
    await load()
  } finally {
    registering.value = false
  }
}

onMounted(load)
</script>

<template>
  <el-card>
    <template #header>
      <div class="toolbar">
        <el-input
          v-model="filters.keyword"
          class="keyword"
          clearable
          placeholder="按项目标识或名称搜索"
          @keyup.enter="handleSearch"
        />
        <el-select
          v-model="filters.status"
          class="status"
          @change="handleSearch"
        >
          <el-option
            v-for="option in statusOptions"
            :key="option.value"
            :label="option.label"
            :value="option.value"
          />
        </el-select>
        <el-button
          :loading="loading"
          @click="handleSearch"
        >
          查询
        </el-button>
        <el-button
          type="primary"
          @click="openRegister"
        >
          注册项目
        </el-button>
      </div>
    </template>

    <el-table
      v-loading="loading"
      :data="projects"
      border
    >
      <el-table-column
        prop="project_id"
        label="项目标识"
        min-width="140"
      />
      <el-table-column
        prop="name"
        label="名称"
        min-width="160"
      />
      <el-table-column
        prop="repository_url"
        label="仓库地址"
        min-width="240"
        show-overflow-tooltip
      />
      <el-table-column
        prop="default_branch"
        label="默认分支"
        width="120"
      />
      <el-table-column
        prop="config_version"
        label="配置版本"
        width="100"
      />
      <el-table-column
        label="配置状态"
        width="120"
      >
        <template #default="{ row }">
          <el-tag :type="row.config_status === 'active' ? 'success' : 'warning'">
            {{ row.config_status }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column
        label="待审核版本"
        width="120"
      >
        <template #default="{ row }">
          <el-tag
            v-if="row.pending_version"
            type="warning"
          >
            v{{ row.pending_version }}
          </el-tag>
          <span v-else>-</span>
        </template>
      </el-table-column>
      <el-table-column
        label="操作"
        width="100"
        fixed="right"
      >
        <template #default="{ row }">
          <el-button
            link
            type="primary"
            @click="openDetail(row)"
          >
            详情
          </el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-pagination
      class="pagination"
      layout="total, prev, pager, next"
      :current-page="filters.page"
      :page-size="filters.page_size"
      :total="total"
      @current-change="handlePageChange"
    />
  </el-card>

  <el-dialog
    v-model="registerVisible"
    title="注册项目"
    width="min(680px, 96vw)"
  >
    <el-alert
      type="info"
      :closable="false"
      title="管理员审核后生效。默认仅使用本地模型，不要在地址或配置中填写凭证。"
    />
    <el-button
      link
      type="primary"
      class="yaml"
      @click="toggleAdvanced"
    >
      {{ advanced ? '返回表单（放弃手动修改）' : '查看并编辑高级 YAML' }}
    </el-button>
    <el-form
      v-if="!advanced"
      label-position="top"
      class="yaml"
      @submit.prevent="submitRegister"
    >
      <el-form-item label="GitLab 仓库地址">
        <el-input
          v-model="repo.url"
          placeholder="https://gitlab.example.com/group/repo.git"
          @blur="inferRepository"
        />
      </el-form-item>
      <el-form-item label="默认分支">
        <el-input v-model="repo.branch" />
      </el-form-item>
      <el-form-item label="项目名称">
        <el-input v-model="repo.name" />
      </el-form-item>
      <el-form-item label="项目标识（3–64 个小写字母、数字或短横线）">
        <el-input
          v-model="repo.id"
          maxlength="64"
        />
      </el-form-item>
      <el-form-item label="方案审批人 ID（可选）">
        <el-input
          v-model="repo.approver"
          placeholder="留空时由平台管理员审批"
        />
      </el-form-item>
      <small>你将成为项目维护者。默认分析 src、apps、packages、services 和 tests，其他目录请编辑高级 YAML。</small>
    </el-form>
    <el-input
      v-else
      v-model="projectYaml"
      class="yaml"
      type="textarea"
      :rows="16"
      placeholder="project:&#10;  id: project-a&#10;  name: 运营管理平台&#10;repository:&#10;  url: https://gitlab.example.com/group/project-a.git&#10;  default_branch: develop"
    />
    <template #footer>
      <el-button @click="registerVisible = false">
        取消
      </el-button>
      <el-button
        type="primary"
        :loading="registering"
        @click="submitRegister"
      >
        提交审核
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
}

.keyword {
  width: 280px;
}

.status {
  width: 160px;
}

.pagination {
  margin-top: 16px;
  justify-content: flex-end;
}

.yaml {
  margin-top: 12px;
}
</style>
