<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessageBox } from 'element-plus'
import { changeTask, fetchReport, fetchTask, labels, streamEvents, type Task, type TaskEvent } from '@/api/tasks'

const refNo = String(useRoute().params.taskNo)
const task = ref<Task>()
const report = ref('')
const events = ref<TaskEvent[]>([])
const supplement = ref('')
const busy = ref(false)
const warning = ref('')
const latest = computed(() => events.value.at(-1)?.payload)
let controller: AbortController | undefined
let timer: number | undefined
let revision = 0
let disposed = false

async function refresh() {
  const current = ++revision
  try {
    const result = await fetchTask(refNo)
    if (current !== revision || disposed) return
    task.value = result
    if (result.snapshot_id) {
      const body = await fetchReport(refNo)
      if (current === revision) report.value = body
    } else {
      report.value = ''
    }
  } catch {
    if (current === revision) warning.value = '未能读取最新任务，请刷新重试。'
  }
}

async function connect() {
  if (disposed) return
  window.clearTimeout(timer)
  controller?.abort()
  const current = new AbortController()
  controller = current
  warning.value = ''
  await refresh()
  if (current.signal.aborted || !task.value || warning.value) return
  try {
    let updateQueued = false
    await streamEvents(refNo, events.value.at(-1)?.id ?? 0, current.signal, event => {
      if (current.signal.aborted || event.id <= (events.value.at(-1)?.id ?? 0)) return
      events.value.push(event)
      if (event.to_status !== task.value?.status && !updateQueued) {
        updateQueued = true
        queueMicrotask(() => {
          updateQueued = false
          if (!current.signal.aborted) void refresh()
        })
      }
    })
  } catch {
    if (!current.signal.aborted) warning.value = '实时连接中断，3 秒后自动重连。'
  }
  if (!current.signal.aborted && !['cancelled', 'failed', 'completed'].includes(task.value?.status ?? '')) {
    timer = window.setTimeout(connect, 3000)
  }
}

async function act(action: 'start' | 'resume' | 'cancel') {
  if (busy.value) return
  if (action === 'cancel') {
    const confirmed = await ElMessageBox.confirm('取消后不能恢复此任务。', '取消任务', {
      confirmButtonText: '取消任务', cancelButtonText: '继续执行', type: 'warning',
    }).then(() => true, () => false)
    if (!confirmed) return
  }
  busy.value = true
  try {
    await changeTask(refNo, action, action === 'resume' ? supplement.value.trim() : undefined)
    supplement.value = ''
  } finally {
    busy.value = false
    void connect()
  }
}

onMounted(connect)
onUnmounted(() => {
  disposed = true
  controller?.abort()
  window.clearTimeout(timer)
})
</script>

<template>
  <div class="paper">
    <nav>
      <router-link to="/tasks">
        ← 研发任务
      </router-link>
      <el-button
        link
        @click="connect"
      >
        刷新
      </el-button>
    </nav>
    <el-alert
      v-if="warning"
      type="warning"
      :title="warning"
      :closable="false"
    />
    <template v-if="task">
      <header>
        <code>{{ task.task_no }} · {{ task.project_name }}</code>
        <h2>{{ task.title }}</h2>
        <strong>{{ labels[task.status] ?? task.status }}</strong> · {{ task.token_used.toLocaleString() }} tokens
        <span v-if="task.solution_version"> · 方案 v{{ task.solution_version }}</span>
      </header>
      <el-alert
        v-if="task.error_message"
        type="error"
        :title="task.error_message"
        :closable="false"
      />
      <div
        v-if="task.status === 'blocked'"
        class="prompt"
      >
        <p
          v-for="question in latest?.open_questions"
          :key="question"
        >
          {{ question }}
        </p>
        <p v-if="latest?.comment">
          {{ latest.comment }}
        </p>
        <template v-if="task.can_operate">
          <el-input
            v-model="supplement"
            type="textarea"
            :rows="3"
            maxlength="4000"
            placeholder="补充线索或确认最新基线，继续分析"
          />
          <el-button
            type="primary"
            :disabled="!supplement.trim()"
            :loading="busy"
            @click="act('resume')"
          >
            补充并继续
          </el-button>
        </template>
        <p
          v-else
          class="hint"
        >
          只有任务创建者或项目维护者可以补充信息并继续。
        </p>
      </div>
      <el-button
        v-if="task.status === 'created' && task.can_operate"
        type="primary"
        :loading="busy"
        @click="act('start')"
      >
        启动任务
      </el-button>
      <p
        v-else-if="task.status === 'created'"
        class="hint"
      >
        等待任务创建者或项目维护者启动任务。
      </p>
      <router-link
        v-if="task.status === 'pending_solution_approval'"
        to="/approvals"
      >
        前往审批中心
      </router-link>
      <el-button
        v-if="task.can_operate && !['cancelled','completed','failed','approved'].includes(task.status)"
        link
        type="danger"
        :disabled="busy"
        @click="act('cancel')"
      >
        取消任务
      </el-button>
      <div class="columns">
        <article>
          <h3>分析报告</h3>
          <pre v-if="report">{{ report }}</pre>
          <p v-else>
            {{ ['failed', 'cancelled'].includes(task.status) ? '本次任务没有生成报告。' : '分析报告生成后会显示在这里。' }}
          </p>
        </article>
        <aside>
          <h3>执行记录</h3>
          <ol>
            <li
              v-for="event in events"
              :key="event.id"
            >
              {{ labels[event.to_status] || event.to_status }}
              <time>{{ new Date(event.created_at).toLocaleTimeString() }}</time>
              <p v-if="event.payload.supplement || event.payload.comment">
                {{ event.payload.supplement || event.payload.comment }}
              </p>
            </li>
          </ol>
        </aside>
      </div>
    </template>
  </div>
</template>

<style scoped>
.paper { max-width: 1150px; margin: auto; padding: 28px; background: white; border-top: 3px solid #126755; overflow-wrap: anywhere; }
nav { display: flex; align-items: center; justify-content: space-between; }
a, strong { color: #106956; margin-right: 16px; }
header { margin: 28px 0 18px; }
h2 { margin: 8px 0; }
code, time { color: #586b73; }
.columns { display: grid; grid-template-columns: minmax(0, 1fr) 250px; gap: 28px; border-top: 1px solid #dce4e4; margin-top: 24px; }
pre { white-space: pre-wrap; font: 14px/1.85 'Cascadia Mono', 'Microsoft YaHei', monospace; }
ol { padding-left: 18px; }
li { margin-bottom: 16px; font-size: 14px; }
li:last-child { color: #106956; font-weight: bold; }
time { display: block; font-size: 12px; margin-top: 4px; }
.prompt { background: #fff8e6; padding: 16px; margin-bottom: 12px; }
.prompt button { margin-top: 10px; }
.hint { color: #586b73; font-size: 14px; }
@media (max-width: 950px) { .columns { grid-template-columns: 1fr; } aside { grid-row: 1; } }
</style>
