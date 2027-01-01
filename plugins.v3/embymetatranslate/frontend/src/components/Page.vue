<template>
  <div class="emt">
    <div class="emt-toolbar">
      <span class="emt-title">Emby元数据翻译</span>
      <span v-if="data" class="emt-chip" :class="data.enabled ? 'ok' : ''">
        {{ data.enabled ? '运行中' : '已停用' }}
      </span>
      <div class="emt-sp"></div>
      <div class="emt-actions">
        <span class="emt-switchwrap"><span class="emt-switchlabel">启用</span>
          <button type="button" class="emt-sw" role="switch" aria-label="启用插件"
            :aria-checked="enabled" :class="{ on: enabled }" :disabled="toggling || !data"
            @click="toggleEnabled"></button>
        </span>
        <button type="button" class="emt-iconbtn pri" title="刷新" aria-label="刷新"
          :disabled="loading" @click="load">
          <svg viewBox="0 0 24 24" :class="{ spin: loading }"><path d="M17.65,6.35C16.2,4.9 14.21,4 12,4A8,8 0 0,0 4,12A8,8 0 0,0 12,20A8,8 0 0,0 20,12H18A6,6 0 0,1 12,18A6,6 0 0,1 6,12A6,6 0 0,1 12,6C13.18,6 14.21,6.45 15,7.18L12,10H19V3L17.65,6.35Z"/></svg>
        </button>
        <button type="button" class="emt-iconbtn pri" :title="scanning ? '扫描中…' : '手动扫描'"
          :aria-label="scanning ? '扫描中' : '手动扫描'" :disabled="scanning || !data" @click="scan">
          <svg viewBox="0 0 24 24" :class="{ spin: scanning }"><path d="M8,5.14V19.14L19,12.14L8,5.14Z"/></svg>
        </button>
      </div>
      <button type="button" v-if="show_switch" class="emt-iconbtn pri" title="设置" aria-label="设置" @click="emit('switch')">
        <svg viewBox="0 0 24 24"><path d="M19.14,12.94c0.04-0.3,0.06-0.61,0.06-0.94c0-0.32-0.02-0.64-0.07-0.94l2.03-1.58c0.18-0.14,0.23-0.41,0.12-0.61 l-1.92-3.32c-0.12-0.22-0.37-0.29-0.59-0.22l-2.39,0.96c-0.5-0.38-1.03-0.7-1.62-0.94L14.4,2.81c-0.04-0.24-0.24-0.41-0.48-0.41 h-3.84c-0.24,0-0.43,0.17-0.47,0.41L9.25,5.35C8.66,5.59,8.12,5.92,7.63,6.29L5.24,5.33C5.01,5.24,4.77,5.31,4.65,5.53L2.74,8.85 C2.62,9.05,2.66,9.31,2.86,9.45l2.03,1.58C4.84,11.36,4.8,11.69,4.8,12s0.02,0.64,0.07,0.94l-2.03,1.58c-0.18,0.14-0.23,0.41-0.12,0.61 l1.92,3.32c0.12,0.22,0.37,0.29,0.59,0.22l2.39-0.96c0.5,0.38,1.03,0.7,1.62,0.94l0.36,2.54c0.05,0.24,0.24,0.41,0.48,0.41h3.84 c0.24,0,0.44-0.17,0.47-0.41l0.36-2.54c0.59-0.24,1.13-0.56,1.62-0.94l2.39,0.96c0.22,0.08,0.47,0,0.59-0.22l1.92-3.32 c0.12-0.22,0.07-0.47-0.12-0.61L19.14,12.94zM12,15.6c-1.98,0-3.6-1.62-3.6-3.6s1.62-3.6,3.6-3.6s3.6,1.62,3.6,3.6S13.98,15.6,12,15.6z"/></svg>
      </button>
      <button type="button" class="emt-iconbtn pri" title="关闭" aria-label="关闭" @click="emit('close')">
        <svg viewBox="0 0 24 24"><path d="M19,6.41L17.59,5L12,10.59L6.41,5L5,6.41L10.59,12L5,17.59L6.41,19L12,13.41L17.59,19L19,17.59L13.41,12L19,6.41z"/></svg>
      </button>
    </div>

    <div v-if="message" class="emt-msg" :class="{ err: messageErr }">{{ message }}</div>

    <div class="emt-main">
      <div class="emt-eyebrow">运行总览</div>
      <div class="emt-stats">
        <div class="emt-stat">
          <div class="l"><span>已处理条目</span><span>指纹</span></div>
          <div class="v">{{ fmt(data?.processed_count) }}</div>
          <div class="d">指纹跳过 {{ fmt(stats.skipped_total) }} 次</div>
        </div>
        <div class="emt-stat">
          <div class="l"><span>累计更新词条</span></div>
          <div class="v">{{ fmt(stats.changed_total) }}</div>
          <div class="d">People 改名 {{ fmt(stats.people_renamed_total) }} · 统计自 {{ sinceDate }}</div>
        </div>
        <div class="emt-stat">
          <div class="l"><span>翻译缓存</span><span>命中率 {{ hitRate }}</span></div>
          <div class="v">{{ fmt(cache.total) }}</div>
          <div class="d">{{ engineText }}</div>
        </div>
        <div class="emt-stat">
          <div class="l"><span>源头补全队列</span><span>上限 {{ recheck.daily_cap ?? 20 }}/日</span></div>
          <div class="v">{{ fmt(recheck.queue_count) }}</div>
          <div class="d">{{ recheck.enabled ? '复查开启' : '复查关闭' }} · 最近补全 {{ lastRecheck }}</div>
        </div>
      </div>

      <div class="emt-section">
        <div class="emt-sec-head">
          <div>
            <div class="emt-sec-title">需要关注</div>
            <div class="emt-sec-sub">只显示异常，正常项不在此列</div>
          </div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <span v-for="(chip, i) in attention" :key="i" class="emt-chip" :class="chip.cls">{{ chip.text }}</span>
          <span v-if="!attention.length" class="emt-chip ok">暂无异常</span>
        </div>
      </div>
    </div>

    <div class="emt-subtabs" role="tablist" aria-label="数据页签">
      <button type="button" v-for="t in tabs" :key="t.key" class="emt-subtab" role="tab"
        :aria-selected="tab === t.key" :class="{ on: tab === t.key }"
        @click="tab = t.key; page = 1">{{ t.label }}<span v-if="t.count !== undefined"
          class="emt-tabcount" :class="{ err: t.count > 0 }">{{ t.count }}</span></button>
    </div>

    <div class="emt-main" style="padding-top:6px">
      <div class="emt-section">
        <template v-if="tab !== 'health'">
          <div v-if="!pageRows.length" class="emt-empty">
            {{ loading ? '加载中…' : emptyText }}
          </div>
          <div v-for="(row, i) in pageRows" :key="i" class="emt-row">
            <span class="time">{{ row.time }}</span>
            <div class="emt-row-main">
              <div class="ttl">{{ row.title }}</div>
              <div class="meta">{{ row.meta }}</div>
            </div>
            <span v-if="row.tag" class="emt-chip emt-row-tag" :class="row.tagCls">{{ row.tag }}</span>
            <span v-else class="emt-row-tag"></span>
            <span v-if="row.status" class="emt-chip emt-row-status" :class="row.statusCls">{{ row.status }}</span>
            <span v-else class="emt-row-status"></span>
          </div>
          <div class="emt-pager">
            <span class="range">{{ rangeText }}</span>
            <div class="pages">
              <button type="button" class="pg" aria-label="上一页" :disabled="page <= 1" @click="page--">‹</button>
              <button type="button" v-for="p in pageNums" :key="p" class="pg" :class="{ on: p === page }"
                :aria-current="p === page ? 'page' : undefined" @click="page = p">{{ p }}</button>
              <button type="button" class="pg" aria-label="下一页" :disabled="page >= pageCount" @click="page++">›</button>
            </div>
            <span class="psize">每页 10 条</span>
          </div>
        </template>
        <template v-else>
          <div class="emt-kv">
            <span class="k">神医缓存目录</span>
            <span>{{ data?.cachepro || '—' }}（{{ data?.cachepro_writable ? '可写' : '不可写' }}）</span>
            <span class="k">已选媒体库</span>
            <span>{{ libraryNames || '未选择（不处理任何库）' }}</span>
            <span class="k">自动触发</span>
            <span>{{ data?.auto_trigger ? '整理完成自动翻译' : '关闭（手动/每日增量）' }}</span>
            <span class="k">每日增量</span>
            <span>Cron {{ health.daily_cron || '—' }} · 上限 {{ data?.daily_cap ?? '—' }} 条</span>
            <span class="k">手动扫描上限</span><span>{{ data?.manual_cap ?? '—' }} 条</span>
            <span class="k">翻译模式</span>
            <span>{{ data?.ai_translate_mode === 'fast' ? '快速模式' : '顾问模式' }}</span>
            <span class="k">重试状态</span>
            <span>冷却中 {{ health.retry_cooling ?? 0 }} · 累计 {{ health.retry_total ?? 0 }}</span>
            <span class="k">最近处理</span><span>{{ lastItem }}</span>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import '../ui.css'

const props = defineProps({
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: 'EmbyMetaTranslate' },
  sourcePluginId: { type: String, default: '' },
  show_switch: { type: Boolean, default: true },
  hostSdk: { type: Object, default: null },
})
const emit = defineEmits(['action', 'switch', 'close'])

const data = ref(null)
const loading = ref(false)
const scanning = ref(false)
const toggling = ref(false)
const message = ref('')
const messageErr = ref(false)
const tab = ref('history')
const page = ref(1)
const PAGE_SIZE = 10
const tabs = computed(() => [
  { key: 'history', label: '最近处理' },
  { key: 'failures', label: '失败记录', count: failureTotal.value },
  { key: 'cache', label: '翻译缓存' },
  { key: 'recheck', label: '源头补全' },
  { key: 'health', label: '健康状态' },
])
const failureTotal = computed(() =>
  data.value?.failure_total ?? (data.value?.failures || []).length)
const emptyText = computed(() =>
  tab.value === 'failures' ? '暂无失败记录' : '暂无记录')

const enabled = computed(() => !!data.value?.enabled)
const stats = computed(() => data.value?.stats || {})
const cache = computed(() => data.value?.cache || {})
const recheck = computed(() => data.value?.source_recheck || {})
const health = computed(() => data.value?.health || {})
const libraryNames = computed(() => (data.value?.library_names || []).join('、'))
const lastItem = computed(() => data.value?.status?.last_item || '无')
const sinceDate = computed(() => fmtDate(stats.value.since))
const hitRate = computed(() => `${Math.round((cache.value.hit_rate || 0) * 100)}%`)
const engineText = computed(() => {
  const by = cache.value.by_engine || {}
  const parts = [['ai', 'AI'], ['douban', '豆瓣'], ['tmdb', 'TMDB']]
    .filter(([k]) => by[k]).map(([k, label]) => `${label} ${fmt(by[k])}`)
  if (by.unknown) parts.push(`未知 ${fmt(by.unknown)}`)
  return parts.join(' · ') || '暂无缓存'
})
const lastRecheck = computed(() => {
  const recent = recheck.value.recent || []
  return recent.length ? fmtTs(recent[0].at) : '暂无'
})
const attention = computed(() => {
  const d = data.value
  if (!d) return []
  const chips = []
  if (!d.cachepro_writable) chips.push({ cls: 'err', text: d.cachepro_message || '神医缓存目录不可写' })
  const libs = d.library_names || []
  if (!libs.length) chips.push({ cls: 'warn', text: '未选择媒体库，不处理任何库' })
  const residual = (d.history || []).filter(h => (h.people_residual || 0) > 0).length
  if (residual) chips.push({ cls: 'warn', text: `近记录英文残留 ${residual} 条待复查` })
  const failed = d.failure_total ?? (d.failures || []).length
  if (failed) chips.push({ cls: 'err', text: `失败记录 ${failed} 条` })
  if ((health.value.retry_cooling || 0) > 0)
    chips.push({ cls: 'warn', text: `重试冷却中 ${health.value.retry_cooling} 条` })
  return chips
})


function fmt(n) {
  return Number(n || 0).toLocaleString('zh-CN')
}
function fmtTs(ts) {
  if (!ts) return '—'
  const d = new Date(Number(ts) * 1000)
  const p = x => String(x).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}
function fmtDate(ts) {
  if (!ts) return '—'
  const d = new Date(Number(ts) * 1000)
  const p = x => String(x).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}
function unwrap(response) {
  if (response && typeof response === 'object' && 'success' in response && 'data' in response) {
    if (response.success === false) throw new Error(response.message || '请求失败')
    return response.data
  }
  return response
}
function showMessage(text, err = false) {
  message.value = text
  messageErr.value = err
}

const rows = computed(() => {
  const d = data.value || {}
  if (tab.value === 'history') {
    return (d.history || []).map(h => ({
      time: fmtTs(h.at),
      title: h.title || h.key || '未命名条目',
      meta: `${h.media_type === 'tv' ? '剧集' : '电影'} · 改动 ${h.changed || 0}` +
        ` · People 改名 ${h.people_updated || 0}` +
        ((h.people_residual || 0) > 0 ? ` · 英文残留 ${h.people_residual}` : '') +
        (h.error ? ` · ${h.error}` : ''),
      tag: h.skipped ? '指纹跳过' : '',
      tagCls: '',
      status: h.ok === false ? '失败' : (h.skipped ? '跳过' : '完成'),
      statusCls: h.ok === false ? 'err' : (h.skipped ? 'warn' : 'ok'),
    }))
  }
  if (tab.value === 'failures') {
    return (d.failures || []).map(h => ({
      time: fmtTs(h.at),
      title: h.title || h.key || '未命名条目',
      meta: `${h.media_type === 'tv' ? '剧集' : '电影'} · ${h.error || '处理失败'}` +
        ((h.translation_residual || 0) > 0
          ? ` · 未译残留 ${h.translation_residual}` : '') +
        ((h.people_residual || 0) > 0
          ? ` · 英文残留 ${h.people_residual}` : '') +
        ` · 改动 ${h.changed || 0}`,
      tag: h.key || '',
      tagCls: '',
      status: '失败',
      statusCls: 'err',
    }))
  }
  if (tab.value === 'cache') {
    const label = { ai: 'AI', douban: '豆瓣', tmdb: 'TMDB' }
    return (cache.value.recent || []).map(r => ({
      time: fmtTs(r.updated_at),
      title: `${r.original || ''} → ${r.translated || ''}`,
      meta: `命中 ${r.hit_count || 0} 次`,
      tag: label[r.engine] || r.engine || '',
      tagCls: r.engine === 'douban' ? 'pri' : '',
      status: '',
      statusCls: '',
    }))
  }
  if (tab.value === 'recheck') {
    return (recheck.value.items || []).map(r => ({
      time: fmtTs(r.first_at),
      title: r.title || r.key || '未命名条目',
      meta: `${r.media_type === 'tv' ? '剧集' : '电影'} · 检查 ${r.attempts || 0} 次` +
        ` · 连续无变化 ${r.unchanged_count || 0}` +
        (r.last_check ? ` · 最近检查 ${fmtTs(r.last_check)}` : ' · 尚未检查'),
      tag: r.douban_present ? '豆瓣已到' : '等源头补齐',
      tagCls: r.douban_present ? 'pri' : 'warn',
      status: '队列中',
      statusCls: 'warn',
    }))
  }
  return []
})
const pageCount = computed(() => Math.max(1, Math.ceil(rows.value.length / PAGE_SIZE)))
const pageRows = computed(() =>
  rows.value.slice((page.value - 1) * PAGE_SIZE, page.value * PAGE_SIZE))
const pageNums = computed(() => {
  const total = pageCount.value
  const cur = Math.min(page.value, total)
  const nums = []
  for (let p = Math.max(1, cur - 2); p <= Math.min(total, cur + 2); p++) nums.push(p)
  return nums
})
const rangeText = computed(() => {
  const total = rows.value.length
  if (!total) return '共 0 条'
  const from = (page.value - 1) * PAGE_SIZE + 1
  const to = Math.min(total, page.value * PAGE_SIZE)
  return `第 ${from}–${to} 条 / 共 ${total} 条`
})

async function load() {
  if (!props.api || typeof props.api.get !== 'function') return
  loading.value = true
  try {
    data.value = unwrap(await props.api.get(`plugin/${props.pluginId}/dashboard`)) || {}
    if (page.value > pageCount.value) page.value = pageCount.value
  } catch (err) {
    showMessage(err?.message || String(err), true)
  } finally {
    loading.value = false
  }
}
async function scan() {
  scanning.value = true
  message.value = ''
  try {
    const result = unwrap(await props.api.post(`plugin/${props.pluginId}/ui/scan`, {})) || {}
    if (result.ok === false) throw new Error(result.error || '扫描未执行')
    const parts = []
    if (result.candidates !== undefined) parts.push(`候选 ${result.candidates}`)
    if (result.processed !== undefined) parts.push(`处理 ${result.processed}`)
    if (result.counted !== undefined) parts.push(`计入上限 ${result.counted}`)
    if (result.skipped !== undefined) parts.push(`跳过 ${result.skipped}`)
    if (result.changed !== undefined) parts.push(`改动 ${result.changed}`)
    showMessage(`手动扫描完成${parts.length ? '：' + parts.join(' · ') : ''}`)
    await load()
  } catch (err) {
    showMessage(`手动扫描失败：${err?.message || err}`, true)
  } finally {
    scanning.value = false
  }
}
async function toggleEnabled() {
  toggling.value = true
  try {
    const result = unwrap(await props.api.post(
      `plugin/${props.pluginId}/ui/enabled`, { enabled: !enabled.value })) || {}
    if (data.value) data.value.enabled = !!result.enabled
    showMessage(result.enabled ? '插件已启用' : '插件已停用')
  } catch (err) {
    showMessage(`切换失败：${err?.message || err}`, true)
  } finally {
    toggling.value = false
  }
}
onMounted(load)
</script>
