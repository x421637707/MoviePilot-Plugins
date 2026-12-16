<template>
  <div class="mgs-page">
    <div class="mgs-header">
      <div class="mgs-title-wrap">
        <div class="mgs-logo"><v-icon color="white">mdi-access-point-network</v-icon></div>
        <div>
          <div class="mgs-title">媒体库缺集扫描</div>
          <div class="mgs-subtitle">智能截胡与缺失补全网络</div>
        </div>
      </div>
      <div class="mgs-tools">
        <v-text-field
          v-model="searchText"
          placeholder="搜索缺失的剧集名称..."
          prepend-inner-icon="mdi-magnify"
          density="compact"
          variant="outlined"
          hide-details
          clearable
          class="mgs-search"
        />
        <v-btn icon variant="tonal" title="忽略与免检清单" @click="openRecords">
          <v-icon>mdi-trash-can-outline</v-icon>
        </v-btn>
        <v-btn icon variant="tonal" title="底层接管配置" @click="openSettings">
          <v-icon>mdi-cog-outline</v-icon>
        </v-btn>
        <v-btn color="primary" prepend-icon="mdi-refresh" :loading="scanning || starting" @click="startScan">
          重新扫描
        </v-btn>
        <v-btn icon variant="text" @click="emit('close')"><v-icon>mdi-close</v-icon></v-btn>
      </div>
    </div>

    <v-alert v-if="error" type="error" variant="tonal" class="mb-4">{{ error }}</v-alert>
    <div v-if="scanning" class="mb-4">
      <v-progress-linear indeterminate color="primary" class="mb-2" />
      <div class="text-caption text-medium-emphasis">正在扫描{{ progress ? `：${progress}` : '…' }}</div>
    </div>
    <div v-if="report" class="text-caption text-medium-emphasis mb-3">
      上次扫描 {{ report.scanned_at }} · 共 {{ report.series }} 部剧 · {{ cards.length }} 部有缺集 · {{ report.total_missing }} 处断层
      <span v-if="report.errors?.length"> · {{ report.errors.length }} 条提示</span>
    </div>
    <v-alert v-if="!report && !scanning" type="info" variant="tonal">
      还没有扫描结果，点击「重新扫描」开始。扫描只读取媒体库信息，不改动任何文件。
    </v-alert>
    <v-alert v-else-if="report && !filteredCards.length && !scanning" type="success" variant="tonal">
      当前没有缺集，或缺集已被屏蔽/免检。
    </v-alert>

    <div class="mgs-grid">
      <div v-for="card in filteredCards" :key="card.key" class="mgs-card">
        <img v-if="card.poster" :src="card.poster" class="mgs-poster" alt="" />
        <div v-else class="mgs-poster mgs-poster-empty"><v-icon size="40">mdi-television</v-icon></div>
        <div class="mgs-card-body">
          <div class="mgs-card-head">
            <div class="mgs-card-title">{{ card.title }}</div>
            <div class="mgs-card-actions">
              <v-btn icon size="x-small" variant="tonal" title="重新扫描" @click="startScan"><v-icon size="16">mdi-refresh</v-icon></v-btn>
              <v-btn icon size="x-small" variant="tonal" title="媒体库"><v-icon size="16">mdi-layers-outline</v-icon></v-btn>
              <v-btn icon size="x-small" variant="tonal" title="屏蔽全剧" :loading="blocking === card.key" @click="blockCard(card)">
                <v-icon size="16">mdi-eye-off-outline</v-icon>
              </v-btn>
            </div>
          </div>
          <div class="mgs-card-meta">
            发现 <span class="mgs-count">{{ card.total_missing }}</span> 处断层
            <span class="text-medium-emphasis"> · {{ card.library }}</span>
          </div>
          <div class="mgs-seasons">
            <div v-for="season in card.seasons" :key="season.season" class="mgs-season">
              <div class="mgs-season-head">
                <span class="mgs-season-name">S{{ String(season.season).padStart(2, '0') }}</span>
                <v-btn
                  size="x-small"
                  variant="tonal"
                  color="primary"
                  :loading="subscribing === `${card.key}:${season.season}`"
                  @click="subscribe(card, season)"
                >一键补齐</v-btn>
              </div>
              <div class="mgs-chips">
                <span v-for="ep in season.missing" :key="ep" class="mgs-chip">E{{ ep }}</span>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <v-dialog v-model="recordsOpen" max-width="760">
      <v-card class="mgs-dialog">
        <v-card-title class="d-flex align-center">
          <v-icon color="primary" class="mr-2">mdi-trash-can-outline</v-icon>忽略与免检清单
          <v-spacer />
          <v-btn icon variant="text" @click="recordsOpen = false"><v-icon>mdi-close</v-icon></v-btn>
        </v-card-title>
        <v-card-text>
          <v-text-field
            v-model="recordSearch"
            placeholder="搜索剧集名称..."
            prepend-inner-icon="mdi-magnify"
            density="compact"
            variant="outlined"
            hide-details
            clearable
            class="mb-3"
          />
          <div class="d-flex align-center ga-2 mb-3 flex-wrap">
            <v-btn-toggle v-model="recordTab" density="compact" mandatory>
              <v-btn value="all">全部</v-btn>
              <v-btn value="completed">🏅 完结免检</v-btn>
              <v-btn value="manual">🙈 手动屏蔽</v-btn>
            </v-btn-toggle>
            <v-spacer />
            <v-checkbox-btn v-model="selectAll" label="全选" density="compact" hide-details @update:model-value="toggleSelectAll" />
          </div>
          <div v-if="!filteredRecords.length" class="text-medium-emphasis py-6 text-center">清单为空</div>
          <div v-for="record in filteredRecords" :key="`${record.type}:${record.key}`" class="mgs-record">
            <v-checkbox-btn v-model="selectedRecords" :value="record.key" density="compact" hide-details />
            <div class="flex-grow-1">
              <div class="font-weight-bold">{{ record.title }}</div>
              <div class="d-flex align-center ga-2 mt-1 flex-wrap">
                <v-chip size="x-small" variant="tonal" :color="record.type === 'completed' ? 'warning' : 'grey'">
                  {{ record.type === 'completed' ? '🏅 免检金牌' : '🚫 屏蔽全剧' }}
                </v-chip>
                <span class="text-caption text-medium-emphasis">🕐 {{ record.created_at }}</span>
              </div>
            </div>
            <div class="d-flex flex-column ga-1">
              <v-btn icon size="small" variant="tonal" color="primary" title="恢复" @click="restoreRecords([record.key])">
                <v-icon size="16">mdi-restore</v-icon>
              </v-btn>
              <v-btn icon size="small" variant="tonal" color="error" title="删除记录" @click="deleteRecords([record.key])">
                <v-icon size="16">mdi-trash-can-outline</v-icon>
              </v-btn>
            </div>
          </div>
        </v-card-text>
        <v-card-actions v-if="selectedRecords.length">
          <v-spacer />
          <v-btn variant="tonal" color="primary" @click="restoreRecords([...selectedRecords])">恢复已选（{{ selectedRecords.length }}）</v-btn>
          <v-btn variant="tonal" color="error" @click="deleteRecords([...selectedRecords])">删除已选</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <v-dialog v-model="settingsOpen" max-width="560">
      <v-card class="mgs-dialog">
        <v-card-title class="d-flex align-center">
          <v-icon color="primary" class="mr-2">mdi-auto-fix</v-icon>底层接管配置
          <v-spacer />
          <v-btn icon variant="text" @click="settingsOpen = false"><v-icon>mdi-close</v-icon></v-btn>
        </v-card-title>
        <v-card-text>
          <v-alert type="info" variant="tonal" density="compact" class="mb-4">
            配置后，系统将在向 MP 发送整季种子包子后，秘密潜入下载器中精确切除非必要集数。
            v1 仅保存配置并按季订阅，切除逻辑待后续版本，不会删除任何文件。
          </v-alert>
          <div class="text-subtitle-2 text-warning mb-1">⏰ 追剧缓存更新间隔</div>
          <div class="text-caption text-medium-emphasis mb-2">
            用户中心“我的追剧”数据从此缓存读取，设置自动刷新间隔可保持数据新鲜
          </div>
          <v-select
            v-model="settings.cache_refresh_hours"
            :items="cacheOptions"
            item-title="title"
            item-value="value"
            variant="outlined"
            density="compact"
            class="mb-4"
          />
          <div class="text-subtitle-2 text-error mb-1">🚫 屏蔽媒体库</div>
          <div class="text-caption text-medium-emphasis mb-2">选择不参与缺集扫描的媒体库</div>
          <div class="mgs-lib-list">
            <div v-for="lib in libraries" :key="lib.name" class="mgs-lib">
              <v-checkbox-btn v-model="settings.blocked_libraries" :value="lib.name" density="compact" hide-details />
              <div>
                <div>{{ lib.name }}</div>
                <div class="text-caption text-medium-emphasis">
                  {{ lib.series_count ? `${lib.series_count} 部剧集` : '空媒体库' }}
                </div>
              </div>
            </div>
            <div v-if="!libraries.length" class="text-medium-emphasis py-3">未读取到电视剧媒体库</div>
          </div>
          <v-switch v-model="settings.exempt_enabled" label="完结剧集自动免检" color="primary" inset hide-details class="mt-3" />
          <v-switch v-model="settings.takeover_enabled" label="启用底层接管（v1 仅配置）" color="primary" inset hide-details />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="settingsOpen = false">取消</v-btn>
          <v-btn color="primary" :loading="savingSettings" @click="saveSettings">保存</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<script setup>
import { computed, inject, onMounted, onUnmounted, reactive, ref } from 'vue'

const props = defineProps({
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: 'MediaGapScanner' },
  sourcePluginId: { type: String, default: '' },
  show_switch: { type: Boolean, default: true },
})
const emit = defineEmits(['action', 'switch', 'close'])
const toast = inject('moviepilot:toast', null)

const error = ref('')
const report = ref(null)
const running = ref(false)
const progress = ref('')
const starting = ref(false)
const searchText = ref('')
const subscribing = ref('')
const blocking = ref('')
const recordsOpen = ref(false)
const records = ref([])
const recordSearch = ref('')
const recordTab = ref('all')
const selectedRecords = ref([])
const selectAll = ref(false)
const settingsOpen = ref(false)
const libraries = ref([])
const savingSettings = ref(false)
const settings = reactive({
  cache_refresh_hours: 1,
  blocked_libraries: [],
  exempt_enabled: true,
  takeover_enabled: false,
})
const cacheOptions = [
  { title: '不自动刷新', value: 0 },
  { title: '每 1 小时', value: 1 },
  { title: '每 3 小时', value: 3 },
  { title: '每 6 小时', value: 6 },
  { title: '每 12 小时', value: 12 },
  { title: '每 24 小时', value: 24 },
]
let timer = null

const cards = computed(() => report.value?.cards || [])
const scanning = computed(() => running.value)
const filteredCards = computed(() => {
  const text = (searchText.value || '').trim()
  return cards.value.filter(card => !text || card.title.includes(text))
})
const filteredRecords = computed(() => {
  const text = (recordSearch.value || '').trim()
  return records.value.filter(record =>
    (recordTab.value === 'all' || record.type === recordTab.value)
    && (!text || record.title.includes(text)),
  )
})

function unwrap(response) {
  if (response && typeof response === 'object' && 'success' in response && 'data' in response) {
    return { ok: !!response.success, message: response.message || '', data: response.data }
  }
  return { ok: true, message: '', data: response }
}

function requireApi() {
  if (!props.api || typeof props.api.get !== 'function') {
    error.value = '本地预览：无宿主 API'
    return false
  }
  return true
}

async function loadReport() {
  if (!requireApi()) return
  try {
    const { data } = unwrap(await props.api.get(`plugin/${props.pluginId}/report`))
    report.value = data?.report || null
    running.value = !!data?.running
    progress.value = data?.progress || ''
    if (data?.config) applySettings(data.config)
    if (running.value) startPolling()
    else stopPolling()
  } catch (err) {
    error.value = err?.message || String(err)
  }
}

function applySettings(config) {
  if (config.cache_refresh_hours !== undefined) settings.cache_refresh_hours = config.cache_refresh_hours
  if (Array.isArray(config.blocked_libraries)) settings.blocked_libraries = [...config.blocked_libraries]
  if (config.exempt_enabled !== undefined) settings.exempt_enabled = !!config.exempt_enabled
  if (config.takeover_enabled !== undefined) settings.takeover_enabled = !!config.takeover_enabled
}

function startPolling() {
  if (!timer) timer = setInterval(loadReport, 2500)
}
function stopPolling() {
  if (timer) clearInterval(timer)
  timer = null
}

async function startScan() {
  if (!requireApi()) return
  starting.value = true
  error.value = ''
  try {
    const { ok, message } = unwrap(await props.api.post(`plugin/${props.pluginId}/scan`, {}))
    if (ok) {
      toast?.success?.('已开始扫描')
      running.value = true
      startPolling()
    } else {
      error.value = message || '无法开始扫描'
    }
  } catch (err) {
    error.value = err?.message || String(err)
  } finally {
    starting.value = false
  }
}

async function subscribe(card, season) {
  subscribing.value = `${card.key}:${season.season}`
  try {
    const { ok, message } = unwrap(await props.api.post(`plugin/${props.pluginId}/subscribe`, {
      title: card.title,
      year: card.year,
      season: season.season,
      media_source: card.media_source,
      media_id: card.media_id,
    }))
    if (ok) toast?.success?.(message || '一键补齐已提交订阅')
    else toast?.error?.(message || '订阅失败')
  } catch (err) {
    toast?.error?.(err?.message || String(err))
  } finally {
    subscribing.value = ''
  }
}

async function blockCard(card) {
  blocking.value = card.key
  try {
    const { ok, message } = unwrap(await props.api.post(`plugin/${props.pluginId}/block`, {
      key: card.key, title: card.title, year: card.year, poster: card.poster,
    }))
    if (ok) {
      toast?.success?.(message || '已屏蔽全剧')
      if (report.value) report.value.cards = cards.value.filter(c => c.key !== card.key)
    } else {
      toast?.error?.(message || '屏蔽失败')
    }
  } catch (err) {
    toast?.error?.(err?.message || String(err))
  } finally {
    blocking.value = ''
  }
}

async function openRecords() {
  recordsOpen.value = true
  selectedRecords.value = []
  selectAll.value = false
  try {
    const { data } = unwrap(await props.api.get(`plugin/${props.pluginId}/records`))
    records.value = data?.records || []
  } catch (err) {
    toast?.error?.(err?.message || String(err))
  }
}

function toggleSelectAll(value) {
  selectedRecords.value = value ? filteredRecords.value.map(r => r.key) : []
}

async function restoreRecords(keys) {
  const { ok, message, data } = unwrap(await props.api.post(
    `plugin/${props.pluginId}/records/restore`, { keys },
  ))
  if (ok) {
    records.value = data?.records || []
    selectedRecords.value = []
    toast?.success?.(message || '已恢复')
  } else {
    toast?.error?.(message || '恢复失败')
  }
}

async function deleteRecords(keys) {
  const { ok, message, data } = unwrap(await props.api.post(
    `plugin/${props.pluginId}/records/delete`, { keys },
  ))
  if (ok) {
    records.value = data?.records || []
    selectedRecords.value = []
    toast?.success?.(message || '记录已删除')
  } else {
    toast?.error?.(message || '删除失败')
  }
}

async function openSettings() {
  settingsOpen.value = true
  try {
    const { data } = unwrap(await props.api.get(`plugin/${props.pluginId}/options`))
    libraries.value = data?.libraries || []
    if (data?.config) applySettings(data.config)
  } catch (err) {
    toast?.error?.(err?.message || String(err))
  }
}

async function saveSettings() {
  savingSettings.value = true
  try {
    const { ok, message, data } = unwrap(await props.api.post(`plugin/${props.pluginId}/settings`, {
      cache_refresh_hours: Number(settings.cache_refresh_hours),
      blocked_libraries: [...settings.blocked_libraries],
      exempt_enabled: !!settings.exempt_enabled,
      takeover_enabled: !!settings.takeover_enabled,
    }))
    if (ok) {
      if (data?.config) applySettings(data.config)
      toast?.success?.(message || '配置已保存')
      settingsOpen.value = false
    } else {
      toast?.error?.(message || '保存失败')
    }
  } catch (err) {
    toast?.error?.(err?.message || String(err))
  } finally {
    savingSettings.value = false
  }
}

onMounted(loadReport)
onUnmounted(stopPolling)
</script>

<style scoped>
.mgs-page { padding: 16px; }
.mgs-header {
  display: flex; align-items: center; justify-content: space-between;
  gap: 16px; flex-wrap: wrap; padding: 16px 20px; margin-bottom: 16px;
  border-radius: 18px; background: rgba(var(--v-theme-surface), 1);
  box-shadow: 0 2px 14px rgba(0,0,0,.06);
}
.mgs-title-wrap { display: flex; align-items: center; gap: 14px; }
.mgs-logo {
  width: 52px; height: 52px; border-radius: 14px; display: flex;
  align-items: center; justify-content: center;
  background: linear-gradient(135deg, #7c3aed, #4f46e5);
}
.mgs-title { font-size: 24px; font-weight: 800; line-height: 1.2; }
.mgs-subtitle { font-size: 13px; opacity: .55; margin-top: 2px; }
.mgs-tools { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.mgs-search { width: 300px; max-width: 70vw; }
.mgs-grid {
  display: grid; grid-template-columns: repeat(auto-fill, minmax(430px, 1fr)); gap: 18px;
}
@media (max-width: 560px) { .mgs-grid { grid-template-columns: 1fr; } }
.mgs-card {
  display: flex; gap: 16px; padding: 16px; border-radius: 18px;
  background: rgba(var(--v-theme-surface), 1);
  box-shadow: 0 2px 14px rgba(0,0,0,.06); min-height: 230px;
}
.mgs-poster { width: 138px; height: 200px; object-fit: cover; border-radius: 12px; flex: none; }
.mgs-poster-empty {
  display: flex; align-items: center; justify-content: center;
  background: rgba(var(--v-theme-on-surface), .06);
}
.mgs-card-body { flex: 1; min-width: 0; }
.mgs-card-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; }
.mgs-card-title { font-size: 19px; font-weight: 800; }
.mgs-card-actions { display: flex; gap: 6px; flex: none; }
.mgs-card-meta { font-size: 13px; margin: 6px 0 14px; }
.mgs-count {
  display: inline-block; min-width: 24px; text-align: center; padding: 0 6px;
  border-radius: 6px; color: #dc2626; background: rgba(220,38,38,.1); font-weight: 700;
}
.mgs-seasons { max-height: 180px; overflow-y: auto; padding-right: 4px; }
.mgs-season { margin-bottom: 14px; }
.mgs-season-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; }
.mgs-season-name { color: #2563eb; font-weight: 800; }
.mgs-chips { display: flex; flex-wrap: wrap; gap: 7px; }
.mgs-chip {
  min-width: 42px; text-align: center; padding: 5px 8px; border-radius: 8px;
  border: 1px solid rgba(220,38,38,.45); color: #dc2626; font-weight: 700; font-size: 13px;
}
.mgs-dialog { border-radius: 22px; }
.mgs-record {
  display: flex; align-items: center; gap: 12px; padding: 14px 16px;
  margin-bottom: 12px; border-radius: 16px;
  background: rgba(var(--v-theme-on-surface), .035);
}
.mgs-lib-list {
  border: 1px solid rgba(var(--v-theme-on-surface), .12);
  border-radius: 14px; padding: 10px 14px; max-height: 240px; overflow-y: auto;
}
.mgs-lib { display: flex; align-items: center; gap: 10px; padding: 7px 0; }
</style>
