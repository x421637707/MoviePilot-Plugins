<template>
  <div class="mgf-page">
    <v-card variant="flat">
      <v-card-title class="d-flex align-center flex-wrap ga-2">
        查漏补缺
        <v-chip v-if="report" size="small" variant="tonal">
          剧集缺失 {{ report.tv_units }} 季 · 合集缺片 {{ report.collection_units }} 部
        </v-chip>
        <v-spacer />
        <v-btn size="small" variant="tonal" prepend-icon="mdi-shield-off-outline"
          @click="rulesDialog = true">忽略规则（{{ ignoreRules.length }}）</v-btn>
        <v-btn size="small" variant="tonal" prepend-icon="mdi-rss"
          :disabled="!filteredUnits.length || running" @click="confirmSubscribeAll = true">
          批量订阅</v-btn>
        <v-btn v-if="running" size="small" color="error" variant="tonal"
          prepend-icon="mdi-stop" @click="stopScan">停止扫描</v-btn>
        <v-btn v-else size="small" color="primary" variant="tonal"
          prepend-icon="mdi-magnify-scan" :loading="scanning" @click="startScan">开始查漏</v-btn>
      </v-card-title>
      <v-card-text>
        <v-alert v-if="message" :type="messageType" variant="tonal" density="compact"
          class="mb-3" closable @click:close="message = ''">{{ message }}</v-alert>
        <v-alert v-if="lastError" type="error" variant="tonal" density="compact" class="mb-3">
          上次扫描失败：{{ lastError }}（已保留上次结果）</v-alert>
        <v-progress-linear v-if="running" indeterminate color="primary" class="mb-2" />
        <div v-if="running" class="text-caption text-medium-emphasis mb-3">{{ progress || '扫描中…' }}</div>

        <div v-if="report" class="text-caption text-medium-emphasis mb-3">
          上次扫描 {{ report.scanned_at }}，耗时 {{ report.duration }} 秒；
          查剧集 {{ report.stats?.series || 0 }} 部（无 TMDB 跳过 {{ report.stats?.series_no_tmdb || 0 }}）、
          电影 {{ report.stats?.movies || 0 }} 部、合集 {{ report.stats?.collections || 0 }} 个
          <span v-if="report.only_subscribed">；仅查订阅中的季</span>
          <span v-if="report.errors?.length">；错误 {{ report.errors.length }} 项</span>
        </div>

        <v-row dense class="mb-2">
          <v-col cols="12" md="3">
            <v-btn-toggle v-model="kindFilter" mandatory density="compact" variant="outlined">
              <v-btn value="all" size="small">全部</v-btn>
              <v-btn value="tv" size="small">剧集</v-btn>
              <v-btn value="collection" size="small">合集</v-btn>
            </v-btn-toggle>
          </v-col>
          <v-col cols="6" md="2">
            <v-select v-model="gapFilter" :items="gapOptions" label="缺失类型"
              variant="outlined" density="compact" hide-details />
          </v-col>
          <v-col cols="6" md="3">
            <v-select v-model="libraryFilter" :items="libraryOptions" label="媒体库"
              variant="outlined" density="compact" hide-details clearable />
          </v-col>
          <v-col cols="12" md="4">
            <v-text-field v-model="keyword" label="搜索标题" variant="outlined" density="compact"
              hide-details clearable prepend-inner-icon="mdi-magnify" />
          </v-col>
        </v-row>

        <div v-if="!report" class="text-medium-emphasis py-6 text-center">
          还没有扫描结果，点「开始查漏」扫描媒体库。</div>
        <div v-else-if="!filteredUnits.length" class="text-medium-emphasis py-6 text-center">
          当前筛选下没有缺失项。</div>

        <v-row dense>
          <v-col v-for="unit in filteredUnits" :key="unit.key" cols="12" md="6" lg="4">
            <v-card variant="outlined" class="h-100">
              <div class="d-flex">
                <v-img v-if="unit.poster" :src="unit.poster" width="84" height="126"
                  cover class="flex-shrink-0" />
                <div class="pa-3 flex-grow-1" style="min-width: 0">
                  <div class="font-weight-bold text-truncate" :title="unit.title">
                    {{ unit.title }}<span v-if="unit.year" class="text-medium-emphasis"> ({{ unit.year }})</span>
                  </div>
                  <div class="text-caption mt-1">
                    <v-chip v-if="unit.kind === 'tv'" size="x-small" color="primary" variant="tonal">
                      第 {{ unit.season }} 季 · {{ unit.whole_season ? '整季缺失' : `缺 ${unit.missing.length} 集` }}
                    </v-chip>
                    <v-chip v-else size="x-small" color="secondary" variant="tonal">
                      合集缺片</v-chip>
                    <span class="text-medium-emphasis ml-1">{{ (unit.libraries || []).join(' / ') }}</span>
                  </div>
                  <div v-if="unit.kind === 'tv'" class="text-caption text-medium-emphasis mt-1">
                    已播 {{ unit.aired }} 集，已有 {{ unit.existing_count }} 集
                    <span v-if="unit.start_episode > 1">，从第 {{ unit.start_episode }} 集起查</span>
                  </div>
                  <div v-else class="text-caption text-medium-emphasis mt-1">
                    {{ unit.collection_name }}<span v-if="unit.first_air_date"> · {{ unit.first_air_date }}</span>
                  </div>
                  <div v-if="unit.kind === 'tv' && !unit.whole_season"
                    class="text-caption mt-1" style="word-break: break-all">
                    缺集：{{ unit.missing.join(', ') }}</div>
                </div>
              </div>
              <v-card-actions class="flex-wrap">
                <v-btn size="small" variant="text" @click="openDetail(unit)">详情</v-btn>
                <v-btn size="small" variant="text" :loading="searchingKey === unit.key"
                  @click="openCandidates(unit)">MP 搜索</v-btn>
                <v-btn size="small" variant="text" color="primary"
                  :loading="subscribingKey === unit.key" @click="subscribe(unit)">MP 订阅</v-btn>
                <v-spacer />
                <v-menu>
                  <template #activator="{ props: menuProps }">
                    <v-btn size="small" variant="text" v-bind="menuProps">更多</v-btn>
                  </template>
                  <v-list density="compact">
                    <v-list-item title="标记存在（仅本次）" @click="dismiss(unit)" />
                    <v-list-item title="删除（仅本次）" @click="dismiss(unit)" />
                    <v-list-item v-if="unit.kind === 'tv'" title="忽略…"
                      @click="openIgnore(unit)" />
                  </v-list>
                </v-menu>
              </v-card-actions>
            </v-card>
          </v-col>
        </v-row>
      </v-card-text>
    </v-card>

    <!-- 季度/影片详情 -->
    <v-dialog v-model="detailDialog" max-width="640">
      <v-card v-if="detailUnit">
        <v-card-title>{{ detailUnit.title }}
          <span v-if="detailUnit.kind === 'tv'">第 {{ detailUnit.season }} 季</span>
        </v-card-title>
        <v-card-text>
          <div class="text-caption text-medium-emphasis mb-2">
            <span v-if="detailUnit.first_air_date">首播/上映 {{ detailUnit.first_air_date }}；</span>
            <span v-if="detailUnit.kind === 'tv'">共 {{ detailUnit.episode_count }} 集，
              已播 {{ detailUnit.aired }} 集，已有 {{ detailUnit.existing_count }} 集，缺 {{ detailUnit.missing.length }} 集</span>
            <span v-else>{{ detailUnit.collection_name }}</span>
          </div>
          <p v-if="detailUnit.overview" class="mb-3">{{ detailUnit.overview }}</p>
          <div v-if="detailUnit.kind === 'tv'">
            <div class="text-subtitle-2 mb-1">缺失集</div>
            <v-chip v-for="ep in detailUnit.missing" :key="ep" size="small" class="ma-1" color="error" variant="tonal">
              E{{ ep }}<span v-if="detailUnit.episode_names?.[ep]"> {{ detailUnit.episode_names[ep] }}</span>
            </v-chip>
          </div>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="detailDialog = false">关闭</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 忽略规则设置 -->
    <v-dialog v-model="ignoreDialog" max-width="480">
      <v-card v-if="ignoreUnit">
        <v-card-title>忽略「{{ ignoreUnit.title }}」</v-card-title>
        <v-card-text>
          <v-radio-group v-model="ignoreType">
            <v-radio :label="`忽略第 ${ignoreUnit.season} 季（以后扫描不再提示这一季）`" value="season" />
            <v-radio label="忽略整部剧" value="show" />
            <v-radio :label="`从第 N 集开始查（之前的缺集不算缺失）`" value="from_episode" />
          </v-radio-group>
          <v-text-field v-if="ignoreType === 'from_episode'" v-model.number="ignoreStart"
            label="起始集" type="number" min="1" variant="outlined" density="compact"
            :hint="`默认库内最新一集之后（${(ignoreUnit.latest_existing || 0) + 1}）`" persistent-hint />
          <div class="text-caption text-medium-emphasis mt-2">
            忽略规则按 TMDB ID 记录，换库重建后仍生效；可在「忽略规则」里删除恢复。</div>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="ignoreDialog = false">取消</v-btn>
          <v-btn color="primary" :loading="savingIgnore" @click="saveIgnore">保存忽略</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 忽略规则管理 -->
    <v-dialog v-model="rulesDialog" max-width="640">
      <v-card>
        <v-card-title>忽略规则</v-card-title>
        <v-card-text>
          <div v-if="!ignoreRules.length" class="text-medium-emphasis">暂无忽略规则。</div>
          <v-list v-else density="compact">
            <v-list-item v-for="rule in ignoreRules" :key="rule.key"
              :title="rule.title || rule.tmdb_id" :subtitle="ruleLabel(rule)">
              <template #append>
                <v-btn size="small" variant="text" color="error"
                  @click="deleteRule(rule)">删除</v-btn>
              </template>
            </v-list-item>
          </v-list>
          <div class="text-caption text-medium-emphasis mt-2">删除后下次扫描恢复检查。</div>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="rulesDialog = false">关闭</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- MP 搜索候选 -->
    <v-dialog v-model="candidatesDialog" max-width="860">
      <v-card>
        <v-card-title class="d-flex align-center">
          MP 搜索：{{ candidateUnit?.title }}
          <span v-if="candidateUnit?.kind === 'tv'">第 {{ candidateUnit.season }} 季</span>
          <v-chip v-if="candidatesCached" size="x-small" variant="tonal" class="ml-2">缓存结果</v-chip>
          <v-spacer />
          <v-btn size="small" variant="text" :loading="searchingKey === candidateUnit?.key"
            @click="openCandidates(candidateUnit, true)">重新搜索</v-btn>
        </v-card-title>
        <v-card-text>
          <div v-if="!candidates.length" class="text-medium-emphasis">没有找到匹配的资源。</div>
          <v-list v-else density="compact">
            <v-list-item v-for="cand in candidates" :key="cand.id">
              <v-list-item-title class="text-body-2" style="white-space: normal">{{ cand.title }}</v-list-item-title>
              <v-list-item-subtitle>
                {{ cand.site_name }} · {{ cand.resolution }} {{ cand.codec }} {{ cand.source }}
                <span v-if="cand.hdr">· HDR</span><span v-if="cand.cn_sub">· 中字</span>
                · {{ cand.size_gb }} GB · 做种 {{ cand.seeders }}
                <span v-if="cand.free">· 免费</span>
              </v-list-item-subtitle>
              <template #append>
                <v-btn size="small" color="primary" variant="tonal"
                  :loading="submittingId === cand.id" @click="submitCandidate(cand)">下载</v-btn>
              </template>
            </v-list-item>
          </v-list>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="candidatesDialog = false">关闭</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 批量订阅确认 -->
    <v-dialog v-model="confirmSubscribeAll" max-width="480">
      <v-card>
        <v-card-title>批量订阅补齐</v-card-title>
        <v-card-text>
          将为当前筛选的 {{ filteredUnits.length }} 项逐个创建 MP 订阅（剧集按季、带起始集）。
          已有订阅会跳过。确认执行？
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="confirmSubscribeAll = false">取消</v-btn>
          <v-btn color="primary" @click="subscribeAll">确认订阅</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'

const props = defineProps({
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: 'MediaGapFinder' },
})

const report = ref(null)
const ignoreRules = ref([])
const running = ref(false)
const progress = ref('')
const lastError = ref('')
const message = ref('')
const messageType = ref('success')
const scanning = ref(false)
const kindFilter = ref('all')
const gapFilter = ref('all')
const libraryFilter = ref(null)
const keyword = ref('')
const detailDialog = ref(false)
const detailUnit = ref(null)
const ignoreDialog = ref(false)
const ignoreUnit = ref(null)
const ignoreType = ref('season')
const ignoreStart = ref(1)
const savingIgnore = ref(false)
const rulesDialog = ref(false)
const candidatesDialog = ref(false)
const candidateUnit = ref(null)
const candidates = ref([])
const candidatesCached = ref(false)
const searchingKey = ref('')
const subscribingKey = ref('')
const submittingId = ref('')
const confirmSubscribeAll = ref(false)
let pollTimer = null

const gapOptions = [
  { title: '全部缺失', value: 'all' },
  { title: '整季缺失', value: 'whole' },
  { title: '缺集', value: 'episodes' },
]

const libraryOptions = computed(() => {
  const names = new Set()
  ;(report.value?.units || []).forEach(u => (u.libraries || []).forEach(n => names.add(n)))
  return [...names]
})

const filteredUnits = computed(() => {
  let units = report.value?.units || []
  if (kindFilter.value !== 'all') units = units.filter(u => u.kind === kindFilter.value)
  if (gapFilter.value === 'whole') units = units.filter(u => u.kind === 'tv' && u.whole_season)
  if (gapFilter.value === 'episodes') units = units.filter(u => u.kind === 'tv' && !u.whole_season)
  if (libraryFilter.value) units = units.filter(u => (u.libraries || []).includes(libraryFilter.value))
  const kw = (keyword.value || '').trim().toLowerCase()
  if (kw) units = units.filter(u =>
    u.title.toLowerCase().includes(kw) ||
    (u.collection_name || '').toLowerCase().includes(kw))
  return units
})

function unwrap(response) {
  if (response && typeof response === 'object' && 'success' in response && 'data' in response) {
    if (response.message) showMessage(response.message, response.success ? 'success' : 'error')
    return response.data
  }
  return response
}

function showMessage(text, type = 'success') {
  message.value = text
  messageType.value = type
}

async function loadReport() {
  if (!props.api || typeof props.api.get !== 'function') return
  try {
    const data = unwrap(await props.api.get(`plugin/${props.pluginId}/report`)) || {}
    report.value = data.report || null
    ignoreRules.value = data.ignore_rules || []
    running.value = !!data.running
    progress.value = data.progress || ''
    lastError.value = data.last_error || ''
    if (running.value && !pollTimer) {
      pollTimer = setInterval(loadReport, 3000)
    } else if (!running.value && pollTimer) {
      clearInterval(pollTimer)
      pollTimer = null
    }
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  }
}

async function startScan() {
  scanning.value = true
  try {
    unwrap(await props.api.post(`plugin/${props.pluginId}/scan`, {}))
    running.value = true
    await loadReport()
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  } finally {
    scanning.value = false
  }
}

async function stopScan() {
  try {
    unwrap(await props.api.post(`plugin/${props.pluginId}/scan/stop`, {}))
    await loadReport()
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  }
}

function openDetail(unit) {
  detailUnit.value = unit
  detailDialog.value = true
}

async function subscribe(unit) {
  subscribingKey.value = unit.key
  try {
    unwrap(await props.api.post(`plugin/${props.pluginId}/subscribe`, { unit_key: unit.key }))
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  } finally {
    subscribingKey.value = ''
  }
}

async function subscribeAll() {
  confirmSubscribeAll.value = false
  try {
    unwrap(await props.api.post(`plugin/${props.pluginId}/subscribe_all`, {
      confirmed: true,
      keys: filteredUnits.value.map(u => u.key),
    }))
    running.value = true
    await loadReport()
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  }
}

async function dismiss(unit) {
  try {
    const data = unwrap(await props.api.post(
      `plugin/${props.pluginId}/dismiss`, { unit_key: unit.key })) || {}
    if (data.report !== undefined) report.value = data.report
    ignoreRules.value = data.ignore_rules || ignoreRules.value
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  }
}

function openIgnore(unit) {
  ignoreUnit.value = unit
  ignoreType.value = 'season'
  ignoreStart.value = (unit.latest_existing || 0) + 1
  ignoreDialog.value = true
}

async function saveIgnore() {
  const unit = ignoreUnit.value
  savingIgnore.value = true
  try {
    const data = unwrap(await props.api.post(`plugin/${props.pluginId}/ignore`, {
      tmdb_id: unit.tmdb_id,
      title: unit.title,
      type: ignoreType.value,
      season: unit.season,
      start_episode: Number(ignoreStart.value) || 1,
    })) || {}
    ignoreRules.value = data.ignore_rules || ignoreRules.value
    ignoreDialog.value = false
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  } finally {
    savingIgnore.value = false
  }
}

function ruleLabel(rule) {
  if (rule.type === 'show') return '忽略整剧'
  if (rule.type === 'season') return `忽略第 ${rule.season} 季`
  return `第 ${rule.season} 季从第 ${rule.start_episode} 集开始查`
}

async function deleteRule(rule) {
  try {
    const data = unwrap(await props.api.post(
      `plugin/${props.pluginId}/ignore_rules/delete`, { keys: [rule.key] })) || {}
    ignoreRules.value = data.ignore_rules || []
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  }
}

async function openCandidates(unit, refresh = false) {
  if (!unit) return
  candidateUnit.value = unit
  searchingKey.value = unit.key
  try {
    const data = unwrap(await props.api.post(
      `plugin/${props.pluginId}/candidates`,
      { unit_key: unit.key, refresh })) || {}
    candidates.value = data.candidates || []
    candidatesCached.value = !!data.cached
    candidatesDialog.value = true
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  } finally {
    searchingKey.value = ''
  }
}

async function submitCandidate(cand) {
  submittingId.value = cand.id
  try {
    unwrap(await props.api.post(`plugin/${props.pluginId}/submit`, {
      unit_key: candidateUnit.value.key,
      candidate_id: cand.id,
      confirmed: true,
    }))
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  } finally {
    submittingId.value = ''
  }
}

onMounted(loadReport)
onUnmounted(() => { if (pollTimer) clearInterval(pollTimer) })
</script>
