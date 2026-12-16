<template>
  <div class="mwm-page pa-2">
    <div class="d-flex align-center flex-wrap ga-2 mb-3">
      <div>
        <div class="text-h6 font-weight-bold">洗版管理</div>
        <div class="text-caption text-medium-emphasis">
          <template v-if="report">
            {{ report.scanned_at }} 扫描 {{ report.total }} 个文件，{{ units.length }} 部/季待洗版
            （不达标 {{ report.below }} 个<span v-if="report.no_info">，无媒体信息 {{ report.no_info }} 个</span><span
              v-if="report.skipped_items">，分类关闭跳过 {{ report.skipped_items }} 个</span>）
          </template>
          <template v-else>尚未扫描，先点重新扫描按画质阈值体检媒体库</template>
        </div>
      </div>
      <v-spacer />
      <v-text-field v-model="keyword" density="compact" variant="outlined" hide-details
        placeholder="搜索片名" prepend-inner-icon="mdi-magnify" style="max-width:220px" />
      <v-select v-model="filter" :items="filterOptions" density="compact" variant="outlined"
        hide-details style="max-width:150px" />
      <v-btn variant="tonal" prepend-icon="mdi-history" @click="historyDialog = true">历史</v-btn>
      <v-btn variant="tonal" prepend-icon="mdi-refresh" :loading="running" @click="scan">重新扫描</v-btn>
      <v-btn color="primary" prepend-icon="mdi-auto-fix" :loading="washing"
        :disabled="!units.length" @click="washDialog = true">一键洗版</v-btn>
    </div>

    <v-alert v-if="error" type="error" variant="tonal" class="mb-3">{{ error }}</v-alert>
    <v-alert v-if="running || washing" type="info" variant="tonal" class="mb-3">
      {{ washing ? '自动洗版进行中' : '扫描进行中' }}{{ progress ? `：${progress}` : '' }}
    </v-alert>
    <v-alert v-if="report && report.errors && report.errors.length" type="warning" variant="tonal" class="mb-3">
      {{ report.errors.join('；') }}
    </v-alert>
    <v-alert v-if="report && report.skipped_libraries && report.skipped_libraries.length"
      type="info" variant="tonal" density="compact" class="mb-3">
      以下分类已关闭洗版，整库跳过：{{ report.skipped_libraries.join('、') }}
      （共 {{ report.skipped_items }} 个文件）
    </v-alert>

    <v-row dense>
      <v-col v-for="unit in visibleUnits" :key="unit.key" cols="12" md="6" lg="4">
        <v-card variant="tonal" :class="{ 'opacity-50': ignored.includes(unit.key) }">
          <v-card-text>
            <div class="d-flex align-start">
              <div class="font-weight-bold text-truncate">
                {{ unit.title }}
                <span v-if="unit.season" class="text-medium-emphasis">S{{ String(unit.season).padStart(2, '0') }}</span>
                <span v-if="unit.year" class="text-caption text-medium-emphasis">({{ unit.year }})</span>
              </div>
              <v-spacer />
              <v-chip size="small" color="error" variant="tonal">{{ unit.episode_count }} 个不达标</v-chip>
            </div>
            <div class="text-caption text-medium-emphasis mt-1">
              {{ (unit.libraries && unit.libraries.length ? unit.libraries : [unit.library]).join('、') }}
              · 当前 {{ specText(unit.spec) }}
            </div>
            <div v-if="unit.rule_summaries && unit.rule_summaries.length"
              class="d-flex flex-wrap ga-1 mt-1">
              <v-chip v-for="label in unit.rule_summaries" :key="label" size="x-small"
                :color="label.includes('分类规则') ? 'primary' : undefined" variant="tonal">
                {{ label }}
              </v-chip>
            </div>
            <div v-else-if="unit.rule_summary" class="text-caption text-medium-emphasis mt-1">
              {{ unit.rule_library ? `${unit.rule_library}分类规则` : '全局规则' }}：{{ unit.rule_summary }}
            </div>
            <div v-if="unit.episodes && unit.episodes.length" class="text-caption mt-1">
              集号：{{ unit.episodes.join(', ') }}
            </div>
            <div class="d-flex flex-wrap ga-1 mt-2">
              <v-chip v-for="reason in unit.reasons" :key="reason" size="x-small" color="warning" variant="outlined">
                {{ reason }}
              </v-chip>
              <v-chip v-if="ignored.includes(unit.key)" size="x-small" variant="outlined">已放弃</v-chip>
              <v-chip v-if="submittedKeys.includes(unit.key)" size="x-small" color="success" variant="tonal">已提交</v-chip>
            </div>
          </v-card-text>
          <v-card-actions>
            <v-btn size="small" variant="text" prepend-icon="mdi-magnify"
              :loading="searchingKey === unit.key" @click="searchCandidates(unit)">搜索候选</v-btn>
            <v-spacer />
            <v-btn v-if="ignored.includes(unit.key)" size="small" variant="text"
              @click="toggleIgnore(unit, true)">恢复洗版</v-btn>
            <v-btn v-else size="small" variant="text" @click="toggleIgnore(unit, false)">放弃</v-btn>
          </v-card-actions>
        </v-card>
      </v-col>
    </v-row>
    <div v-if="report && !visibleUnits.length" class="text-center text-medium-emphasis py-8">
      没有符合条件的待洗版条目
    </div>

    <v-dialog v-model="washDialog" max-width="480">
      <v-card>
        <v-card-title>一键洗版确认</v-card-title>
        <v-card-text>
          将对全部待洗版条目（已放弃、已提交的除外）自动搜索更优版本并提交下载，
          单季不达标集数超过上限的季会跳过。插件不删除任何文件，新版本由 MoviePilot 整理入库替换。
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="washDialog = false">取消</v-btn>
          <v-btn color="primary" @click="washAll">确认洗版</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <v-dialog v-model="candidateDialog" max-width="860">
      <v-card>
        <v-card-title>
          {{ candidateUnit ? candidateUnit.title : '' }}
          <span v-if="candidateUnit && candidateUnit.season">S{{ String(candidateUnit.season).padStart(2, '0') }}</span>
          候选资源
        </v-card-title>
        <v-card-text>
          <div v-if="!candidates.length" class="text-medium-emphasis">未搜索到候选资源</div>
          <v-list density="compact">
            <v-list-item v-for="cand in candidates" :key="cand.id">
              <v-list-item-title class="text-body-2">{{ cand.title }}</v-list-item-title>
              <v-list-item-subtitle>
                {{ cand.site_name }} · {{ cand.resolution }} {{ cand.codec }} {{ cand.source }}
                <span v-if="cand.hdr">· HDR</span><span v-if="cand.cn_sub">· 中字</span>
                · {{ cand.size_gb }}GB · 做种 {{ cand.seeders }}
                <span v-if="cand.free">· 免费</span>
                <v-chip v-if="cand.upgrade" size="x-small" color="success" variant="tonal" class="ml-1">更优版本</v-chip>
              </v-list-item-subtitle>
              <template #append>
                <v-btn size="small" color="primary" variant="tonal"
                  :loading="submittingId === cand.id" @click="submitCandidate(cand)">提交下载</v-btn>
              </template>
            </v-list-item>
          </v-list>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="candidateDialog = false">关闭</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <v-dialog v-model="historyDialog" max-width="760">
      <v-card>
        <v-card-title>洗版历史</v-card-title>
        <v-card-text>
          <div v-if="!history.length" class="text-medium-emphasis">暂无记录</div>
          <v-list density="compact">
            <v-list-item v-for="(item, idx) in history" :key="idx">
              <v-list-item-title class="text-body-2">
                {{ item.title }}<span v-if="item.season"> S{{ String(item.season).padStart(2, '0') }}</span>
                <v-chip size="x-small" class="ml-1" :color="statusColor(item.status)" variant="tonal">
                  {{ statusText(item.status) }}
                </v-chip>
              </v-list-item-title>
              <v-list-item-subtitle>
                {{ item.time }}<span v-if="item.candidate"> · {{ item.candidate }}</span>
                <span v-if="item.detail"> · {{ item.detail }}</span>
              </v-list-item-subtitle>
            </v-list-item>
          </v-list>
        </v-card-text>
        <v-card-actions>
          <v-btn variant="text" color="error" :disabled="!history.length" @click="clearHistory">清空历史</v-btn>
          <v-spacer />
          <v-btn variant="text" @click="historyDialog = false">关闭</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

const props = defineProps({
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: 'MediaWashManager' },
})

const report = ref(null)
const ignored = ref([])
const history = ref([])
const running = ref(false)
const washing = ref(false)
const progress = ref('')
const error = ref('')
const keyword = ref('')
const filter = ref('all')
const filterOptions = [
  { title: '全部', value: 'all' },
  { title: '电影', value: 'movie' },
  { title: '剧集', value: 'tv' },
  { title: '已放弃', value: 'ignored' },
]
const washDialog = ref(false)
const candidateDialog = ref(false)
const historyDialog = ref(false)
const candidateUnit = ref(null)
const candidates = ref([])
const searchingKey = ref('')
const submittingId = ref('')
let timer = null

const units = computed(() => (report.value && report.value.units) || [])
const submittedKeys = computed(() =>
  history.value.filter(h => h.status === 'submitted').map(h => h.unit_key))
const visibleUnits = computed(() => units.value.filter(unit => {
  if (keyword.value && !unit.title.includes(keyword.value)) return false
  if (filter.value === 'movie' && unit.kind !== 'movie') return false
  if (filter.value === 'tv' && unit.kind !== 'tv') return false
  if (filter.value === 'ignored' && !ignored.value.includes(unit.key)) return false
  return true
}))

function unwrap(response) {
  if (response && typeof response === 'object' && 'success' in response) {
    if (!response.success) throw new Error(response.message || '请求失败')
    return response.data
  }
  return response
}

function specText(spec) {
  if (!spec) return '未知'
  const parts = [spec.resolution, spec.codec]
  if (spec.bitrate_mbps) parts.push(`${spec.bitrate_mbps}Mbps`)
  if (spec.hdr) parts.push('HDR')
  if (spec.cn_sub) parts.push('中字')
  return parts.filter(Boolean).join(' ')
}

function statusText(status) {
  return { submitted: '已提交', failed: '失败', skipped: '跳过' }[status] || status
}
function statusColor(status) {
  return { submitted: 'success', failed: 'error', skipped: 'warning' }[status] || 'default'
}

async function load() {
  if (!props.api || typeof props.api.get !== 'function') return
  try {
    const data = unwrap(await props.api.get(`plugin/${props.pluginId}/report`)) || {}
    report.value = data.report || null
    ignored.value = data.ignored || []
    history.value = data.history || []
    running.value = !!data.running
    washing.value = !!data.washing
    progress.value = data.progress || ''
    error.value = ''
    if ((running.value || washing.value) && !timer) {
      timer = setInterval(load, 5000)
    } else if (!running.value && !washing.value && timer) {
      clearInterval(timer)
      timer = null
    }
  } catch (err) {
    error.value = err?.message || String(err)
  }
}

async function scan() {
  try {
    unwrap(await props.api.post(`plugin/${props.pluginId}/scan`, {}))
    running.value = true
    await load()
  } catch (err) {
    error.value = err?.message || String(err)
  }
}

async function washAll() {
  washDialog.value = false
  try {
    unwrap(await props.api.post(`plugin/${props.pluginId}/wash_all`, { confirmed: true }))
    washing.value = true
    await load()
  } catch (err) {
    error.value = err?.message || String(err)
  }
}

async function searchCandidates(unit) {
  searchingKey.value = unit.key
  try {
    const data = unwrap(await props.api.post(
      `plugin/${props.pluginId}/candidates`, { unit_key: unit.key })) || {}
    candidateUnit.value = data.unit || unit
    candidates.value = data.candidates || []
    candidateDialog.value = true
  } catch (err) {
    error.value = err?.message || String(err)
  } finally {
    searchingKey.value = ''
  }
}

async function submitCandidate(cand) {
  submittingId.value = cand.id
  try {
    unwrap(await props.api.post(`plugin/${props.pluginId}/submit`, {
      unit_key: candidateUnit.value.key, candidate_id: cand.id, confirmed: true,
    }))
    candidateDialog.value = false
    await load()
  } catch (err) {
    error.value = err?.message || String(err)
  } finally {
    submittingId.value = ''
  }
}

async function toggleIgnore(unit, remove) {
  try {
    unwrap(await props.api.post(`plugin/${props.pluginId}/ignore`,
      { unit_key: unit.key, remove }))
    await load()
  } catch (err) {
    error.value = err?.message || String(err)
  }
}

async function clearHistory() {
  try {
    unwrap(await props.api.post(`plugin/${props.pluginId}/history/clear`, {}))
    history.value = []
  } catch (err) {
    error.value = err?.message || String(err)
  }
}

onMounted(load)
onBeforeUnmount(() => { if (timer) clearInterval(timer) })
</script>
