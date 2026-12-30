<template>
  <div class="mwm-page">
    <div class="mwm-header">
      <div class="mwm-title-wrap">
        <span class="mwm-main-title">洗版管理</span>
        <v-chip v-if="report" size="small" variant="tonal"
          :color="units.length ? 'error' : 'success'">
          {{ units.length ? `待洗版 ${units.length} 部/季` : '全部达标' }}
        </v-chip>
        <v-chip v-else size="small" variant="tonal">尚未扫描</v-chip>
      </div>
      <div class="mwm-tools">
        <v-btn icon variant="text" color="primary" title="洗版历史" aria-label="洗版历史"
          @click="historyDialog = true">
          <v-icon>mdi-history</v-icon>
        </v-btn>
        <v-btn v-if="lastAction" icon variant="text" color="primary"
          :title="`上次回执（提交 ${lastAction.submitted} · 失败 ${lastAction.failed}）`"
          aria-label="上次回执" @click="receiptDialog = true">
          <v-icon>mdi-receipt-text-outline</v-icon>
        </v-btn>
        <v-btn icon variant="text" color="primary" title="重新扫描" aria-label="重新扫描"
          :loading="running" @click="scan">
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
    <v-alert v-if="notice" type="success" variant="tonal" density="compact" class="mb-3" closable
      @click:close="notice = ''">{{ notice }}</v-alert>
    <v-alert v-if="running || washing" type="info" variant="tonal" density="compact" class="mb-3">
      {{ washing ? '批量洗版进行中' : '扫描进行中' }}{{ progress ? `：${progress}` : '' }}
    </v-alert>
    <v-alert v-if="report && report.errors && report.errors.length" type="warning"
      variant="tonal" density="compact" class="mb-3">
      {{ report.errors.join('；') }}
    </v-alert>
    <v-alert v-if="report && report.skipped_libraries && report.skipped_libraries.length"
      type="info" variant="tonal" density="compact" class="mb-3">
      以下分类已关闭洗版，整库跳过：{{ report.skipped_libraries.join('、') }}
      （共 {{ report.skipped_items }} 个文件）
    </v-alert>

    <div class="mwm-statcards">
      <div class="mwm-statcard">
        <div class="mwm-stat-label">待洗版</div>
        <div class="mwm-stat-value">{{ units.length }} <span class="mwm-stat-unit">部/季</span></div>
        <div class="mwm-stat-foot">
          电影 {{ units.filter(u => u.kind === 'movie').length }} ·
          剧集 {{ units.filter(u => u.kind === 'tv').length }} ·
          已放弃 {{ ignored.length }}
        </div>
      </div>
      <div class="mwm-statcard">
        <div class="mwm-stat-label">不达标文件</div>
        <div class="mwm-stat-value">{{ report ? report.below : '—' }}</div>
        <div class="mwm-stat-foot">
          <template v-if="report">共扫描 {{ report.total }} 个文件<template
            v-if="report.no_info"> · 无媒体信息 {{ report.no_info }}</template></template>
          <template v-else>点右上角刷新开始体检</template>
        </div>
      </div>
      <div class="mwm-statcard">
        <div class="mwm-stat-label">当前筛选</div>
        <div class="mwm-stat-value">{{ visibleUnits.length }} <span class="mwm-stat-unit">项</span></div>
        <div class="mwm-stat-foot">已勾选 {{ selected.length }} 项</div>
      </div>
      <div class="mwm-statcard">
        <div class="mwm-stat-label">上次扫描</div>
        <div class="mwm-stat-value mwm-stat-time">{{ report ? report.scanned_at : '—' }}</div>
        <div class="mwm-stat-foot" v-if="limits.batch_wash_limit">
          批量上限 {{ limits.batch_wash_limit }} 项/次 · 定时 {{ limits.auto_wash_limit }} 项/次 ·
          冷却 {{ limits.retry_window_days }} 天
        </div>
        <div class="mwm-stat-foot" v-else>按画质阈值体检媒体库</div>
      </div>
    </div>

    <div class="mwm-filters">
      <div class="mwm-filter-field mwm-filter-kind">
        <span class="mwm-filter-label">状态</span>
        <v-btn-toggle v-model="filter" mandatory density="compact" class="mwm-kind-toggle">
          <v-btn v-for="opt in filterOptions" :key="opt.value" :value="opt.value" size="small">
            {{ opt.title }}
          </v-btn>
        </v-btn-toggle>
      </div>
      <div class="mwm-filter-field mwm-filter-search">
        <span class="mwm-filter-label">搜索</span>
        <v-text-field v-model="keyword" density="compact" variant="outlined" hide-details
          placeholder="搜索片名" prepend-inner-icon="mdi-magnify" class="mwm-search" />
      </div>
      <div class="mwm-filter-field">
        <span class="mwm-filter-label">排序</span>
        <MwmSelect v-model="sortBy" :options="sortOptions" aria-label="排序" />
      </div>
    </div>

    <div class="mwm-toolbar">
      <div class="mwm-toolbar-select">
        <span class="mwm-count-text">筛选后 {{ visibleUnits.length }} 项 · 已勾选 {{ selected.length }} 项</span>
        <v-btn size="x-small" variant="text" :disabled="!pagedUnits.length"
          @click="selectPage">全选本页</v-btn>
        <v-btn size="x-small" variant="text" :disabled="!selected.length"
          @click="selected = []">清空勾选</v-btn>
      </div>
      <div class="mwm-toolbar-actions">
        <v-btn variant="tonal" prepend-icon="mdi-checkbox-multiple-marked-outline"
          :disabled="!selected.length || washing" @click="openPreview('selected')">
          洗版所选（{{ selected.length }}）
        </v-btn>
        <v-btn color="primary" variant="flat" prepend-icon="mdi-auto-fix" :loading="washing"
          :disabled="!units.length" @click="openPreview('all')">一键洗版</v-btn>
      </div>
    </div>

    <div class="mwm-grid">
      <div v-for="unit in pagedUnits" :key="unit.key" class="mwm-card"
        :class="{ 'mwm-card-ignored': ignored.includes(unit.key),
                  'mwm-selected': selected.includes(unit.key) }">
        <div class="mwm-card-head">
          <v-checkbox-btn v-model="selected" :value="unit.key" density="compact"
            hide-details class="mwm-card-check" :disabled="ignored.includes(unit.key)" />
          <div class="mwm-title" :title="unit.title">
            {{ unit.title }}
            <span v-if="unit.season" class="mwm-season">S{{ String(unit.season).padStart(2, '0') }}</span>
            <span v-if="unit.year" class="mwm-year">({{ unit.year }})</span>
          </div>
          <v-chip size="small" color="error" variant="tonal" class="mwm-head-chip">
            {{ unit.kind === 'tv' ? `${unit.episode_count} 集不达标` : '不达标' }}
          </v-chip>
        </div>
        <div class="mwm-meta">
          {{ (unit.libraries && unit.libraries.length ? unit.libraries : [unit.library]).join('、') }}
          · 当前 {{ specText(unit.spec) }}
          <span v-if="unit.file_count && unit.file_count !== unit.episode_count">
            · {{ unit.file_count }} 个文件</span>
        </div>
        <div v-if="unit.rule_summaries && unit.rule_summaries.length" class="mwm-chips">
          <v-chip v-for="label in unit.rule_summaries" :key="label" size="x-small"
            :color="label.includes('分类规则') ? 'primary' : undefined" variant="tonal">
            {{ label }}
          </v-chip>
        </div>
        <div v-else-if="unit.rule_summary" class="mwm-meta">
          {{ unit.rule_library ? `${unit.rule_library}分类规则` : '全局规则' }}：{{ unit.rule_summary }}
        </div>
        <div v-if="unit.episodes && unit.episodes.length" class="mwm-episodes">
          集号：{{ episodeText(unit.episodes) }}
        </div>
        <div class="mwm-chips">
          <v-chip v-for="reason in unit.reasons" :key="reason" size="x-small"
            color="warning" variant="outlined">{{ reason }}</v-chip>
          <v-chip v-if="unit.specsub_known" size="x-small" color="primary" variant="tonal">
            库内已特效{{ unit.specsub_source_labels && unit.specsub_source_labels.length
              ? `（${unit.specsub_source_labels.join('、')}）` : '' }}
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
        <div class="mwm-card-actions">
          <v-btn size="small" variant="text" prepend-icon="mdi-magnify"
            :loading="searchingKey === unit.key" @click="searchCandidates(unit)">搜索候选</v-btn>
          <v-btn v-if="washState(unit) === 'recent_submitted'" size="small" variant="text"
            @click="resetSubmitted(unit)">重置已提交</v-btn>
          <v-spacer />
          <v-btn v-if="ignored.includes(unit.key)" size="small" variant="text"
            @click="toggleIgnore(unit, true)">恢复洗版</v-btn>
          <v-btn v-else size="small" variant="text" @click="toggleIgnore(unit, false)">放弃</v-btn>
        </div>
      </div>
    </div>

    <div v-if="report && units.length && !visibleUnits.length" class="mwm-empty">
      没有符合当前筛选/搜索条件的条目
    </div>
    <div v-else-if="report && !units.length" class="mwm-empty">
      媒体库全部达标，没有待洗版条目
    </div>
    <div v-else-if="!report" class="mwm-empty">
      还没有扫描报告，点右上角「重新扫描」开始体检
    </div>

    <div v-if="visibleUnits.length" class="mwm-pager">
      <span class="mwm-pager-range">第 {{ rangeStart }}–{{ rangeEnd }} 项，共 {{ visibleUnits.length }} 项</span>
      <v-pagination v-if="pageCount > 1" v-model="page" :length="pageCount"
        density="compact" :total-visible="7" class="mwm-pager-pages" />
      <span v-else class="mwm-pager-pages"></span>
      <span class="mwm-page-size-wrap">
        <span class="mwm-page-size-label">每页</span>
        <MwmSelect v-model="pageSize" :options="pageSizeOptions" aria-label="每页条数"
          class="mwm-page-size" />
      </span>
    </div>

    <v-dialog v-model="previewDialog" max-width="640">
      <v-card class="mwm-dialog-card">
        <div class="mwm-dialog-head">
          <span class="mwm-dialog-title">批量洗版预览</span>
          <v-spacer />
          <v-btn icon variant="text" title="关闭" aria-label="关闭" @click="previewDialog = false">
            <v-icon>mdi-close</v-icon>
          </v-btn>
        </div>
        <v-card-text>
          <div v-if="previewLoading" class="mwm-dim-text">正在计算计划…</div>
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
            <div class="mwm-chips mb-2">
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
                  <v-chip v-if="item.require_specsub" size="x-small" class="ml-1" color="primary"
                    variant="outlined">候选须特效字幕</v-chip>
                </v-list-item-title>
                <v-list-item-subtitle v-if="item.reason">{{ item.reason }}</v-list-item-subtitle>
              </v-list-item>
            </v-list>
            <div class="mwm-dim-text mt-2">
              插件不删除任何文件，新版本由 MoviePilot 整理入库替换。
            </div>
          </template>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="previewDialog = false">取消</v-btn>
          <v-btn color="primary" variant="flat"
            :disabled="!plan || !plan.will_submit || previewLoading" @click="confirmWash">
            确认洗版（至多 {{ plan ? plan.will_submit : 0 }} 项）
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <v-dialog v-model="candidateDialog" max-width="860">
      <v-card class="mwm-dialog-card">
        <div class="mwm-dialog-head">
          <span class="mwm-dialog-title mwm-dialog-title-ellipsis"
            :title="candidateUnit ? candidateUnit.title : ''">
            {{ candidateUnit ? candidateUnit.title : '' }}
            <span v-if="candidateUnit && candidateUnit.season">S{{ String(candidateUnit.season).padStart(2, '0') }}</span>
            候选资源
            <span v-if="candidateUnit" class="mwm-dim-text">
              当前 {{ specText(candidateUnit.spec) }}</span>
          </span>
          <v-spacer />
          <v-btn icon variant="text" title="关闭" aria-label="关闭" @click="candidateDialog = false">
            <v-icon>mdi-close</v-icon>
          </v-btn>
        </div>
        <v-card-text>
          <div v-if="searchingKey" class="mwm-dim-text">正在搜索候选…</div>
          <div v-else-if="!candidates.length" class="mwm-dim-text">
            未搜索到候选资源（已按 TMDB/完整标题/季号过滤误配）
          </div>
          <div v-if="candidateUnit && candidateUnit.specsub_known" class="mwm-dim-text mb-1">
            库内已知特效字幕{{ candidateUnit.specsub_source_labels && candidateUnit.specsub_source_labels.length
              ? `（${candidateUnit.specsub_source_labels.join('、')}）` : '' }}，评分已计特效加分，非特效候选需明显更优才判更优版本
          </div>
          <div v-if="candidateMeta.require_specsub" class="mwm-dim-text mb-1">
            该库分类规则要求特效字幕候选：{{ candidateMeta.specsub_filtered_count }} 个非特效候选不可提交（仍列出供查看）
          </div>
          <v-list density="compact" class="mwm-scroll">
            <v-list-item v-for="cand in candidates" :key="cand.id">
              <v-list-item-title class="text-body-2 mwm-cand-title">{{ cand.title }}</v-list-item-title>
              <v-list-item-subtitle class="mwm-cand-sub">
                {{ cand.site_name }} · {{ cand.resolution }} {{ cand.codec }} {{ cand.source }}
                <span v-if="cand.dv">· 杜比视界</span><span v-else-if="cand.hdr">· HDR</span><span v-if="cand.cn_sub">· 中字</span>
                · {{ cand.size_gb }}GB · 做种 {{ cand.seeders }} · 评分 {{ cand.score }}
                <span v-if="cand.free">· 免费</span>
                <v-chip v-if="cand.specsub" size="x-small" color="primary" variant="tonal" class="ml-1">特效字幕</v-chip>
                <v-chip v-if="cand.gz_official" size="x-small" variant="tonal" class="ml-1">官种</v-chip>
                <v-chip v-if="cand.high_bitrate" size="x-small" variant="outlined" class="ml-1">高码</v-chip>
                <v-chip v-if="cand.specsub_blocked" size="x-small" color="error" variant="outlined" class="ml-1">非特效·不可提交</v-chip>
                <v-chip v-if="cand.pack" size="x-small" color="info" variant="tonal" class="ml-1">整季包</v-chip>
                <v-chip v-if="cand.over_size" size="x-small" color="warning" variant="tonal" class="ml-1">体积超限</v-chip>
                <v-chip v-if="cand.downgrade" size="x-small" color="error" variant="tonal" class="ml-1">分辨率降级</v-chip>
                <v-chip v-if="cand.upgrade" size="x-small" color="success" variant="tonal" class="ml-1">更优版本</v-chip>
                <v-chip v-else size="x-small" variant="outlined" class="ml-1">未必更优</v-chip>
              </v-list-item-subtitle>
              <template #append>
                <v-btn v-if="confirmingId !== cand.id" size="small" color="primary" variant="tonal"
                  :disabled="cand.specsub_blocked"
                  @click="confirmingId = cand.id">提交下载</v-btn>
                <span v-else class="d-flex ga-1">
                  <v-btn size="small" variant="text" @click="confirmingId = ''">取消</v-btn>
                  <v-btn size="small" color="primary" variant="flat"
                    :loading="submittingId === cand.id" @click="submitCandidate(cand)">确认提交</v-btn>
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
      <v-card class="mwm-dialog-card">
        <div class="mwm-dialog-head">
          <span class="mwm-dialog-title">上次批量洗版回执</span>
          <v-spacer />
          <v-btn icon variant="text" title="关闭" aria-label="关闭" @click="receiptDialog = false">
            <v-icon>mdi-close</v-icon>
          </v-btn>
        </div>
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
      <v-card class="mwm-dialog-card">
        <div class="mwm-dialog-head">
          <span class="mwm-dialog-title">洗版历史</span>
          <v-spacer />
          <v-btn icon variant="text" title="关闭" aria-label="关闭" @click="historyDialog = false">
            <v-icon>mdi-close</v-icon>
          </v-btn>
        </div>
        <v-card-text>
          <div v-if="!history.length" class="mwm-dim-text">暂无记录</div>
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
import MwmSelect from './MwmSelect.vue'

const props = defineProps({
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: 'MediaWashManager' },
})
const emit = defineEmits(['action', 'switch', 'close'])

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
const candidateMeta = ref({ require_specsub: false, specsub_filtered_count: 0 })
const searchingKey = ref('')
const submittingId = ref('')
const confirmingId = ref('')
let timer = null

const units = computed(() => (report.value && report.value.units) || [])
function washState(unit) {
  return (unit.wash_state && unit.wash_state.state) || 'none'
}
const filterOptions = computed(() => [
  { title: `全部 ${units.value.length}`, value: 'all' },
  { title: `电影 ${units.value.filter(u => u.kind === 'movie').length}`, value: 'movie' },
  { title: `剧集 ${units.value.filter(u => u.kind === 'tv').length}`, value: 'tv' },
  { title: `冷却中 ${units.value.filter(u => washState(u) === 'recent_submitted').length}`, value: 'cooling' },
  { title: `失败/跳过 ${units.value.filter(u => ['failed', 'skipped'].includes(washState(u))).length}`, value: 'retryable' },
  { title: `已放弃 ${ignored.value.length}`, value: 'ignored' },
])
const sortOptions = [
  { title: '不达标集数多优先', value: 'episodes' },
  { title: '当前规格差优先', value: 'score' },
  { title: '标题', value: 'title' },
  { title: '年份新优先', value: 'year' },
]
const pageSizeOptions = [12, 24, 48, 96].map(n => ({ title: String(n), value: n }))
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
const rangeStart = computed(() =>
  visibleUnits.value.length ? (page.value - 1) * pageSize.value + 1 : 0)
const rangeEnd = computed(() =>
  Math.min(page.value * pageSize.value, visibleUnits.value.length))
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
  // 先开弹窗给反馈，搜索结果回来再填（旧版等搜索完才开，页面像卡死）
  candidateUnit.value = unit
  candidates.value = []
  candidateMeta.value = { require_specsub: false, specsub_filtered_count: 0 }
  candidateDialog.value = true
  try {
    const data = unwrap(await props.api.post(
      `plugin/${props.pluginId}/candidates`, { unit_key: unit.key })) || {}
    candidateUnit.value = data.unit || unit
    candidates.value = data.candidates || []
    candidateMeta.value = {
      require_specsub: !!data.require_specsub,
      specsub_filtered_count: Number(data.specsub_filtered_count) || 0,
    }
  } catch (err) {
    error.value = err?.message || String(err)
    candidateDialog.value = false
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
/* 数据页：56px 顶栏 + 统计卡 + 分段筛选 + 条目卡网格 + 真居中分页，
   对齐查漏补缺/元数据翻译规范（圆角12、on-surface 低对比分层、
   无阴影渐变、主题变量深浅色）。宿主覆盖用 [class~="v-..."] 属性
   选择器，构建过滤会删含 ".v-" 的规则。 */
.mwm-page {
  padding: 16px; text-align: left; box-sizing: border-box;
  width: 100%; max-width: 100%; min-width: 0; overflow-x: clip;
  container-type: inline-size; container-name: mwmpage;
}
.mwm-page *, .mwm-page *::before, .mwm-page *::after { box-sizing: border-box; }
.mwm-header {
  display: flex; justify-content: space-between; align-items: center;
  flex-wrap: nowrap; gap: 8px; min-height: 56px;
  padding: 6px 8px 6px 16px; margin: -16px -16px 12px;
  border-bottom: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
.mwm-title-wrap { display: flex; align-items: center; gap: 10px; min-width: 0; flex: none; }
.mwm-main-title { font-size: 18px; font-weight: 600; line-height: 1.2; white-space: nowrap; }
.mwm-tools {
  display: flex; align-items: center; flex-wrap: nowrap; gap: 4px;
  margin-left: auto; justify-content: flex-end; flex: 1 1 auto; min-width: 0;
}
.mwm-tools > button { flex: none; }
.mwm-statcards {
  display: grid; grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px; margin-bottom: 10px;
}
.mwm-statcard {
  border: 1px solid rgba(var(--v-theme-on-surface), 0.07); border-radius: 12px;
  background: rgba(var(--v-theme-on-surface), 0.02); padding: 11px 14px; min-width: 0;
}
.mwm-stat-label { font-size: 11px; color: rgba(var(--v-theme-on-surface), 0.6); }
.mwm-stat-value {
  font-size: 25px; font-weight: 650; line-height: 1.2; margin-top: 5px;
  font-variant-numeric: tabular-nums; white-space: nowrap;
  overflow: hidden; text-overflow: ellipsis;
}
.mwm-stat-unit { font-size: 13px; color: rgba(var(--v-theme-on-surface), 0.55); }
.mwm-stat-time { font-size: 17px; padding-top: 6px; }
.mwm-stat-foot {
  font-size: 11px; color: rgba(var(--v-theme-on-surface), 0.5); margin-top: 5px;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.mwm-filters {
  display: grid; gap: 8px; margin-bottom: 8px; align-items: end;
  grid-template-columns: auto minmax(160px, 1fr) minmax(150px, 220px);
}
.mwm-kind-toggle {
  flex: none; justify-self: start; padding: 3px; border-radius: 11px;
  max-width: 100%; overflow-x: auto; scrollbar-width: none;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.07);
  background: rgba(var(--v-theme-on-surface), 0.02); height: auto;
  mask-image: linear-gradient(to right, #000 calc(100% - 28px), transparent);
  -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 28px), transparent);
}
.mwm-kind-toggle :deep([class~="v-btn"]) {
  border: 0 !important; border-radius: 8px !important; height: 32px;
  font-size: 13px; letter-spacing: 0; text-transform: none; white-space: nowrap;
}
.mwm-kind-toggle :deep([class~="v-btn--active"]) {
  background: rgba(var(--v-theme-on-surface), 0.06); font-weight: 600;
}
.mwm-filter-field { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.mwm-filter-label {
  font-size: 12px; line-height: 1.2; white-space: nowrap;
  color: rgba(var(--v-theme-on-surface), 0.6); text-align: left;
}
.mwm-search { width: 100%; min-width: 0; }
.mwm-toolbar {
  display: flex; align-items: center; flex-wrap: wrap; gap: 6px 10px; margin-bottom: 10px;
}
.mwm-toolbar-select { display: flex; align-items: center; gap: 2px; min-width: 0; flex-wrap: wrap; }
.mwm-count-text { font-size: 12px; color: rgba(var(--v-theme-on-surface), 0.6); white-space: nowrap; }
.mwm-toolbar-actions {
  display: flex; align-items: center; flex-wrap: wrap; gap: 8px;
  margin-left: auto; justify-content: flex-end;
  flex: 1 1 auto; min-width: 0; max-width: 100%;
}
.mwm-grid { display: grid; grid-template-columns: 1fr; gap: 12px; align-items: stretch; }
.mwm-card {
  display: flex; flex-direction: column; gap: 4px; padding: 12px 14px;
  border-radius: 12px; min-width: 0; height: 100%;
  background: rgba(var(--v-theme-on-surface), 0.02);
  border: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
.mwm-card-ignored { opacity: 0.6; }
.mwm-selected { outline: 2px solid rgb(var(--v-theme-primary)); outline-offset: -2px; }
.mwm-card-head {
  display: flex; align-items: center; gap: 6px; min-width: 0;
}
.mwm-card-check { flex: 0 0 auto; margin: 0; }
.mwm-title {
  flex: 1; min-width: 0; font-size: 15px; font-weight: 650; line-height: 1.3;
  text-align: left; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.mwm-season { color: rgba(var(--v-theme-on-surface), 0.65); font-weight: 600; }
.mwm-year { font-size: 12px; color: rgba(var(--v-theme-on-surface), 0.55); font-weight: 400; }
.mwm-head-chip { flex: none; }
.mwm-meta {
  font-size: 12px; line-height: 1.5; text-align: left;
  color: rgba(var(--v-theme-on-surface), 0.65);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.mwm-episodes {
  font-size: 12px; line-height: 1.5; text-align: left;
  color: rgba(var(--v-theme-on-surface), 0.75);
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
}
.mwm-chips { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 2px; }
.mwm-card-actions {
  display: flex; align-items: center; flex-wrap: wrap; gap: 2px;
  margin-top: auto; padding-top: 8px;
  border-top: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
.mwm-empty {
  padding: 28px 10px; text-align: center; font-size: 13px;
  color: rgba(var(--v-theme-on-surface), 0.65);
}
.mwm-dim-text { font-size: 12.5px; color: rgba(var(--v-theme-on-surface), 0.65); }
.mwm-pager {
  display: grid; grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
  align-items: center; gap: 8px;
  min-height: 48px; padding-top: 12px; margin-top: 12px;
  border-top: 1px solid rgba(var(--v-theme-on-surface), 0.09);
  font-size: 12px; color: rgba(var(--v-theme-on-surface), 0.55);
}
.mwm-pager-pages {
  flex: none; justify-self: center; max-width: 100%; overflow-x: auto; scrollbar-width: none;
}
.mwm-pager-range { justify-self: start; min-width: 0; white-space: nowrap; }
.mwm-page-size-wrap {
  display: flex; align-items: center; gap: 6px; flex: none;
  margin-left: auto; white-space: nowrap; justify-self: end;
}
.mwm-page-size-label { font-size: 12px; white-space: nowrap;
  color: rgba(var(--v-theme-on-surface), 0.6); }
.mwm-page-size-wrap .mwm-page-size { width: 78px; flex: none; --mwm-dd-height: 36px; }
.mwm-dialog-card { border-radius: 12px; }
.mwm-dialog-head {
  display: flex; align-items: center; gap: 8px; min-height: 52px;
  padding: 6px 8px 6px 16px;
  border-bottom: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
.mwm-dialog-title { font-size: 16px; font-weight: 600; min-width: 0; }
.mwm-dialog-title-ellipsis { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mwm-cand-title, .mwm-cand-sub {
  display: block !important; white-space: normal !important;
  overflow: visible !important; text-overflow: clip !important;
  -webkit-line-clamp: unset !important; line-height: 1.9;
}
.mwm-scroll {
  max-height: 55vh; overflow-y: auto; overscroll-behavior: contain;
  scrollbar-width: thin;
}
@media (min-width: 1024px) {
  .mwm-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container mwmpage (min-width: 1024px) {
  .mwm-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container mwmpage (max-width: 1023px) {
  .mwm-grid { grid-template-columns: 1fr; }
}
@media (max-width: 960px) {
  .mwm-header { flex-wrap: wrap; }
  .mwm-tools { flex: 1 1 auto; }
}
@container mwmpage (max-width: 960px) {
  .mwm-header { flex-wrap: wrap; }
  .mwm-tools { flex: 1 1 auto; }
}
@media (max-width: 860px) {
  .mwm-filters { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .mwm-filter-kind, .mwm-filter-search { grid-column: 1 / -1; }
  .mwm-statcards { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container mwmpage (max-width: 860px) {
  .mwm-filters { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .mwm-filter-kind, .mwm-filter-search { grid-column: 1 / -1; }
  .mwm-statcards { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 640px) {
  .mwm-pager-range { display: none; }
  .mwm-pager { grid-template-columns: minmax(0, 1fr) auto; }
  .mwm-toolbar-actions { margin-left: 0; width: 100%; justify-content: flex-end; }
}
@container mwmpage (max-width: 640px) {
  .mwm-pager-range { display: none; }
  .mwm-pager { grid-template-columns: minmax(0, 1fr) auto; }
  .mwm-toolbar-actions { margin-left: 0; width: 100%; justify-content: flex-end; }
}
@media (max-width: 600px) {
  .mwm-page { padding: 10px; }
  .mwm-header { padding: 6px 4px 6px 12px; gap: 6px; margin: -10px -10px 12px; }
  .mwm-main-title { font-size: 16px; }
  .mwm-title { white-space: normal; display: -webkit-box; -webkit-line-clamp: 2;
    -webkit-box-orient: vertical; }
  .mwm-meta { white-space: normal; }
}
@container mwmpage (max-width: 600px) {
  .mwm-main-title { font-size: 16px; }
  .mwm-title { white-space: normal; display: -webkit-box; -webkit-line-clamp: 2;
    -webkit-box-orient: vertical; }
  .mwm-meta { white-space: normal; }
}

</style>
