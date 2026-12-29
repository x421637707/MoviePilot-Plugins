<template>
  <div class="mgf-config">
    <v-card variant="flat" class="mgf-config-card">
      <div class="mgf-config-toolbar">
        <span class="mgf-config-heading">Emby查漏补缺</span>
        <v-spacer />
        <v-switch v-model="config.enabled" label="启用插件" color="primary" inset
          hide-details density="compact" class="mgf-master-switch"
          :class="{ 'mgf-changed': isChanged('enabled') }" />
        <v-btn icon variant="text" title="返回列表页" @click="emit('switch')">
          <v-icon>mdi-view-list-outline</v-icon></v-btn>
        <v-btn icon variant="text" title="关闭" @click="emit('close')">
          <v-icon>mdi-close</v-icon></v-btn>
      </div>
      <v-card-text class="mgf-config-body">
        <v-alert v-if="error" type="error" variant="tonal" class="mb-4">{{ error }}</v-alert>
        <div class="mgf-layout">
          <div class="mgf-nav">
            <div class="mgf-nav-group">设置</div>
            <button v-for="item in sections" :key="item.key" class="mgf-nav-item"
              :class="{ 'mgf-nav-on': section === item.key }" :title="item.dotTitle || ''"
              @click="section = item.key">
              {{ item.label }}<span v-if="item.dot" class="mgf-dot" :class="item.dot"></span>
            </button>
          </div>
          <div class="mgf-main">

        <v-card v-show="section === 'basic'" variant="flat" class="mgf-section">
          <v-card-text>
            <div class="mgf-section-title">扫描与通知</div>
            <div class="mgf-switch-rows">
              <v-switch v-model="config.notify" label="扫描通知" color="primary" inset hide-details
                :class="{ 'mgf-changed': isChanged('notify') }" />
              <div class="mgf-switch-row-wrap">
                <v-switch v-model="config.onlyonce" label="保存后立即扫描" color="primary" inset
                  hide-details :disabled="!config.enabled"
                  :class="{ 'mgf-changed': isChanged('onlyonce') }" />
                <div v-if="!config.enabled" class="mgf-field-hint mgf-switch-row-hint">
                  插件未启用，保存后不会立即扫描；先打开顶栏「启用插件」再勾选。</div>
              </div>
            </div>
            <div class="mgf-field-grid mgf-cron-grid">
              <v-text-field v-model="config.scan_cron" label="定时扫描" variant="outlined" density="compact"
                class="mgf-cron-field" :class="{ 'mgf-changed': isChanged('scan_cron') }" placeholder="0 3 * * *" hint="标准五段 cron，留空不定时" persistent-hint />
              <div class="mgf-switch-field">
                <v-switch v-model="config.auto_subscribe" label="定时自动订阅" color="primary" inset
                  hide-details :disabled="!config.scan_cron"
                  :class="{ 'mgf-changed': isChanged('auto_subscribe') }" />
                <div class="mgf-field-hint">
                  定时扫描后自动给缺失季建订阅（从首个缺集起订，已有订阅跳过）</div>
                <v-text-field v-model.number="config.auto_subscribe_limit" label="自动订阅单轮上限"
                  type="number" min="1" max="200" variant="outlined" density="compact"
                  class="mgf-num-field" :class="{ 'mgf-changed': isChanged('auto_subscribe_limit') }" hint="定时自动订阅一轮最多新建几个" persistent-hint />
              </div>
            </div>
            <div class="mgf-sub-title">高级</div>
            <div class="mgf-field-grid mgf-advanced-grid">
              <v-text-field v-model.number="config.concurrency" label="并发数" type="number" min="1" max="16"
                variant="outlined" density="compact" class="mgf-num-field"
                :class="{ 'mgf-changed': isChanged('concurrency') }"
                hint="网络不稳定时调低" persistent-hint />
              <v-text-field v-model.number="config.air_buffer_days" label="播出缓冲天数" type="number" min="0"
                variant="outlined" density="compact" class="mgf-num-field"
                :class="{ 'mgf-changed': isChanged('air_buffer_days') }"
                hint="播出后隔几天才算缺失" persistent-hint />
            </div>
          </v-card-text>
        </v-card>

        <v-card v-show="section === 'scope'" variant="flat" class="mgf-section">
          <v-card-text>
            <div class="mgf-section-title">检查范围</div>
            <div class="mgf-switch-rows">
              <v-switch v-model="config.check_tv" label="剧集缺季/缺集" color="primary" inset hide-details
              :class="{ 'mgf-changed': isChanged('check_tv') }" />
              <v-switch v-model="config.check_collection" label="电影合集缺片" color="primary" inset hide-details
              :class="{ 'mgf-changed': isChanged('check_collection') }" />
              <v-switch v-model="config.include_specials" label="包含特别篇（第0季）" color="primary" inset hide-details
              :class="{ 'mgf-changed': isChanged('include_specials') }" />
            </div>
            <div class="mgf-field-hint mgf-section-note">剧集与合集至少保留一种。</div>
            <div class="mgf-sub-title">剧集检查范围（三选一）</div>
            <v-btn-toggle v-model="config.tv_check_mode" mandatory density="compact"
              variant="outlined" class="mgf-mode-toggle"
              :class="{ 'mgf-changed': isChanged('tv_check_mode') }">
              <v-btn value="all" size="small">全部缺失（含整季）</v-btn>
              <v-btn value="existing" size="small">仅库中已有季</v-btn>
              <v-btn value="subscribed" size="small">仅订阅中的季</v-btn>
            </v-btn-toggle>
            <div class="mgf-field-hint mgf-mode-desc">{{ modeDesc }}合集缺片不受此选项影响。</div>
            <div class="mgf-sub-title">免检策略</div>
            <div class="mgf-switch-rows">
              <v-switch v-model="config.completed_exempt_enabled" label="完结剧自动免检" color="primary" inset hide-details
              :class="{ 'mgf-changed': isChanged('completed_exempt_enabled') }" />
            </div>
            <details class="mgf-fold">
              <summary>完结免检说明</summary>
              <div class="mgf-field-hint">
                开启后，已完结且仍有缺集的剧会被自动整剧忽略、不再提示；
                可在列表页「忽略规则」删除恢复，删除后不再自动免检。默认关。</div>
            </details>
          </v-card-text>
        </v-card>

        <v-card v-show="section === 'libraries'" variant="flat" class="mgf-section">
          <v-card-text>
            <div class="d-flex align-center flex-wrap ga-2 mb-1">
              <div class="mgf-section-title mgf-section-title-inline">扫描媒体库</div>
              <v-chip size="x-small" variant="tonal">
                已选 {{ (config.libraries || []).length }} / {{ libraries.length }}</v-chip>
              <v-spacer />
              <v-btn size="x-small" variant="tonal" rounded="pill" :loading="loading"
                prepend-icon="mdi-refresh" title="刷新媒体库列表" @click="loadOptions">刷新</v-btn>
              <v-btn size="x-small" variant="tonal" rounded="pill" :disabled="!libraries.length"
                @click="selectAllLibraries">全选</v-btn>
              <v-btn size="x-small" variant="text" rounded="pill" :disabled="!(config.libraries || []).length"
                @click="config.libraries = []">清空</v-btn>
            </div>
            <div class="mgf-field-hint mgf-section-note">
              不勾选（清空）表示扫描全部电影与电视剧库；勾选后只扫所选库。</div>
            <div v-if="!libraries.length" class="text-medium-emphasis">
              未读取到媒体库，请确认 Emby 已在 MoviePilot 中连接。
            </div>
            <div v-else class="mgf-lib-grid">
              <label v-for="lib in libraries" :key="lib.id" class="mgf-lib-card"
                :class="{ 'mgf-lib-selected': (config.libraries || []).includes(lib.name), 'mgf-lib-changed': isLibraryChanged(lib.name) }">
                <v-checkbox-btn v-model="config.libraries" :value="lib.name"
                  density="compact" hide-details class="flex-shrink-0" />
                <span class="mgf-lib-name">{{ lib.name }}</span>
                <v-chip size="x-small" variant="tonal" class="flex-shrink-0">{{ lib.type }}</v-chip>
              </label>
            </div>
            <div v-if="unknownLibraries.length" class="text-caption text-warning mt-2">
              配置里还有 {{ unknownLibraries.length }} 个 Emby 中不存在的库名
              （{{ unknownLibraries.join('、') }}，可能已改名），保存时会原样保留；
              点「清空」可一并去掉。</div>
          </v-card-text>
        </v-card>

        <v-card v-show="section === 'download'" variant="flat" class="mgf-section">
          <v-card-text>
            <div class="mgf-section-title">补齐与下载</div>
            <div class="mgf-field-grid mgf-limit-grid">
              <v-text-field v-model.number="config.batch_subscribe_limit" label="批量订阅单次上限"
                type="number" min="1" max="200" variant="outlined" density="compact"
                class="mgf-num-field" :class="{ 'mgf-changed': isChanged('batch_subscribe_limit') }" hint="一次最多新建几个订阅，超出留待下次" persistent-hint />
              <v-text-field v-model.number="config.max_candidates" label="候选显示数量" type="number" min="1" max="50"
                variant="outlined" density="compact" class="mgf-num-field"
                :class="{ 'mgf-changed': isChanged('max_candidates') }"
                hint="候选列表最多显示几条" persistent-hint />
              <div class="mgf-field-note">
                护栏：批量/自动订阅都先算总量、按上限截断，已有订阅跳过不重置，
                逐项结果在列表页回执；本插件新建的订阅可在「订阅记录」里撤销。</div>
            </div>
            <div class="mgf-field-grid mgf-download-grid">
              <v-text-field v-model="config.downloader" label="下载器（留空默认）"
                variant="outlined" density="compact"
                :class="{ 'mgf-changed': isChanged('downloader') }"
                hint="搜索下载提交到哪个下载器，留空用 MP 默认" persistent-hint />
              <v-text-field v-model="config.save_path" label="保存路径（留空默认）"
                variant="outlined" density="compact"
                :class="{ 'mgf-changed': isChanged('save_path') }"
                hint="下载保存目录，留空用下载器/MP 默认路径" persistent-hint />
            </div>
          </v-card-text>
        </v-card>

        <div class="mgf-foot-note">
          查漏只对比媒体库与 TMDB 资料，补齐靠搜索下载或订阅，插件不删除媒体文件；
          永久忽略（整剧/整季/从第 N 集起查/合集）在列表页设置，保存后立即生效。
        </div>
          </div>
        </div>
      </v-card-text>
      <v-card-actions class="mgf-config-actions">
        <span v-if="dirty" class="mgf-dirty">● {{ changedSectionLabels.join('、') }} 有未保存修改</span>
        <v-spacer />
        <v-btn variant="tonal" rounded="pill" :disabled="!dirty" @click="resetConfig">取消</v-btn>
        <v-btn color="primary" rounded="pill" :loading="saving" @click="saveConfig">保存配置</v-btn>
      </v-card-actions>
    </v-card>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'

const props = defineProps({
  initialConfig: { type: Object, default: () => ({}) },
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: 'MediaGapFinder' },
  sourcePluginId: { type: String, default: '' },
})
const emit = defineEmits(['save', 'close', 'switch'])

const section = ref('basic')
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const libraries = ref([])

const config = reactive({
  enabled: false,
  notify: true,
  onlyonce: false,
  libraries: [],
  check_tv: true,
  check_collection: true,
  tv_check_mode: 'all',
  only_subscribed: false,
  completed_exempt_enabled: false,
  concurrency: 4,
  air_buffer_days: 1,
  include_specials: false,
  scan_cron: '',
  auto_subscribe: false,
  batch_subscribe_limit: 20,
  auto_subscribe_limit: 20,
  max_candidates: 20,
  downloader: '',
  save_path: '',
  ...(props.initialConfig || {}),
})

function unwrap(response) {
  if (response && typeof response === 'object' && 'success' in response && 'data' in response) {
    return response.data
  }
  return response
}

// 未保存定位（与 Emby元数据翻译同口径）：左菜单粉点只表示该分区有未保存修改，
// 不再用绿点表示启用/已选状态；底栏列出改动分区，字段级标记见 mgf-changed。
const FIELD_SECTION = {
  enabled: 'basic', notify: 'basic', onlyonce: 'basic', scan_cron: 'basic',
  auto_subscribe: 'basic', auto_subscribe_limit: 'basic',
  concurrency: 'basic', air_buffer_days: 'basic',
  check_tv: 'scope', check_collection: 'scope', include_specials: 'scope',
  tv_check_mode: 'scope', only_subscribed: 'scope', completed_exempt_enabled: 'scope',
  libraries: 'libraries',
  batch_subscribe_limit: 'download', max_candidates: 'download',
  downloader: 'download', save_path: 'download',
}
const SECTION_LABELS = {
  basic: '扫描与通知', scope: '检查范围', libraries: '扫描媒体库', download: '补齐与下载',
}
function eqVal(a, b) {
  if (Array.isArray(a) || Array.isArray(b)) {
    // 多选按集合比：统一字符串类型+排序去重，勾选顺序不算改动
    // （取消再勾选会 append 到末尾，顺序敏感比较会让脏标记永不清）
    const norm = v => [...new Set((Array.isArray(v) ? v : []).map(x => String(x)))].sort()
    const na = norm(a), nb = norm(b)
    return na.length === nb.length && na.every((v, i) => v === nb[i])
  }
  const numeric = v => v !== '' && v !== null && v !== undefined &&
    typeof v !== 'boolean' && Number.isFinite(Number(v))
  if (numeric(a) && numeric(b) && (typeof a === 'number' || typeof b === 'number'))
    return Number(a) === Number(b)
  return a === b
}
// 已保存基线：选项加载完成后建立（取消回到这里，保存后更新）
const savedState = ref(null)
const changedFields = computed(() => {
  const out = new Set()
  if (!savedState.value) return out
  Object.keys(FIELD_SECTION).forEach(k => {
    if (!eqVal(config[k], savedState.value[k])) out.add(k)
  })
  return out
})
function isChanged(key) { return changedFields.value.has(key) }
function isLibraryChanged(name) {
  if (!savedState.value) return false
  const was = (savedState.value.libraries || []).some(v => String(v) === String(name))
  return was !== (config.libraries || []).some(v => String(v) === String(name))
}
const changedSections = computed(() =>
  Object.keys(SECTION_LABELS).filter(sec =>
    [...changedFields.value].some(k => FIELD_SECTION[k] === sec)))
const changedSectionLabels = computed(() =>
  changedSections.value.map(sec => SECTION_LABELS[sec]))
const sections = computed(() =>
  Object.entries(SECTION_LABELS).map(([key, label]) => ({
    key, label,
    dot: changedSections.value.includes(key) ? 'mgf-dot-dirty' : '',
    dotTitle: changedSections.value.includes(key) ? '有未保存修改' : '',
  })))
const modeDesc = computed(() => ({
  all: '全部缺失：整季全缺和已有季的缺集都报。',
  existing: '仅库中已有季：只查库里至少已有一集的季内部断层，整季全缺不报。',
  subscribed: '仅订阅中的季：只查 MP 正在订阅的季、从订阅起始集起查，读不到订阅扫描直接失败。',
}[config.tv_check_mode] || ''))
const dirty = computed(() => changedFields.value.size > 0)
function takeSnapshot() {
  savedState.value = JSON.parse(JSON.stringify(config))
}
function resetConfig() {
  if (!savedState.value) return
  Object.assign(config, JSON.parse(JSON.stringify(savedState.value)))
  error.value = ''
}

const unknownLibraries = computed(() => {
  const known = new Set(libraries.value.map(lib => lib.name))
  return (config.libraries || []).filter(name => libraries.value.length && !known.has(name))
})

function selectAllLibraries() {
  config.libraries = [...new Set([
    ...libraries.value.map(lib => lib.name),
    ...unknownLibraries.value,
  ])]
}

async function loadOptions() {
  if (!props.api || typeof props.api.get !== 'function') return
  loading.value = true
  try {
    const data = unwrap(await props.api.get(`plugin/${props.pluginId}/options`)) || {}
    libraries.value = data.libraries || []
    if (data.error) error.value = data.error
    if (data.config) {
      Object.keys(config).forEach(key => {
        if (data.config[key] !== undefined && data.config[key] !== null) {
          config[key] = data.config[key]
        }
      })
      if (!['all', 'existing', 'subscribed'].includes(config.tv_check_mode)) {
        config.tv_check_mode = data.config.only_subscribed ? 'subscribed' : 'all'
      }
    }
  } catch (err) {
    error.value = err?.message || String(err)
  } finally {
    loading.value = false
    if (!dirty.value) takeSnapshot()
  }
}

function saveConfig() {
  const cron = String(config.scan_cron || '').trim()
  if (cron && cron.split(/\s+/).length !== 5) {
    error.value = '定时扫描 cron 需为五段（如 0 3 * * *），或留空不定时'
    return
  }
  if (!config.check_tv && !config.check_collection) {
    error.value = '剧集与合集检查至少保留一种'
    return
  }
  error.value = ''
  saving.value = true
  emit('save', {
    ...(props.initialConfig || {}),
    enabled: !!config.enabled,
    notify: !!config.notify,
    onlyonce: !!config.onlyonce,
    libraries: [...(config.libraries || [])],
    check_tv: !!config.check_tv,
    check_collection: !!config.check_collection,
    tv_check_mode: ['all', 'existing', 'subscribed'].includes(config.tv_check_mode)
      ? config.tv_check_mode : 'all',
    only_subscribed: config.tv_check_mode === 'subscribed',
    completed_exempt_enabled: !!config.completed_exempt_enabled,
    concurrency: Math.min(16, Math.max(1, Number(config.concurrency) || 4)),
    air_buffer_days: Math.max(0, Number(config.air_buffer_days) || 0),
    include_specials: !!config.include_specials,
    scan_cron: String(config.scan_cron || '').trim(),
    auto_subscribe: !!config.auto_subscribe && !!String(config.scan_cron || '').trim(),
    batch_subscribe_limit: Math.min(200, Math.max(1, Number(config.batch_subscribe_limit) || 20)),
    auto_subscribe_limit: Math.min(200, Math.max(1, Number(config.auto_subscribe_limit) || 20)),
    max_candidates: Math.min(50, Math.max(1, Number(config.max_candidates) || 20)),
    downloader: String(config.downloader || '').trim(),
    save_path: String(config.save_path || '').trim(),
  })
  takeSnapshot()
  setTimeout(() => { saving.value = false }, 800)
}

if (!['all', 'existing', 'subscribed'].includes(config.tv_check_mode)) {
  config.tv_check_mode = config.only_subscribed ? 'subscribed' : 'all'
}

onMounted(loadOptions)
</script>

<style scoped>
/* 设置页整体：宽屏用满宽度规整网格，与列表页同风格
   （18px 圆角、主题变量深浅色、tonal 区块），不再全堆左侧。
   注意：宿主控件覆盖必须用属性选择器 [class~="v-..."] 写，
   不能写 .v-... 类选择器——构建的 vuetify-filter 会删掉一切
   含 ".v-" 的规则，v1.2.6/1.2.7 的开关/输入框覆盖就是这样
   没进 dist，手机端标签被宿主布局挤成一字一行。 */
.mgf-config {
  width: 100%; max-width: 100%; min-width: 0; text-align: left;
  container-type: inline-size;
}
.mgf-config *, .mgf-config *::before, .mgf-config *::after { box-sizing: border-box; }
.mgf-config-card { border-radius: 12px; }
.mgf-config-toolbar {
  display: flex; align-items: center; gap: 8px; min-height: 56px;
  padding: 6px 8px 6px 16px; flex-wrap: nowrap;
  border-bottom: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
.mgf-config-heading { font-size: 18px; font-weight: 600; white-space: nowrap; }
.mgf-master-switch { flex: none; width: auto; }
.mgf-master-switch :deep([class~="v-selection-control"]) {
  flex-direction: row-reverse; gap: 8px; min-height: 40px;
}
.mgf-master-switch :deep([class~="v-label"]) {
  white-space: nowrap; font-size: 14px; opacity: 1;
}
.mgf-config-body { padding: 0; }
.mgf-layout { display: flex; align-items: stretch; }
.mgf-nav {
  width: 160px; flex: 0 0 160px; padding: 6px 0;
  border-right: 1px solid rgba(var(--v-theme-on-surface), 0.07);
  background: rgba(var(--v-theme-on-surface), 0.02);
}
.mgf-nav-group {
  padding: 8px 16px 3px; font-size: 10px; letter-spacing: 0.06em;
  color: rgba(var(--v-theme-on-surface), 0.45);
}
.mgf-nav-item {
  min-height: 40px; margin: 2px 8px; padding: 0 10px; width: calc(100% - 16px);
  display: flex; align-items: center; gap: 8px; border-radius: 8px;
  font-size: 13px; color: rgba(var(--v-theme-on-surface), 0.75);
  cursor: pointer; white-space: nowrap; border: 0; background: transparent;
  text-align: left;
}
.mgf-nav-on {
  background: rgba(var(--v-theme-primary), 0.10);
  color: rgba(var(--v-theme-on-surface), 0.92); font-weight: 600;
}
.mgf-dot {
  width: 6px; height: 6px; border-radius: 50%; margin-left: auto; flex: none;
  background: rgba(var(--v-theme-on-surface), 0.35);
}
/* 左菜单小点只表示未保存修改（粉色，与 Emby元数据翻译一致），不再表示启用状态 */
.mgf-dot-dirty {
  width: 8px; height: 8px; background: rgb(var(--v-theme-primary));
  box-shadow: 0 0 0 3px rgba(var(--v-theme-primary), 0.18);
}
/* 字段级未保存标记：标签小圆点 + 主色边框/左色条，改回原值自动消失 */
.mgf-changed :deep([class~="v-label"])::after {
  content: ""; display: inline-block; width: 6px; height: 6px; border-radius: 50%;
  background: rgb(var(--v-theme-primary)); margin-left: 6px; vertical-align: 2px;
}
.mgf-switch-rows .mgf-changed, .mgf-switch-field .mgf-changed {
  box-shadow: inset 3px 0 0 rgb(var(--v-theme-primary)); border-radius: 4px;
}
.mgf-changed :deep([class~="v-field__outline"]) {
  color: rgba(var(--v-theme-primary), 0.8);
}
.mgf-mode-toggle.mgf-changed {
  outline: 2px dashed rgba(var(--v-theme-primary), 0.75); outline-offset: -2px;
}
.mgf-lib-changed {
  outline: 2px dashed rgba(var(--v-theme-primary), 0.75); outline-offset: -2px;
}
.mgf-main { flex: 1; min-width: 0; padding: 18px 20px; }
.mgf-section, .mgf-foot-note { max-width: 920px; }
.mgf-dirty { font-size: 12px; color: rgb(var(--v-theme-warning)); }
.mgf-config-actions {
  padding: 12px 16px; border-top: 1px solid rgba(var(--v-theme-on-surface), 0.09);
  position: sticky; bottom: 0; z-index: 3;
  background: rgb(var(--v-theme-surface));
}
.mgf-section {
  border-radius: 12px; margin-bottom: 12px;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.07);
  background: rgba(var(--v-theme-on-surface), 0.02);
}
.mgf-section :deep([class~="v-card-text"]) { padding: 18px 20px; }
.mgf-section-title {
  font-size: 14px; font-weight: 600; line-height: 1.3; margin-bottom: 10px;
  text-align: left;
}
.mgf-section-title-inline { margin-bottom: 0; }
.mgf-sub-title {
  font-size: 14px; font-weight: 700; line-height: 1.3;
  margin: 18px 0 10px; text-align: left;
}
.mgf-field-hint {
  font-size: 12px; line-height: 1.55; text-align: left;
  color: rgba(var(--v-theme-on-surface), 0.62);
}
.mgf-section-note { margin-top: 10px; }

/* 开关行：标签横排靠左、开关靠右，标签不许被挤成竖排。
   宿主会改 selection-control 方向/收缩，全部显式钉死。 */
.mgf-switch-rows { display: flex; flex-direction: column; }
.mgf-switch-rows > * { padding: 2px 14px; }
.mgf-switch-rows > * + * {
  border-top: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
.mgf-switch-row-hint { padding: 0 0 8px; }
/* width:100% 只限开关行内，顶栏总开关保持自然宽（否则撑满整行把
   标题/图标挤到下一行，顶栏变三行） */
.mgf-switch-rows :deep([class~="v-switch"]),
.mgf-switch-field :deep([class~="v-switch"]) { width: 100%; min-width: 0; }
.mgf-switch-rows :deep([class~="v-selection-control"]),
.mgf-switch-field :deep([class~="v-selection-control"]) {
  display: flex !important; flex-direction: row-reverse !important;
  align-items: center; justify-content: space-between;
  width: 100%; min-height: 44px;
}
.mgf-switch-rows :deep([class~="v-selection-control__wrapper"]),
.mgf-switch-field :deep([class~="v-selection-control__wrapper"]) { flex: none; }
.mgf-switch-rows :deep([class~="v-switch"] [class~="v-label"]),
.mgf-switch-field :deep([class~="v-switch"] [class~="v-label"]) {
  flex: 1 1 auto; min-width: 0; width: auto;
  white-space: normal; word-break: keep-all; overflow-wrap: normal;
  font-size: 14px; line-height: 1.35; opacity: 1; text-align: left;
  padding-inline-end: 12px;
}

/* 输入框等宽列 + 说明对齐；标签/提示不许竖排 */
.mgf-field-grid { display: grid; gap: 14px 20px; margin-top: 16px; align-items: start; }
.mgf-cron-grid { grid-template-columns: 300px minmax(0, 1fr); }
.mgf-limit-grid { grid-template-columns: 200px 200px minmax(0, 1fr); }
.mgf-advanced-grid { grid-template-columns: 200px 200px; margin-top: 0; }
.mgf-download-grid { grid-template-columns: minmax(0, 1fr) minmax(0, 2fr); }
.mgf-num-field[class~="v-text-field"] { width: 200px; max-width: 100%; }
.mgf-cron-field { width: 300px; max-width: 100%; }
.mgf-switch-field .mgf-num-field { margin-top: 10px; }
.mgf-field-grid :deep([class~="v-text-field"]) { width: 100%; min-width: 0; }
.mgf-config :deep([class~="v-input__control"]),
.mgf-config :deep([class~="v-field"]) { width: 100%; min-width: 0; }
.mgf-config :deep([class~="v-text-field"] [class~="v-label"]) {
  white-space: nowrap; word-break: keep-all; max-width: 100%;
}
.mgf-config :deep([class~="v-field__input"]) { text-align: left; min-width: 0; }
.mgf-config :deep([class~="v-messages"]) { width: 100%; min-width: 0; }
.mgf-config :deep([class~="v-messages__message"]) {
  white-space: normal; word-break: normal; overflow-wrap: break-word;
  line-height: 1.5; text-align: left;
}
.mgf-switch-field { min-width: 0; padding-top: 2px; }
.mgf-switch-field .mgf-field-hint { margin-top: 2px; }
.mgf-field-note {
  font-size: 12px; line-height: 1.6; text-align: left; padding-top: 6px;
  color: rgba(var(--v-theme-on-surface), 0.62);
}

/* 三选一分段控件铺满容器、三等分；高度不许被宿主压扁重叠 */
.mgf-mode-toggle {
  display: flex; flex-direction: row; width: fit-content; max-width: 100%;
  height: auto !important; min-height: 40px; padding: 3px;
  border-radius: 11px; border: 1px solid rgba(var(--v-theme-on-surface), 0.07);
  background: rgba(var(--v-theme-on-surface), 0.02); overflow-x: auto;
  scrollbar-width: none;
}
.mgf-mode-toggle :deep([class~="v-btn"]) {
  flex: none; width: auto; min-width: 0;
  height: auto !important; min-height: 32px;
  white-space: nowrap; word-break: keep-all; line-height: 1.3;
  padding: 6px 14px; border: 0 !important; border-radius: 8px !important;
  font-size: 13px; letter-spacing: 0; text-transform: none;
}
.mgf-mode-toggle :deep([class~="v-btn--active"]) {
  background: rgba(var(--v-theme-on-surface), 0.06); font-weight: 600;
}
.mgf-mode-desc { margin: 10px 0 6px; }

/* 媒体库两列/多列卡片铺满 */
.mgf-lib-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(260px, 100%), 1fr));
  gap: 10px;
}
.mgf-lib-card {
  display: flex; align-items: center; gap: 6px; min-width: 0; cursor: pointer;
  padding: 8px 12px 8px 4px; border-radius: 12px;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.14);
  background: rgba(var(--v-theme-on-surface), 0.04);
}
.mgf-lib-selected {
  border-color: rgb(var(--v-theme-primary));
  background: rgba(var(--v-theme-primary), 0.10);
}
.mgf-lib-card :deep([class~="v-checkbox-btn"]) { flex: 0 0 auto; }
.mgf-lib-name {
  flex: 1; min-width: 0; font-size: 14px; text-align: left;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.mgf-foot-note {
  font-size: 12px; line-height: 1.6; padding: 2px 4px 6px;
  color: rgba(var(--v-theme-on-surface), 0.55);
}
.mgf-fold { margin-top: 8px; }
.mgf-fold summary {
  font-size: 12px; cursor: pointer; padding: 4px 0;
  color: rgba(var(--v-theme-on-surface), 0.62);
}
.mgf-fold .mgf-field-hint { padding: 2px 0 4px; }

/* 半屏降列 */
@media (max-width: 960px) {
  .mgf-limit-grid { grid-template-columns: 200px 200px; }
  .mgf-field-note { grid-column: 1 / -1; padding-top: 0; }
}
@container (max-width: 960px) {
  .mgf-limit-grid { grid-template-columns: 200px 200px; }
  .mgf-field-note { grid-column: 1 / -1; padding-top: 0; }
}
/* 手机/窄容器：全部单列，标签横排、开关靠右、输入满宽、
   三选一纵向三行不重叠 */
@media (max-width: 760px) {
  .mgf-layout { flex-direction: column; }
  .mgf-nav {
    width: 100%; flex: none; display: flex; overflow-x: auto;
    scrollbar-width: none; padding: 6px 10px; gap: 5px;
    mask-image: linear-gradient(to right, #000 calc(100% - 32px), transparent);
    -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 32px), transparent);
    border-right: 0;
    border-bottom: 1px solid rgba(var(--v-theme-on-surface), 0.07);
  }
  .mgf-nav-group { display: none; }
  .mgf-nav-item {
    flex: 0 0 auto; min-width: 96px; margin: 0; width: auto;
    justify-content: center;
  }
  .mgf-dot { margin-left: 2px; }
  .mgf-main { padding: 14px; }
  .mgf-config-heading { font-size: 16px; }
}
@media (max-width: 640px) {
  .mgf-config-actions { padding: 10px 12px; }
  .mgf-section :deep([class~="v-card-text"]) { padding: 14px; }
  .mgf-cron-grid, .mgf-download-grid,
  .mgf-limit-grid, .mgf-advanced-grid { grid-template-columns: minmax(0, 1fr); }
  .mgf-num-field[class~="v-text-field"], .mgf-cron-field { width: 100%; }
  .mgf-field-grid { gap: 12px; }
  .mgf-mode-toggle {
    width: 100%;
    mask-image: linear-gradient(to right, #000 calc(100% - 28px), transparent);
    -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 28px), transparent);
  }
}
@container (max-width: 760px) {
  .mgf-layout { flex-direction: column; }
  .mgf-nav {
    width: 100%; flex: none; display: flex; overflow-x: auto;
    scrollbar-width: none; padding: 6px 10px; gap: 5px;
    mask-image: linear-gradient(to right, #000 calc(100% - 32px), transparent);
    -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 32px), transparent);
    border-right: 0;
    border-bottom: 1px solid rgba(var(--v-theme-on-surface), 0.07);
  }
  .mgf-nav-group { display: none; }
  .mgf-nav-item {
    flex: 0 0 auto; min-width: 96px; margin: 0; width: auto;
    justify-content: center;
  }
  .mgf-dot { margin-left: 2px; }
  .mgf-main { padding: 14px; }
}
@container (max-width: 640px) {
  .mgf-config-actions { padding: 10px 12px; }
  .mgf-section :deep([class~="v-card-text"]) { padding: 14px; }
  .mgf-cron-grid, .mgf-download-grid,
  .mgf-limit-grid, .mgf-advanced-grid { grid-template-columns: minmax(0, 1fr); }
  .mgf-num-field[class~="v-text-field"], .mgf-cron-field { width: 100%; }
  .mgf-field-grid { gap: 12px; }
  .mgf-mode-toggle {
    width: 100%;
    mask-image: linear-gradient(to right, #000 calc(100% - 28px), transparent);
    -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 28px), transparent);
  }
}
</style>
