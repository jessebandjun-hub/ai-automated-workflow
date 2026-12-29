<script setup lang="ts">
defineProps<{
  title: string
  phase: string
  description: string
}>()
</script>

<template>
  <el-card shadow="never">
    <template #header>
      <div class="card-header">
        <span>{{ title }}</span>
        <el-tag
          size="small"
          type="info"
        >
          {{ phase }}
        </el-tag>
      </div>
    </template>
    <el-empty :description="description" />
  </el-card>
</template>

<style scoped>
.card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
</style>
