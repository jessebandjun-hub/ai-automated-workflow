<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'

import { listProjects, registerProject } from '@/api/projects'
import type { Project } from '@/types/project'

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
  projectYaml.value = ''
  registerVisible.value = true
}

async function submitRegister(): Promise<void> {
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
    width="720px"
  >
    <el-alert
      type="info"
      :closable="false"
      title="提交 project.yaml 后进入待审核，管理员审核通过后才生效。凭证不要写入配置。"
    />
    <el-input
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
