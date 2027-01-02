<template>
  <div class="edd-page">
    <div class="edd-header">
      <div class="edd-title-wrap">
        <span class="edd-main-title">入库日报</span>
        <v-chip size="small" variant="tonal" :color="config.enabled ? 'success' : undefined">
          {{ config.enabled ? `每天 ${config.push_time || '22:00'} 推送` : '未启用' }}
        </v-chip>
        <v-chip v-if="!status.baseline_done" size="small" variant="tonal" color="warning">
          基线未登记
        </v-chip>
      </div>
      <div class="edd-tools">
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
    <v-alert v-if="status.last_error" type="warning" variant="tonal" density="compact"
      class="mb-3">{{ status.last_error }}</v-alert>
    <v-alert v-if="notice" type="success" variant="tonal" density="compact" class="mb-3" closable
      @click:close="notice = ''">{{ notice }}</v-alert>

    <div class="edd-statcards">
      <div class="edd-statcard">
        <div class="edd-stat-label">上次推送</div>
        <div class="edd-stat-value edd-stat-time">{{ status.last_push_at || '—' }}</div>
        <div class="edd-stat-foot">无新增时静默不发</div>
      </div>
      <div class="edd-statcard">
        <div class="edd-stat-label">台账条目</div>
        <div class="edd-stat-value">{{ status.ledger_count || 0 }}</div>
        <div class="edd-stat-foot">已登记作品/集，洗版不重复报</div>
      </div>
      <div class="edd-statcard">
        <div class="edd-stat-label">纳入媒体库</div>
        <div class="edd-stat-value">{{ (config.libraries || []).length }}
          <span class="edd-stat-unit">/ {{ (status.libraries || []).length }}</span></div>
        <div class="edd-stat-foot">{{ status.server || 'Emby' }}</div>
      </div>
      <div class="edd-statcard">
        <div class="edd-stat-label">投送渠道</div>
        <div class="edd-stat-value edd-stat-time">{{ channelLabel }}</div>
        <div class="edd-stat-foot">{{ channelFoot }}</div>
      </div>
    </div>

    <div class="edd-actions">
      <v-btn color="primary" variant="tonal" :loading="previewing" @click="preview">
        预览今日日报
      </v-btn>
      <v-btn color="primary" variant="flat" :loading="sending" @click="sendNow">
        立即发送
      </v-btn>
      <span class="edd-meta">预览不发送、不推进台账；立即发送成功后才记账。</span>
    </div>

    <div v-if="previewData" class="edd-card">
      <div class="edd-section-title">{{ previewData.title }}</div>
      <div v-if="previewData.note" class="edd-meta">{{ previewData.note }}</div>
      <div v-if="previewData.channel && previewData.channel !== 'pushplus'"
        class="edd-meta">
        <template v-if="previewData.channel === 'wecom_app'">
          {{ previewChannelText }}：只发 1 条卡片，描述
          {{ previewData.card_bytes || 0 }} 字节，装入
          {{ previewData.card_included || 0 }} 部{{
            previewData.card_omitted
              ? `，省略 ${previewData.card_omitted} 部（完整明细见下方清单）`
              : '' }}
        </template>
        <template v-else>
          {{ previewChannelText }}：正文分 {{ previewData.chunk_count || 1 }} 片
          （每片字节 {{ (previewData.chunk_bytes || []).join(' / ') }}）{{
            previewData.backdrop_url && previewData.channel !== 'wecom_bot'
              ? '，另发头图卡片/图片 1 条' : '' }}
        </template>
      </div>
      <img v-if="previewData.backdrop_url" :src="previewData.backdrop_url"
        class="edd-backdrop" alt="日报头图" />
      <pre class="edd-pre">{{ previewData.content }}</pre>
      <div v-if="(previewData.listing || []).length" class="edd-meta">
        完整清单 {{ previewData.listing.length }} 行（日报正文按折叠阈值截断时以此为准）
      </div>
    </div>

    <div class="edd-section-title">最近推送记录</div>
    <div v-if="(status.history || []).length" class="edd-grid">
      <div v-for="(record, index) in status.history" :key="index" class="edd-card">
        <div class="edd-card-head">
          <span class="edd-record-title" :title="record.title">{{ record.title }}</span>
          <v-chip size="x-small" variant="tonal" :color="statusColor(record.status)">
            {{ statusLabel(record.status) }}
          </v-chip>
        </div>
        <div class="edd-meta">
          {{ record.at }} · 电影 {{ record.movie_count || 0 }} 部 ·
          剧 {{ record.series_count || 0 }} 部 {{ record.episode_count || 0 }} 集
        </div>
      </div>
    </div>
    <div v-else class="edd-empty">
      还没有推送记录。启用并填好独立企微应用配置后，
      每天 {{ config.push_time || '22:00' }} 汇总当日新入库推送到群；
      首次运行先登记现有全库基线，之后只报新入库。
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'

const props = defineProps({
  api: { type: Object, default: null },
  pluginId: { type: String, default: 'EmbyDailyDigest' },
})
const emit = defineEmits(['close', 'switch'])

const loading = ref(false)
const previewing = ref(false)
const sending = ref(false)
const error = ref('')
const notice = ref('')
const status = ref({})
const previewData = ref(null)
const config = computed(() => status.value.config || {})
const channelLabel = computed(() => ({
  wecom_app: '独立企微应用', mp_wechat: '复用 MP 通知',
  wecom_bot: '群机器人', pushplus: 'PushPlus 群组',
}[config.value.channel] || '独立企微应用'))
const channelFoot = computed(() => {
  switch (config.value.channel) {
    case 'mp_wechat': return '走 MP 场景开关与绑定'
    case 'wecom_bot':
      return config.value.has_webhook ? 'webhook 已配置' : 'webhook 未配置'
    case 'pushplus':
      return config.value.has_token
        ? (config.value.pushplus_topic ? 'token 已配置 · 群组模式' : 'token 已配置 · 未填群组编码')
        : 'token 未配置'
    default:
      return config.value.has_secret ? '应用凭据已配置' : '应用凭据未配置'
  }
})
const previewChannelText = computed(() => ({
  wecom_app: '独立企微应用单卡片（描述上限 512 字节）',
  mp_wechat: 'MP 企微渠道 text（宿主分片，上限 2048 字节/片）',
  wecom_bot: '群机器人 markdown_v2（上限 4096 字节/片）',
}[previewData.value?.channel] || ''))

const mockStatus = {
  config: { enabled: true, push_time: '22:00', libraries: ['1', '2'], channel: 'wecom_app', has_secret: true, has_webhook: false, has_token: false, pushplus_topic: '' },
  libraries: [{ id: '1', name: '电影' }, { id: '2', name: '国产剧集' }, { id: '3', name: 'NSFW' }],
  server: 'Emby', baseline_done: true, ledger_count: 35201,
  last_push_at: '2027-01-01 22:00:03', last_error: '',
  history: [
    { at: '2027-01-01 22:00:03', status: 'sent', title: '🎬 今日入库 · 1月1日（2 部电影、1 部剧（3 集））', movie_count: 2, series_count: 1, episode_count: 3 },
    { at: '2026-12-31 22:00:02', status: 'empty', title: '无新增，静默不发', movie_count: 0, series_count: 0, episode_count: 0 },
  ],
  last_digest: {},
}

function unwrap(response) {
  if (response && typeof response === 'object' && 'success' in response) {
    if (!response.success) throw new Error(response.message || '请求失败')
    return response.data
  }
  return response
}

async function load() {
  if (!props.api || typeof props.api.get !== 'function') {
    status.value = mockStatus
    return
  }
  loading.value = true
  try {
    status.value = unwrap(await props.api.get(`plugin/${props.pluginId}/status`)) || {}
    error.value = ''
  } catch (err) {
    error.value = String(err && err.message ? err.message : err)
  } finally {
    loading.value = false
  }
}

async function preview() {
  if (!props.api || typeof props.api.post !== 'function') {
    previewData.value = {
      title: '🎬 今日入库 · 1月2日（1 部电影、1 部剧（2 集））',
      content: '## 🎬 今日入库 · 1月2日\n共 1 部电影、1 部剧（2 集）\n\n### 🎞 电影\n- 《示例电影》（2026）\n\n### 📺 剧集\n- 《示例剧集》 S01 E03–E04（2集）',
      backdrop_url: '', movie_count: 1, series_count: 1, episode_count: 2,
      channel: 'wecom_app', chunk_count: 1, chunk_bytes: [96],
      card_description: '共 1 部电影、1 部剧（2 集）\n《示例电影》（2026）\n《示例剧集》 S1 E3-4',
      card_bytes: 96, card_included: 2, card_omitted: 0,
      listing: ['《示例电影》（2026）', '《示例剧集》 S01 E03–E04（2集）'], note: '本地预览样本',
    }
    return
  }
  previewing.value = true
  try {
    previewData.value = unwrap(await props.api.post(`plugin/${props.pluginId}/preview`, {}))
    error.value = ''
  } catch (err) {
    error.value = String(err && err.message ? err.message : err)
  } finally {
    previewing.value = false
  }
}

async function sendNow() {
  if (!props.api || typeof props.api.post !== 'function') return
  sending.value = true
  try {
    const data = unwrap(await props.api.post(`plugin/${props.pluginId}/send_now`, {}))
    previewData.value = data
    notice.value = (data && data.note) || '已处理'
    await load()
  } catch (err) {
    error.value = String(err && err.message ? err.message : err)
  } finally {
    sending.value = false
  }
}

function statusLabel(value) {
  return { sent: '已发送', empty: '无新增', baseline: '登记基线', blocked: '已拦截', failed: '失败' }[value] || value
}
function statusColor(value) {
  return { sent: 'success', blocked: 'warning', failed: 'error' }[value] || undefined
}

onMounted(load)
</script>

<style scoped>
.edd-page { container-type: inline-size; padding: 4px 2px; }
.edd-header {
  display: flex; align-items: center; gap: 8px; min-height: 56px;
  padding: 0 2px 10px; border-bottom: 1px solid rgba(var(--v-theme-on-surface), 0.07);
  margin-bottom: 12px;
}
.edd-title-wrap { display: flex; align-items: center; gap: 8px; min-width: 0; flex-wrap: wrap; }
.edd-main-title { font-size: 18px; font-weight: 700; white-space: nowrap; }
.edd-tools { display: flex; align-items: center; margin-left: auto; flex: none; }
.edd-statcards {
  display: grid; gap: 12px; margin-bottom: 14px;
  grid-template-columns: repeat(4, minmax(0, 1fr));
}
.edd-statcard {
  padding: 12px 14px; border-radius: 12px; min-width: 0;
  background: rgba(var(--v-theme-on-surface), 0.02);
  border: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
.edd-stat-label { font-size: 12px; color: rgba(var(--v-theme-on-surface), 0.6); }
.edd-stat-value {
  font-size: 25px; font-weight: 650; line-height: 1.2; margin-top: 5px;
  font-variant-numeric: tabular-nums; white-space: nowrap;
  overflow: hidden; text-overflow: ellipsis;
}
.edd-stat-time { font-size: 16px; padding-top: 5px; }
.edd-stat-unit { font-size: 13px; color: rgba(var(--v-theme-on-surface), 0.55); }
.edd-stat-foot {
  font-size: 11px; color: rgba(var(--v-theme-on-surface), 0.5); margin-top: 5px;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.edd-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 14px; }
.edd-section-title { font-size: 14px; font-weight: 650; margin-bottom: 8px; }
.edd-grid { display: grid; grid-template-columns: 1fr; gap: 12px; }
.edd-card {
  display: flex; flex-direction: column; gap: 6px; padding: 12px 14px;
  border-radius: 12px; min-width: 0; margin-bottom: 12px;
  background: rgba(var(--v-theme-on-surface), 0.02);
  border: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
.edd-grid .edd-card { margin-bottom: 0; }
.edd-card-head { display: flex; align-items: center; gap: 6px; min-width: 0; }
.edd-record-title {
  flex: 1; min-width: 0; font-size: 14px; font-weight: 600;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.edd-meta { font-size: 12px; line-height: 1.5; color: rgba(var(--v-theme-on-surface), 0.65); }
.edd-backdrop { width: 100%; max-height: 260px; object-fit: cover; border-radius: 12px; }
.edd-pre {
  margin: 0; padding: 10px 12px; border-radius: 12px; white-space: pre-wrap;
  word-break: break-word; font-size: 13px; line-height: 1.6;
  background: rgba(var(--v-theme-on-surface), 0.03);
}
.edd-empty {
  padding: 28px 10px; text-align: center; font-size: 13px;
  color: rgba(var(--v-theme-on-surface), 0.65);
}
@container (min-width: 760px) {
  .edd-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container (max-width: 760px) {
  .edd-statcards { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container (max-width: 420px) {
  .edd-stat-value { font-size: 21px; }
  .edd-stat-time { font-size: 14px; }
}
</style>
