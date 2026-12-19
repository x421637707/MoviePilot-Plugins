<template>
  <div class="mwm-page pa-2">
    <div class="d-flex align-center flex-wrap ga-2 mb-2">
      <div style="min-width:220px">
        <div class="text-h6 font-weight-bold">洗版管理</div>
        <div class="text-caption text-medium-emphasis">
          <template v-if="report">
            {{ report.scanned_at }} 扫描 {{ report.total }} 个文件，{{ units.length }} 部/季待洗版
            （不达标 {{ report.below }} 个<span v-if="report.no_info">，无媒体信息 {{ report.no_info }} 个</span><span
              v-if="report.skipped_items">，分类关闭跳过 {{ report.skipped_items }} 个</span>）
          </template>
          <template v-else>尚未扫描，先点重新扫描按画质阈值体检媒体库</template>
        </div>
        <div v-if="limits.batch_wash_limit" class="text-caption text-medium-emphasis">
          批量上限 {{ limits.batch_wash_limit }} 项/次 · 定时上限 {{ limits.auto_wash_limit }} 项/次 ·
          提交后 {{ limits.retry_window_days }} 天内不重复洗版
        </div>
      </div>
      <v-spacer />
      <v-text-field v-model="keyword" density="compact" variant="outlined" hide-details
        placeholder="搜索片名" prepend-inner-icon="mdi-magnify" class="mwm-search" />
      <v-select v-model="filter" :items="filterOptions" density="compact" variant="outlined"
        hide-details style="max-width:170px;min-width:130px" />
      <v-select v-model="sortBy" :items="sortOptions" density="compact" variant="outlined"
        hide-details style="max-width:170px;min-width:130px" />
    </div>

    <div class="d-flex align-center flex-wrap ga-2 mb-3">
      <v-btn variant="tonal" prepend-icon="mdi-history" @click="historyDialog = true">历史</v-btn>
      <v-btn v-if="lastAction" variant="tonal" prepend-icon="mdi-receipt-text-outline"
        @click="receiptDialog = true">
        上次回执（提交 {{ lastAction.submitted }} · 失败 {{ lastAction.failed }}）
      </v-btn>
      <v-spacer />
      <v-btn variant="tonal" prepend-icon="mdi-refresh" :loading="running" @click="scan">重新扫描</v-btn>
      <v-btn variant="tonal" prepend-icon="mdi-checkbox-multiple-marked-outline"
        :disabled="!selected.length || washing" @click="openPreview('selected')">
        洗版所选（{{ selected.length }}）
      </v-btn>
      <v-btn color="primary" prepend-icon="mdi-auto-fix" :loading="washing"
        :disabled="!units.length" @click="openPreview('all')">一键洗版</v-btn>
    </div>

    <v-alert v-if="error" type="error" variant="tonal" class="mb-3" closable
      @click:close="error = ''">{{ error }}</v-alert>
    <v-alert v-if="notice" type="success" variant="tonal" class="mb-3" closable
      @click:close="notice = ''">{{ notice }}</v-alert>
    <v-alert v-if="running || washing" type="info" variant="tonal" class="mb-3">
      {{ washing ? '批量洗版进行中' : '扫描进行中' }}{{ progress ? `：${progress}` : '' }}
    </v-alert>
    <v-alert v-if="report && report.errors && report.errors.length" type="warning" variant="tonal" class="mb-3">
      {{ report.errors.join('；') }}
    </v-alert>
    <v-alert v-if="report && report.skipped_libraries && report.skipped_libraries.length"
      type="info" variant="tonal" density="compact" class="mb-3">
      以下分类已关闭洗版，整库跳过：{{ report.skipped_libraries.join('、') }}
      （共 {{ report.skipped_items }} 个文件）
    </v-alert>

    <div v-if="units.length" class="d-flex align-center flex-wrap ga-2 mb-2">
      <span class="text-caption text-medium-emphasis">
        筛选后 {{ visibleUnits.length }} 项 · 已勾选 {{ selected.length }} 项
      </span>
      <v-btn size="x-small" variant="text" @click="selectPage">全选本页</v-btn>
      <v-btn size="x-small" variant="text" :disabled="!selected.length"
        @click="selected = []">清空勾选</v-btn>
      <v-spacer />
      <v-select v-model="pageSize" :items="[12, 24, 48, 96]" density="compact"
        variant="outlined" hide-details label="每页" style="max-width:110px" />
    </div>

    <v-row dense>
      <v-col v-for="unit in pagedUnits" :key="unit.key" cols="12" sm="6" lg="4">
        <v-card variant="tonal" :class="{ 'opacity-60': ignored.includes(unit.key) }">
          <v-card-text>
            <div class="d-flex align-start ga-1">
              <v-checkbox-btn v-model="selected" :value="unit.key" density="compact"
                hide-details :disabled="ignored.includes(unit.key)" />
              <div class="font-weight-bold" style="min-width:0">
                <span class="text-truncate d-inline-block" style="max-width:100%">
                  {{ unit.title }}
                  <span v-if="unit.season" class="text-medium-emphasis">S{{ String(unit.season).padStart(2, '0') }}</span>
                  <span v-if="unit.year" class="text-caption text-medium-emphasis">({{ unit.year }})</span>
                </span>
              </div>
              <v-spacer />
              <v-chip size="small" color="error" variant="tonal" class="flex-shrink-0">
                {{ unit.kind === 'tv' ? `${unit.episode_count} 集不达标` : '不达标' }}
              </v-chip>
            </div>
            <div class="text-caption text-medium-emphasis mt-1">
              {{ (unit.libraries && unit.libraries.length ? unit.libraries : [unit.library]).join('、') }}
              · 当前 {{ specText(unit.spec) }}
              <span v-if="unit.file_count && unit.file_count !== unit.episode_count">
                · {{ unit.file_count }} 个文件</span>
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
              集号：{{ episodeText(unit.episodes) }}
            </div>
            <div class="d-flex flex-wrap ga-1 mt-2">
              <v-chip v-for="reason in unit.reasons" :key="reason" size="x-small" color="warning" variant="outlined">
                {{ reason }}
              </v-chip>
              <v-chip v-if="unit.ended" size="x-small" color="info" variant="tonal">已完结</v-chip>
              <v-chip v-if="ignored.includes(unit.key)" size="x-small" variant="outlined">已放弃</v-chip>
              <v-chip v-if="washState(unit) === 'recent_submitted'" size="x-small" color="success" variant="tonal">
                已提交 · {{ unit.wash_state.days_left }} 天后可重试
              </v-chip>
              <v-chip v-else-if="washState(unit) === 'submitted_expired'" size="x-small" color="success" variant="outlined">
                已提交过 · 可重试
              </v-chip>
              <v-chip v-else-if="washState(unit) === 'failed'" size="x-small" color="error" variant="tonal">
                上次失败
              </v-chip>
              <v-chip v-else-if="washState(unit) === 'skipped'" size="x-small" color="warning" variant="tonal">
                上次跳过
              </v-chip>
            </div>
          </v-card-text>
          <v-card-actions>
            <v-btn size="small" variant="text" prepend-icon="mdi-magnify"
              :loading="searchingKey === unit.key" @click="searchCandidates(unit)">搜索候选</v-btn>
            <v-btn v-if="washState(unit) === 'recent_submitted'" size="small" variant="text"
              @click="resetSubmitted(unit)">重置已提交</v-btn>
            <v-spacer />
            <v-btn v-if="ignored.includes(unit.key)" size="small" variant="text"
              @click="toggleIgnore(unit, true)">恢复洗版</v-btn>
            <v-btn v-else size="small" variant="text" @click="toggleIgnore(unit, false)">放弃</v-btn>
          </v-card-actions>
        </v-card>
      </v-col>
    </v-row>

    <div v-if="report && units.length && !visibleUnits.length"
      class="text-center text-medium-emphasis py-8">
      没有符合当前筛选/搜索条件的条目
    </div>
    <div v-else-if="report && !units.length" class="text-center text-medium-emphasis py-8">
      媒体库全部达标，没有待洗版条目
    </div>
    <div v-else-if="!report" class="text-center text-medium-emphasis py-8">
      还没有扫描报告，点「重新扫描」开始体检
    </div>

    <div v-if="pageCount > 1" class="d-flex justify-center mt-3">
      <v-pagination v-model="page" :length="pageCount" density="compact" />
    </div>

    <v-dialog v-model="previewDialog" max-width="640">
      <v-card>
        <v-card-title>批量洗版预览</v-card-title>
        <v-card-text>
          <div v-if="previewLoading" class="text-medium-emphasis">正在计算计划…</div>
          <template v-else-if="plan">
            <v-alert v-if="plan.truncated" type="warning" variant="tonal" density="compact" class="mb-3">
              本次最多提交 {{ plan.will_submit }} 项（单次上限 {{ plan.limit }}），
              超出 {{ plan.truncated }} 项留待下次，不会一次全洗。
            </v-alert>
            <div class="text-body-2 mb-2">
              共 {{ plan.total }} 项 · 可处理 {{ plan.eligible }} 项 ·
              本次提交至多 {{ plan.will_submit }} 项
              <span v-if="!plan.subscriptions_checked" class="text-warning">
                （未能读取现有订阅，本次未做订阅去重检查）</span>
              <span v-if="!plan.downloads_checked" class="text-warning">
                （未能读取进行中下载，本次未做下载去重检查）</span>
            </div>
            <div class="d-flex flex-wrap ga-1 mb-2">
              <v-chip v-for="(count, status) in plan.counts" :key="status" size="x-small"
                variant="tonal" :color="planStatusColor(status)">
                {{ planStatusText(status) }} {{ count }}
              </v-chip>
            </div>
            <v-checkbox v-model="onlyFailed" density="compact" hide-details
              label="仅重试上次失败/跳过的条目" @update:model-value="refreshPreview" />
            <v-list density="compact" class="mwm-scroll">
              <v-list-item v-for="item in plan.items" :key="item.unit_key">
                <v-list-item-title class="text-body-2">
                  {{ item.title }}<span v-if="item.season"> S{{ String(item.season).padStart(2, '0') }}</span>
                  <v-chip size="x-small" class="ml-1" variant="tonal"
                    :color="planStatusColor(item.status)">{{ planStatusText(item.status) }}</v-chip>
                </v-list-item-title>
                <v-list-item-subtitle v-if="item.reason">{{ item.reason }}</v-list-item-subtitle>
              </v-list-item>
            </v-list>
            <div class="text-caption text-medium-emphasis mt-2">
              插件不删除任何文件，新版本由 MoviePilot 整理入库替换。
            </div>
          </template>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="previewDialog = false">取消</v-btn>
          <v-btn color="primary" :disabled="!plan || !plan.will_submit || previewLoading"
            @click="confirmWash">
            确认洗版（至多 {{ plan ? plan.will_submit : 0 }} 项）
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <v-dialog v-model="candidateDialog" max-width="860">
      <v-card>
        <v-card-title>
          {{ candidateUnit ? candidateUnit.title : '' }}
          <span v-if="candidateUnit && candidateUnit.season">S{{ String(candidateUnit.season).padStart(2, '0') }}</span>
          候选资源
          <span v-if="candidateUnit" class="text-caption text-medium-emphasis">
            当前 {{ specText(candidateUnit.spec) }}</span>
        </v-card-title>
        <v-card-text>
          <div v-if="!candidates.length" class="text-medium-emphasis">
            未搜索到候选资源（已按 TMDB/完整标题/季号过滤误配）
          </div>
          <v-list density="compact" class="mwm-scroll">
            <v-list-item v-for="cand in candidates" :key="cand.id">
              <v-list-item-title class="text-body-2">{{ cand.title }}</v-list-item-title>
              <v-list-item-subtitle>
                {{ cand.site_name }} · {{ cand.resolution }} {{ cand.codec }} {{ cand.source }}
                <span v-if="cand.hdr">· HDR</span><span v-if="cand.cn_sub">· 中字</span>
                · {{ cand.size_gb }}GB · 做种 {{ cand.seeders }} · 评分 {{ cand.score }}
                <span v-if="cand.free">· 免费</span>
                <v-chip v-if="cand.pack" size="x-small" color="info" variant="tonal" class="ml-1">整季包</v-chip>
                <v-chip v-if="cand.over_size" size="x-small" color="warning" variant="tonal" class="ml-1">体积超限</v-chip>
                <v-chip v-if="cand.downgrade" size="x-small" color="error" variant="tonal" class="ml-1">分辨率降级</v-chip>
                <v-chip v-if="cand.upgrade" size="x-small" color="success" variant="tonal" class="ml-1">更优版本</v-chip>
                <v-chip v-else size="x-small" variant="outlined" class="ml-1">未必更优</v-chip>
              </v-list-item-subtitle>
              <template #append>
                <v-btn v-if="confirmingId !== cand.id" size="small" color="primary" variant="tonal"
                  @click="confirmingId = cand.id">提交下载</v-btn>
                <span v-else class="d-flex ga-1">
                  <v-btn size="small" variant="text" @click="confirmingId = ''">取消</v-btn>
                  <v-btn size="small" color="primary" :loading="submittingId === cand.id"
                    @click="submitCandidate(cand)">确认提交</v-btn>
                </span>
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

    <v-dialog v-model="receiptDialog" max-width="760">
      <v-card>
        <v-card-title>上次批量洗版回执</v-card-title>
        <v-card-text v-if="lastAction">
          <div class="text-body-2 mb-2">
            {{ lastAction.at }} · {{ lastAction.action }} · 共 {{ lastAction.total }} 项，
            提交 {{ lastAction.submitted }}，跳过 {{ lastAction.skipped }}，
            失败 {{ lastAction.failed }}<span v-if="lastAction.truncated">，
            超出上限 {{ lastAction.truncated }} 项留待下次</span>
          </div>
          <v-list density="compact" class="mwm-scroll">
            <v-list-item v-for="(item, idx) in lastAction.items" :key="idx">
              <v-list-item-title class="text-body-2">
                {{ item.title }}<span v-if="item.season"> S{{ String(item.season).padStart(2, '0') }}</span>
                <v-chip size="x-small" class="ml-1" variant="tonal"
                  :color="planStatusColor(item.status)">{{ planStatusText(item.status) }}</v-chip>
              </v-list-item-title>
              <v-list-item-subtitle v-if="item.message">{{ item.message }}</v-list-item-subtitle>
            </v-list-item>
          </v-list>
        </v-card-text>
        <v-card-actions>
          <v-btn v-if="failedKeys.length" variant="tonal" @click="retryFailed">
            只重试失败项（{{ failedKeys.length }}）
          </v-btn>
          <v-spacer />
          <v-btn variant="text" @click="receiptDialog = false">关闭</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <v-dialog v-model="historyDialog" max-width="760">
      <v-card>
        <v-card-title>洗版历史</v-card-title>
        <v-card-text>
          <div v-if="!history.length" class="text-medium-emphasis">暂无记录</div>
          <v-list density="compact" class="mwm-scroll">
            <v-list-item v-for="(item, idx) in history" :key="idx">
              <v-list-item-title class="text-body-2">
                {{ item.title }}<span v-if="item.season"> S{{ String(item.season).padStart(2, '0') }}</span>
                <v-chip size="x-small" class="ml-1" :color="statusColor(item.status)" variant="tonal">
                  {{ statusText(item.status) }}
                </v-chip>
                <v-chip v-if="item.cooling" size="x-small" class="ml-1" variant="outlined">
                  冷却中，{{ item.retry_after }} 后可重试
                </v-chip>
              </v-list-item-title>
              <v-list-item-subtitle>
                {{ item.time }}<span v-if="item.source"> · {{ sourceText(item.source) }}</span>
                <span v-if="item.candidate"> · {{ item.candidate }}</span>
                <span v-if="item.detail && item.status !== 'submitted'"> · {{ item.detail }}</span>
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
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = defineProps({
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: 'MediaWashManager' },
})

const report = ref(null)
const ignored = ref([])
const history = ref([])
const lastAction = ref(null)
const limits = ref({})
const running = ref(false)
const washing = ref(false)
const progress = ref('')
const error = ref('')
const notice = ref('')
const keyword = ref('')
const filter = ref('all')
const sortBy = ref('episodes')
const page = ref(1)
const pageSize = ref(24)
const selected = ref([])
const previewDialog = ref(false)
const previewScope = ref('all')
const previewLoading = ref(false)
const plan = ref(null)
const onlyFailed = ref(false)
const candidateDialog = ref(false)
const historyDialog = ref(false)
const receiptDialog = ref(false)
const candidateUnit = ref(null)
const candidates = ref([])
const searchingKey = ref('')
const submittingId = ref('')
const confirmingId = ref('')
let timer = null

const units = computed(() => (report.value && report.value.units) || [])
function washState(unit) {
  return (unit.wash_state && unit.wash_state.state) || 'none'
}
const filterOptions = computed(() => [
  { title: `全部（${units.value.length}）`, value: 'all' },
  { title: `电影（${units.value.filter(u => u.kind === 'movie').length}）`, value: 'movie' },
  { title: `剧集（${units.value.filter(u => u.kind === 'tv').length}）`, value: 'tv' },
  { title: `冷却中（${units.value.filter(u => washState(u) === 'recent_submitted').length}）`, value: 'cooling' },
  { title: `上次失败/跳过（${units.value.filter(u => ['failed', 'skipped'].includes(washState(u))).length}）`, value: 'retryable' },
  { title: `已放弃（${ignored.value.length}）`, value: 'ignored' },
])
const sortOptions = [
  { title: '不达标集数多优先', value: 'episodes' },
  { title: '当前规格差优先', value: 'score' },
  { title: '标题', value: 'title' },
  { title: '年份新优先', value: 'year' },
]
const visibleUnits = computed(() => {
  const list = units.value.filter(unit => {
    if (keyword.value && !unit.title.toLowerCase().includes(keyword.value.toLowerCase())) return false
    if (filter.value === 'movie' && unit.kind !== 'movie') return false
    if (filter.value === 'tv' && unit.kind !== 'tv') return false
    if (filter.value === 'ignored' && !ignored.value.includes(unit.key)) return false
    if (filter.value === 'cooling' && washState(unit) !== 'recent_submitted') return false
    if (filter.value === 'retryable' && !['failed', 'skipped'].includes(washState(unit))) return false
    return true
  })
  const sorted = [...list]
  if (sortBy.value === 'episodes') sorted.sort((a, b) => (b.episode_count || 0) - (a.episode_count || 0))
  else if (sortBy.value === 'score') sorted.sort((a, b) => (a.score || 0) - (b.score || 0))
  else if (sortBy.value === 'year') sorted.sort((a, b) => (b.year || 0) - (a.year || 0))
  else sorted.sort((a, b) => String(a.title).localeCompare(String(b.title), 'zh'))
  return sorted
})
const pageCount = computed(() => Math.max(1, Math.ceil(visibleUnits.value.length / pageSize.value)))
const pagedUnits = computed(() =>
  visibleUnits.value.slice((page.value - 1) * pageSize.value, page.value * pageSize.value))
const failedKeys = computed(() => (lastAction.value?.items || [])
  .filter(item => item.status === 'failed').map(item => item.unit_key))

watch([keyword, filter, sortBy, pageSize], () => { page.value = 1 })
watch(pageCount, count => { if (page.value > count) page.value = count })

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
  if (spec.width && spec.height) parts.push(`${spec.width}×${spec.height}`)
  if (spec.bitrate_mbps) parts.push(`${spec.bitrate_mbps}Mbps`)
  if (spec.hdr) parts.push('HDR')
  if (spec.cn_sub) parts.push('中字')
  return parts.filter(Boolean).join(' ')
}

function episodeText(episodes) {
  return episodes.length > 30
    ? `${episodes.slice(0, 30).join(', ')} …共 ${episodes.length} 集`
    : episodes.join(', ')
}

function statusText(status) {
  return { submitted: '已提交', failed: '失败', skipped: '跳过' }[status] || status
}
function statusColor(status) {
  return { submitted: 'success', failed: 'error', skipped: 'warning' }[status] || 'default'
}
function sourceText(source) {
  return { manual: '手动', batch: '批量', auto: '定时' }[source] || source
}
function planStatusText(status) {
  return {
    eligible: '本次处理', submitted: '已提交', failed: '失败', skipped: '跳过',
    truncated: '超出上限', skipped_ignored: '已放弃', skipped_recent: '冷却中',
    skipped_subscribed: '已有订阅', skipped_downloading: '下载进行中', skipped_season_cap: '超单季上限',
    skipped_not_failed: '非失败项',
  }[status] || status
}
function planStatusColor(status) {
  return {
    eligible: 'primary', submitted: 'success', failed: 'error',
    truncated: 'warning', skipped_recent: 'success',
  }[status] || 'default'
}

async function load() {
  if (!props.api || typeof props.api.get !== 'function') return
  try {
    const data = unwrap(await props.api.get(`plugin/${props.pluginId}/report`)) || {}
    report.value = data.report || null
    ignored.value = data.ignored || []
    history.value = data.history || []
    lastAction.value = data.last_action || null
    limits.value = data.limits || {}
    running.value = !!data.running
    washing.value = !!data.washing
    progress.value = data.progress || ''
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

function selectPage() {
  const keys = new Set(selected.value)
  pagedUnits.value.forEach(unit => {
    if (!ignored.value.includes(unit.key)) keys.add(unit.key)
  })
  selected.value = [...keys]
}

async function openPreview(scope) {
  previewScope.value = scope
  onlyFailed.value = false
  previewDialog.value = true
  await refreshPreview()
}

async function refreshPreview() {
  previewLoading.value = true
  plan.value = null
  try {
    plan.value = unwrap(await props.api.post(`plugin/${props.pluginId}/wash_preview`, {
      scope: previewScope.value,
      keys: previewScope.value === 'selected' ? selected.value : [],
      only_failed: onlyFailed.value,
    })) || null
  } catch (err) {
    error.value = err?.message || String(err)
    previewDialog.value = false
  } finally {
    previewLoading.value = false
  }
}

async function confirmWash() {
  previewDialog.value = false
  try {
    const response = await props.api.post(`plugin/${props.pluginId}/wash_all`, {
      confirmed: true,
      scope: previewScope.value,
      keys: previewScope.value === 'selected' ? selected.value : [],
      only_failed: onlyFailed.value,
    })
    unwrap(response)
    notice.value = response?.message || '已开始批量洗版'
    washing.value = true
    await load()
  } catch (err) {
    error.value = err?.message || String(err)
  }
}

function retryFailed() {
  selected.value = [...failedKeys.value]
  receiptDialog.value = false
  openPreview('selected')
}

async function searchCandidates(unit) {
  searchingKey.value = unit.key
  confirmingId.value = ''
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
    notice.value = '已提交下载，MoviePilot 将自动整理入库'
    await load()
  } catch (err) {
    error.value = err?.message || String(err)
  } finally {
    submittingId.value = ''
    confirmingId.value = ''
  }
}

async function toggleIgnore(unit, remove) {
  try {
    unwrap(await props.api.post(`plugin/${props.pluginId}/ignore`,
      { unit_key: unit.key, remove }))
    if (!remove) selected.value = selected.value.filter(key => key !== unit.key)
    await load()
  } catch (err) {
    error.value = err?.message || String(err)
  }
}

async function resetSubmitted(unit) {
  try {
    unwrap(await props.api.post(`plugin/${props.pluginId}/history/reset`,
      { unit_key: unit.key, confirmed: true }))
    notice.value = `已重置「${unit.title}」的已提交标记，可重新洗版`
    await load()
  } catch (err) {
    error.value = err?.message || String(err)
  }
}

async function clearHistory() {
  try {
    unwrap(await props.api.post(`plugin/${props.pluginId}/history/clear`, {}))
    history.value = []
    await load()
  } catch (err) {
    error.value = err?.message || String(err)
  }
}

onMounted(load)
onBeforeUnmount(() => { if (timer) clearInterval(timer) })
</script>

<style scoped>
.mwm-search { max-width: 220px; min-width: 150px; flex: 1 1 150px; }
.mwm-scroll { max-height: 55vh; overflow-y: auto; }
.opacity-60 { opacity: 0.6; }
</style>
