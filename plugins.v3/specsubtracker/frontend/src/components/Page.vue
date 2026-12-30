<template>
  <div class="sst-page">
    <div class="sst-header">
      <div class="sst-title-wrap">
        <span class="sst-main-title">特效字幕记录</span>
        <v-chip size="small" variant="tonal" :color="config.record_enabled ? 'success' : undefined">
          {{ config.record_enabled ? '记录中' : '已暂停记录' }}
        </v-chip>
      </div>
      <div class="sst-tools">
        <v-btn icon variant="text" color="primary" title="刷新" aria-label="刷新"
          :loading="loading" @click="load">
          <v-icon>mdi-refresh</v-icon>
        </v-btn>
        <v-btn icon variant="text" color="primary" title="进入设置页" aria-label="进入设置页"
          @click="emit('switch')">
          <v-icon>mdi-cog-outline</v-icon>
        </v-btn>
        <v-btn icon variant="text" color="primary" title="关闭" aria-label="关闭"
          @click="emit('close')">
          <v-icon>mdi-close</v-icon>
        </v-btn>
      </div>
    </div>

    <v-alert v-if="error" type="error" variant="tonal" density="compact" class="mb-3" closable
      @click:close="error = ''">{{ error }}</v-alert>

    <div class="sst-statcards">
      <div class="sst-statcard">
        <div class="sst-stat-label">特效映射</div>
        <div class="sst-stat-value">{{ summary.record_count || 0 }} <span class="sst-stat-unit">条</span></div>
        <div class="sst-stat-foot">电影 {{ summary.movie_count || 0 }} · 剧集 {{ summary.tv_count || 0 }}</div>
      </div>
      <div class="sst-statcard">
        <div class="sst-stat-label">观测下载</div>
        <div class="sst-stat-value">{{ stats.observed || 0 }}</div>
        <div class="sst-stat-foot">{{ stats.since ? `自 ${stats.since}` : '等待首次下载事件' }}</div>
      </div>
      <div class="sst-statcard">
        <div class="sst-stat-label">特效命中</div>
        <div class="sst-stat-value">{{ stats.hits || 0 }}</div>
        <div class="sst-stat-foot">
          标题 {{ stats.hit_title || 0 }} · 副标题 {{ stats.hit_description || 0 }} · 标签 {{ stats.hit_labels || 0 }}
        </div>
      </div>
      <div class="sst-statcard">
        <div class="sst-stat-label">标签独有</div>
        <div class="sst-stat-value">{{ stats.labels_only || 0 }}</div>
        <div class="sst-stat-foot">
          占命中 {{ Math.round((summary.labels_only_ratio || 0) * 100) }}% · 副标题独有 {{ stats.description_only || 0 }}
        </div>
      </div>
    </div>

    <div class="sst-section-title">最近记录</div>
    <div v-if="records.length" class="sst-grid">
      <div v-for="record in records" :key="record.key" class="sst-card">
        <div class="sst-card-head">
          <div class="sst-title" :title="record.media_title || record.torrent_title">
            {{ record.media_title || record.torrent_title || record.tmdb_id }}
            <span v-if="record.season" class="sst-season">S{{ String(record.season).padStart(2, '0') }}</span>
          </div>
          <v-chip size="x-small" color="primary" variant="tonal" class="sst-head-chip">特效字幕</v-chip>
        </div>
        <div class="sst-meta">
          {{ scopeText(record) }} · TMDB {{ record.tmdb_id }}
          <span v-if="record.site_name">· {{ record.site_name }}</span>
          <span v-if="record.username">· {{ record.username }}</span>
        </div>
        <div class="sst-chips">
          <v-chip v-for="field in record.hit_fields" :key="field" size="x-small" variant="outlined">
            {{ fieldLabel(field) }}命中
          </v-chip>
          <v-chip v-if="record.count > 1" size="x-small" variant="tonal">记录 {{ record.count }} 次</v-chip>
        </div>
        <div class="sst-meta">{{ record.torrent_title }}</div>
        <div class="sst-meta">{{ record.updated_at }}</div>
      </div>
    </div>
    <div v-else class="sst-empty">
      还没有特效记录。经 MoviePilot 下载特效字幕版本后，这里会按媒体与季集留档，
      洗版管理据此判定库内已知特效。
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'

const props = defineProps({
  api: { type: Object, default: null },
  pluginId: { type: String, default: 'SpecSubTracker' },
})
const emit = defineEmits(['close', 'switch'])

const loading = ref(false)
const error = ref('')
const summary = ref({})
const records = ref([])
const config = ref({})
const stats = computed(() => summary.value.stats || {})

function unwrap(response) {
  if (response && typeof response === 'object' && 'success' in response) {
    if (!response.success) throw new Error(response.message || '请求失败')
    return response.data
  }
  return response
}

async function load() {
  if (!props.api || typeof props.api.get !== 'function') return
  loading.value = true
  try {
    const data = unwrap(await props.api.get(`plugin/${props.pluginId}/records`)) || {}
    summary.value = data.summary || {}
    records.value = data.records || []
    config.value = data.config || {}
    error.value = ''
  } catch (err) {
    error.value = String(err && err.message ? err.message : err)
  } finally {
    loading.value = false
  }
}

function fieldLabel(field) {
  return { title: '标题', description: '副标题', labels: '标签' }[field] || field
}

function scopeText(record) {
  if (record.kind === 'movie') return '电影'
  if (record.scope === 'season') return '整季'
  const eps = record.episodes || []
  return eps.length ? `集号 ${eps.join('、')}` : '整季'
}

onMounted(load)
</script>

<style scoped>
.sst-page { container-type: inline-size; padding: 4px 2px; }
.sst-header {
  display: flex; align-items: center; gap: 8px; min-height: 56px;
  padding: 0 2px 10px; border-bottom: 1px solid rgba(var(--v-theme-on-surface), 0.07);
  margin-bottom: 12px;
}
.sst-title-wrap { display: flex; align-items: center; gap: 8px; min-width: 0; flex-wrap: wrap; }
.sst-main-title { font-size: 18px; font-weight: 700; white-space: nowrap; }
.sst-tools { display: flex; align-items: center; margin-left: auto; flex: none; }
.sst-statcards {
  display: grid; gap: 12px; margin-bottom: 14px;
  grid-template-columns: repeat(4, minmax(0, 1fr));
}
.sst-statcard {
  padding: 12px 14px; border-radius: 12px; min-width: 0;
  background: rgba(var(--v-theme-on-surface), 0.02);
  border: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
.sst-stat-label { font-size: 12px; color: rgba(var(--v-theme-on-surface), 0.6); }
.sst-stat-value {
  font-size: 25px; font-weight: 650; line-height: 1.2; margin-top: 5px;
  font-variant-numeric: tabular-nums; white-space: nowrap;
  overflow: hidden; text-overflow: ellipsis;
}
.sst-stat-unit { font-size: 13px; color: rgba(var(--v-theme-on-surface), 0.55); }
.sst-stat-foot {
  font-size: 11px; color: rgba(var(--v-theme-on-surface), 0.5); margin-top: 5px;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.sst-section-title { font-size: 14px; font-weight: 650; margin-bottom: 8px; }
.sst-grid { display: grid; grid-template-columns: 1fr; gap: 12px; align-items: stretch; }
.sst-card {
  display: flex; flex-direction: column; gap: 4px; padding: 12px 14px;
  border-radius: 12px; min-width: 0; height: 100%;
  background: rgba(var(--v-theme-on-surface), 0.02);
  border: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
.sst-card-head { display: flex; align-items: center; gap: 6px; min-width: 0; }
.sst-title {
  flex: 1; min-width: 0; font-size: 15px; font-weight: 650; line-height: 1.3;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.sst-season { color: rgba(var(--v-theme-on-surface), 0.65); font-weight: 600; }
.sst-head-chip { flex: none; }
.sst-meta {
  font-size: 12px; line-height: 1.5;
  color: rgba(var(--v-theme-on-surface), 0.65);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.sst-chips { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 2px; }
.sst-empty {
  padding: 28px 10px; text-align: center; font-size: 13px;
  color: rgba(var(--v-theme-on-surface), 0.65);
}
@container (min-width: 760px) {
  .sst-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container (max-width: 760px) {
  .sst-statcards { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container (max-width: 420px) {
  .sst-stat-value { font-size: 21px; }
}
</style>
