<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { decide, fetchApproval, listPending, type ApprovalDetail, type ApprovalRow } from '@/api/tasks'

const rows = ref<ApprovalRow[]>([])
const selected = ref<ApprovalRow>()
const detail = ref<ApprovalDetail>()
const plan = computed(() => detail.value?.solution.solution)
const offset = ref(0)
const loading = ref(false)
const busy = ref(false)
const open = ref(false)
const comment = ref('')
const error = ref(false)

async function load(start = 0) {
  if (loading.value) return
  error.value = false
  loading.value = true
  try {
    const result = await listPending(start)
    offset.value = result.length || !start ? start : start - 20
    rows.value = offset.value === start ? result : await listPending(offset.value)
  } catch {
    error.value = true
  } finally {
    loading.value = false
  }
}

async function review(row: ApprovalRow) {
  if (busy.value) return
  busy.value = true
  try {
    detail.value = await fetchApproval(row.id)
    selected.value = row
    comment.value = ''
    open.value = true
  } finally {
    busy.value = false
  }
}

async function submit(action: 'approve' | 'reject') {
  if (!detail.value || busy.value) return
  const { id, solution_version: version } = detail.value.approval
  if (action === 'approve') {
    const ok = await ElMessageBox.confirm(`通过 ${selected.value?.task_no} 的方案 v${version}？本次不会自动修改代码。`, '确认通过', {
      confirmButtonText: '通过方案', cancelButtonText: '返回检查',
    }).then(() => true, () => false)
    if (!ok) return
  }
  busy.value = true
  try {
    const result = await decide(id, action, comment.value.trim())
    if (result.decision === 'expired') ElMessage.warning('方案基线已变化，任务已暂停，需重新分析')
    else ElMessage.success(action === 'approve' ? '方案已通过' : '已驳回，请在任务详情查看后续进度')
    open.value = false
    await load(offset.value)
  } finally {
    busy.value = false
  }
}

onMounted(() => load())
</script>

<template>
  <section
    v-loading="loading"
    class="inbox"
  >
    <header>
      <h3>待我审批</h3>
      <el-button @click="load(offset)">
        刷新
      </el-button>
    </header>
    <el-alert
      v-if="error"
      type="error"
      title="加载失败，请刷新重试"
      :closable="false"
    />
    <el-empty
      v-else-if="!rows.length && !loading"
      description="目前没有待你审批的方案"
    />
    <div
      v-for="row in rows.slice(0, 20)"
      :key="row.id"
      class="row"
    >
      <code>{{ row.task_no }}</code>
      <router-link :to="`/tasks/${row.task_no}`">
        {{ row.title }}
      </router-link>
      <time>{{ new Date(row.created_at).toLocaleString() }}</time>
      <el-button
        :disabled="busy"
        @click="review(row)"
      >
        审阅方案
      </el-button>
    </div>
    <footer v-if="offset || rows.length > 20">
      <el-button
        :disabled="!offset"
        @click="load(offset - 20)"
      >
        上一页
      </el-button>
      <el-button
        :disabled="rows.length <= 20"
        @click="load(offset + 20)"
      >
        下一页
      </el-button>
    </footer>
    <el-drawer
      v-model="open"
      size="min(690px, 96vw)"
      :title="selected?.title"
      :close-on-click-modal="false"
    >
      <article v-if="plan && detail">
        <code>v{{ detail.approval.solution_version }} · {{ detail.git?.branch }} @ {{ detail.git?.commit.slice(0, 12) }}</code>
        <h3>{{ plan.overview }}</h3>
        <p>{{ plan.approach }}</p>
        <router-link
          :to="`/tasks/${selected?.task_no}`"
          target="_blank"
        >
          查看分析报告与证据 ↗
        </router-link>
        <h4>文件与实施步骤</h4>
        <p
          v-for="file in plan.files_to_modify"
          :key="file.path"
        >
          <code>{{ file.path }}</code> · {{ file.change_type }} · {{ file.reason }}
        </p>
        <p
          v-for="step in plan.steps"
          :key="step.order"
        >
          {{ step.order }}. {{ step.action }} · {{ step.target }}
        </p>
        <h4>影响与风险 · {{ plan.risk_level }}</h4>
        <p
          v-for="(value, key) in plan.impact"
          :key="key"
        >
          {{ key }}：{{ value }}
        </p>
        <p
          v-for="risk in plan.risks"
          :key="risk.item"
        >
          {{ risk.item }}：{{ risk.mitigation }}
        </p>
        <h4>测试与回滚</h4>
        <p
          v-for="(items, key) in plan.test_strategy"
          :key="key"
        >
          {{ key }}：{{ items.join('；') || '—' }}
        </p>
        <p>{{ plan.rollback }}</p>
        <el-input
          v-model="comment"
          type="textarea"
          :rows="3"
          maxlength="4000"
          placeholder="审批意见，驳回时必填"
        />
      </article>
      <template #footer>
        <template v-if="detail?.approval.decision === 'pending'">
          <el-button
            :disabled="!comment.trim() || busy"
            @click="submit('reject')"
          >
            驳回返工
          </el-button>
          <el-button
            type="primary"
            :loading="busy"
            @click="submit('approve')"
          >
            通过方案
          </el-button>
        </template>
        <span v-else>此方案已处理，请刷新列表。</span>
      </template>
    </el-drawer>
  </section>
</template>

<style scoped>
.inbox { background: white; padding: 10px 24px 24px; }
header, .row, footer { display: flex; align-items: center; gap: 18px; flex-wrap: wrap; }
header { justify-content: space-between; }
.row { border-top: 1px solid #dae4e5; padding: 16px 0; }
a { flex: 1; color: #116958; }
code, time { color: #546771; font-size: 13px; }
article { line-height: 1.7; overflow-wrap: anywhere; }
h4 { padding-top: 16px; border-top: 1px solid #dae4e5; }
footer { justify-content: flex-end; }
</style>
