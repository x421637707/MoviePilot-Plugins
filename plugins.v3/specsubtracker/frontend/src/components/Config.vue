<template>
  <div class="sst-page">
    <div class="sst-header">
      <div class="sst-title-wrap">
        <span class="sst-main-title">特效字幕记录</span>
        <span v-if="dirty" class="sst-dot" title="有未保存修改"></span>
      </div>
      <div class="sst-tools">
        <v-btn icon variant="text" color="primary" title="返回数据页" aria-label="返回数据页"
          @click="emit('switch')">
          <v-icon>mdi-view-dashboard-outline</v-icon>
        </v-btn>
        <v-btn icon variant="text" color="primary" title="关闭" aria-label="关闭"
          @click="emit('close')">
          <v-icon>mdi-close</v-icon>
        </v-btn>
      </div>
    </div>

    <v-alert v-if="error" type="error" variant="tonal" density="compact" class="mb-3" closable
      @click:close="error = ''">{{ error }}</v-alert>
    <v-alert v-if="notice" type="success" variant="tonal" density="compact" class="mb-3" closable
      @click:close="notice = ''">{{ notice }}</v-alert>

    <div class="sst-card">
      <div class="sst-section-title">记录</div>
      <div class="sst-row">
        <div class="sst-row-text">
          <div class="sst-row-label">启用插件</div>
          <div class="sst-row-desc">关闭后不再监听下载事件，已有映射保留。</div>
        </div>
        <v-switch v-model="form.enabled" color="primary" density="compact" hide-details />
      </div>
      <div class="sst-row">
        <div class="sst-row-text">
          <div class="sst-row-label">记录特效下载</div>
          <div class="sst-row-desc">
            监听 DownloadAdded，标题/副标题/标签含「特效」即按媒体与季集留档；
            只记录不干预下载与整理。
          </div>
        </div>
        <v-switch v-model="form.record_enabled" color="primary" density="compact" hide-details />
      </div>
      <div class="sst-field">
        <span class="sst-field-label">映射上限（条）</span>
        <v-text-field v-model.number="form.max_records" type="number" min="10" max="20000"
          density="compact" variant="outlined" hide-details class="sst-input" />
        <div class="sst-row-desc">超出后按最近更新时间淘汰最旧记录。</div>
      </div>
    </div>

    <div class="sst-card">
      <div class="sst-section-title">数据</div>
      <div class="sst-meta">
        当前映射 {{ summary.record_count || 0 }} 条 · 观测下载 {{ stats.observed || 0 }} ·
        特效命中 {{ stats.hits || 0 }} · 标签独有 {{ stats.labels_only || 0 }}
      </div>
      <div class="sst-row">
        <div class="sst-row-text">
          <div class="sst-row-label">清空映射与统计</div>
          <div class="sst-row-desc">清空后洗版管理将按无映射判定，历史标签信息不可恢复。</div>
        </div>
        <v-btn size="small" color="error" variant="tonal" @click="clearDialog = true">
          清空记录
        </v-btn>
      </div>
    </div>

    <div class="sst-savebar">
      <v-btn variant="text" :disabled="!dirty" @click="reset">撤销修改</v-btn>
      <v-btn color="primary" variant="flat" :disabled="!dirty" @click="save">保存设置</v-btn>
    </div>

    <v-dialog v-model="clearDialog" max-width="440">
      <v-card class="sst-dialog-card">
        <div class="sst-dialog-head">
          <span class="sst-dialog-title">清空特效记录？</span>
          <v-spacer />
          <v-btn icon variant="text" title="关闭" aria-label="关闭" @click="clearDialog = false">
            <v-icon>mdi-close</v-icon>
          </v-btn>
        </div>
        <v-card-text>
          将删除全部 {{ summary.record_count || 0 }} 条映射与观测统计，此操作不可恢复。
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="clearDialog = false">取消</v-btn>
          <v-btn color="error" variant="flat" :loading="clearing" @click="confirmClear">
            确认清空
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'

const props = defineProps({
  initialConfig: { type: Object, default: () => ({}) },
  api: { type: Object, default: null },
  pluginId: { type: String, default: 'SpecSubTracker' },
  sourcePluginId: { type: String, default: '' },
})
const emit = defineEmits(['save', 'close', 'switch'])

const defaults = { enabled: true, record_enabled: true, max_records: 2000 }
const form = reactive({ ...defaults, ...(props.initialConfig || {}) })
const saved = ref({ ...form })
const summary = ref({})
const error = ref('')
const notice = ref('')
const clearDialog = ref(false)
const clearing = ref(false)
const stats = computed(() => summary.value.stats || {})
const dirty = computed(() => JSON.stringify(form) !== JSON.stringify(saved.value))

function unwrap(response) {
  if (response && typeof response === 'object' && 'success' in response) {
    if (!response.success) throw new Error(response.message || '请求失败')
    return response.data
  }
  return response
}

async function loadSummary() {
  if (!props.api || typeof props.api.get !== 'function') return
  try {
    const data = unwrap(await props.api.get(`plugin/${props.pluginId}/records`)) || {}
    summary.value = data.summary || {}
  } catch (err) {
    error.value = String(err && err.message ? err.message : err)
  }
}

function reset() {
  Object.assign(form, saved.value)
}

function save() {
  const payload = {
    ...(props.initialConfig || {}),
    enabled: !!form.enabled,
    record_enabled: !!form.record_enabled,
    max_records: Math.min(20000, Math.max(10, Number(form.max_records) || 2000)),
  }
  emit('save', payload)
  saved.value = { ...form, max_records: payload.max_records }
  form.max_records = payload.max_records
  notice.value = '设置已提交保存'
}

async function confirmClear() {
  if (!props.api || typeof props.api.post !== 'function') return
  clearing.value = true
  try {
    const data = unwrap(await props.api.post(
      `plugin/${props.pluginId}/clear`, { confirmed: true })) || {}
    summary.value = data.summary || {}
    clearDialog.value = false
    notice.value = '映射与统计已清空'
  } catch (err) {
    error.value = String(err && err.message ? err.message : err)
  } finally {
    clearing.value = false
  }
}

onMounted(loadSummary)
</script>

<style scoped>
.sst-page { container-type: inline-size; padding: 4px 2px; }
.sst-header {
  display: flex; align-items: center; gap: 8px; min-height: 56px;
  padding: 0 2px 10px; border-bottom: 1px solid rgba(var(--v-theme-on-surface), 0.07);
  margin-bottom: 12px;
}
.sst-title-wrap { display: flex; align-items: center; gap: 8px; min-width: 0; }
.sst-main-title { font-size: 18px; font-weight: 700; white-space: nowrap; }
.sst-dot {
  width: 8px; height: 8px; border-radius: 50%; flex: none;
  background: rgb(var(--v-theme-primary));
}
.sst-tools { display: flex; align-items: center; margin-left: auto; flex: none; }
.sst-card {
  display: flex; flex-direction: column; gap: 10px; padding: 14px;
  border-radius: 12px; margin-bottom: 12px;
  background: rgba(var(--v-theme-on-surface), 0.02);
  border: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
.sst-section-title { font-size: 14px; font-weight: 650; }
.sst-row { display: flex; align-items: center; gap: 12px; min-width: 0; }
.sst-row-text { flex: 1; min-width: 0; }
.sst-row-label { font-size: 13.5px; font-weight: 600; }
.sst-row-desc { font-size: 12px; color: rgba(var(--v-theme-on-surface), 0.6); line-height: 1.5; }
.sst-field { display: flex; flex-direction: column; gap: 3px; }
.sst-field-label { font-size: 12px; color: rgba(var(--v-theme-on-surface), 0.6); }
.sst-input { max-width: 220px; }
.sst-meta { font-size: 12.5px; color: rgba(var(--v-theme-on-surface), 0.65); }
.sst-savebar {
  position: sticky; bottom: 0; display: flex; justify-content: flex-end; gap: 8px;
  padding: 10px 2px; background: rgb(var(--v-theme-surface));
  border-top: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
.sst-dialog-card { border-radius: 12px; }
.sst-dialog-head { display: flex; align-items: center; padding: 10px 14px 0; }
.sst-dialog-title { font-size: 16px; font-weight: 650; }
@container (max-width: 420px) {
  .sst-input { max-width: 100%; }
}
</style>
