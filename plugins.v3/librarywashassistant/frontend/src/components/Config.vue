<template>
  <div class="lwa-config">
    <v-card variant="flat">
      <v-card-title class="d-flex align-center">
        媒体库洗版助手配置
        <v-spacer />
        <v-btn icon variant="text" @click="notifyClose">
          <v-icon>mdi-close</v-icon>
        </v-btn>
      </v-card-title>
      <v-card-text>
        <v-alert v-if="error" type="error" variant="tonal" class="mb-4">{{ error }}</v-alert>
        <v-alert v-else-if="loadError" type="warning" variant="tonal" class="mb-4">
          {{ loadError }}
        </v-alert>
        <v-alert v-else-if="cronError" type="warning" variant="tonal" class="mb-4">
          定时体检未生效：{{ cronError }}
        </v-alert>

        <div class="text-subtitle-1 font-weight-bold mb-2">基本设置</div>
        <v-row dense>
          <v-col cols="12" md="4">
            <v-switch v-model="config.enabled" label="启用插件" color="primary" inset hide-details />
          </v-col>
          <v-col cols="12" md="4">
            <v-switch v-model="config.notify" label="体检完成后通知" color="primary" inset hide-details />
          </v-col>
          <v-col cols="12" md="4" class="d-flex align-center">
            <span class="text-caption text-medium-emphasis">
              {{ serverHint }}
            </span>
          </v-col>
        </v-row>
        <v-row dense class="mt-1">
          <v-col cols="12" md="6">
            <v-select
              v-model="serverMode"
              :items="serverModeOptions"
              label="媒体服务器"
              variant="outlined"
              hint="默认自动采用 MoviePilot 已连接的服务器"
              persistent-hint
            />
          </v-col>
        </v-row>

        <div v-if="serverMode === 'manual'" class="mt-2">
          <div class="text-subtitle-2 font-weight-bold mb-2">手动连接服务器</div>
          <v-row dense>
            <v-col cols="12" md="6">
              <v-text-field
                v-model="config.server_host"
                label="服务器地址"
                variant="outlined"
                placeholder="http://192.168.1.10:8096"
                hint="Emby 或 Jellyfin 的访问地址，必填"
                persistent-hint
              />
            </v-col>
            <v-col cols="12" md="6">
              <v-text-field
                v-model="apikeyInput"
                label="API Key"
                variant="outlined"
                type="password"
                :hint="apikeySet ? '已设置，留空表示不改' : '未设置，手动连接时必填'"
                persistent-hint
              />
            </v-col>
            <v-col cols="12" md="6">
              <v-select
                v-model="manualServerType"
                :items="[{ title: 'Emby', value: 'emby' }, { title: 'Jellyfin', value: 'jellyfin' }]"
                label="服务器类型"
                variant="outlined"
              />
            </v-col>
            <v-col cols="12" md="6">
              <v-text-field
                v-model="config.server_username"
                label="用户名（可选）"
                variant="outlined"
                hint="取库用户名，一般留空"
                persistent-hint
              />
            </v-col>
          </v-row>
        </div>

        <div class="text-subtitle-1 font-weight-bold mt-4 mb-2">体检范围</div>
        <v-row dense>
          <v-col cols="12">
            <v-select
              v-model="config.libraries"
              :items="selectableLibraries"
              item-title="name"
              item-value="name"
              label="体检媒体库"
              variant="outlined"
              multiple
              chips
              closable-chips
              clearable
              hint="直接勾选要体检的媒体库，留空表示体检全部未排除的媒体库；已排除的库不会出现在这里"
              persistent-hint
            />
          </v-col>
        </v-row>

        <div class="text-subtitle-1 font-weight-bold mt-4 mb-2">规则对应</div>
        <div class="text-caption text-medium-emphasis mb-2">
          默认按文件路径与媒体库名自动对应规则组，只在例外时点选修改；清空即恢复自动。
        </div>
        <v-table density="compact" class="mt-1">
          <thead>
            <tr>
              <th>媒体库 / 子路径</th>
              <th>规则组</th>
              <th>自动对应</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in ruleRows" :key="row.key">
              <td>{{ row.label }}</td>
              <td style="min-width: 220px">
                <v-select
                  :model-value="config.library_rule_map[row.key] || ''"
                  :items="ruleGroupOptions"
                  variant="outlined"
                  density="compact"
                  hide-details
                  clearable
                  @update:model-value="value => setRuleMapping(row.key, value)"
                />
              </td>
              <td class="text-caption text-medium-emphasis">{{ row.auto ? `自动：${row.auto}` : '未匹配' }}</td>
            </tr>
          </tbody>
        </v-table>
        <v-alert v-if="!ruleRows.length" type="info" variant="tonal" density="compact" class="mt-2">
          未读取到媒体库，请先确认媒体服务器或点击「刷新库与规则组」。
        </v-alert>

        <div class="text-subtitle-1 font-weight-bold mt-4 mb-2">不洗版的库</div>
        <v-row dense>
          <v-col cols="12">
            <v-combobox
              v-model="config.libraries_exclude"
              :items="libraryOptions.map(item => item.name)"
              label="不洗版的媒体库"
              variant="outlined"
              multiple
              chips
              closable-chips
              hint="这些库不参与体检；也可输入未建库的名称（例如泡泡专享），按库名或路径排除"
              persistent-hint
            />
          </v-col>
        </v-row>

        <div class="text-subtitle-1 font-weight-bold mt-4 mb-2">定时体检</div>
        <v-row dense>
          <v-col cols="12" md="6">
            <v-select
              v-model="cronPreset"
              :items="cronPresetOptions"
              label="定时体检"
              variant="outlined"
              hint="预设或自定义 cron（分 时 日 月 周）"
              persistent-hint
            />
          </v-col>
          <v-col v-if="cronPreset === 'custom'" cols="12" md="6">
            <v-text-field
              v-model="cronCustom"
              label="自定义 Cron 表达式"
              variant="outlined"
              placeholder="0 3 * * *"
              :error="!!cronValidationError"
              :error-messages="cronValidationError || ''"
              hint="标准五段 cron，留空表示不定时体检"
              persistent-hint
            />
          </v-col>
        </v-row>

        <v-expansion-panels variant="accordion" class="mt-4">
          <v-expansion-panel>
            <v-expansion-panel-title>高级设置</v-expansion-panel-title>
            <v-expansion-panel-text>
              <div class="text-subtitle-2 font-weight-bold mt-2 mb-2">体检细节</div>
              <v-row dense>
                <v-col cols="12" md="6">
                  <v-text-field
                    v-model="config.specsub_keywords"
                    label="特效字幕关键词"
                    variant="outlined"
                    hint="逗号分隔，例如：特效,特效字幕"
                  />
                </v-col>
                <v-col cols="12" md="6">
                  <v-text-field
                    v-model.number="config.min_size_gb"
                    label="忽略小于该体积的文件（GB）"
                    variant="outlined"
                    type="number"
                    min="0"
                    hint="0 表示不限"
                  />
                </v-col>
                <v-col cols="12" md="6">
                  <v-text-field
                    v-model.number="config.max_candidates"
                    label="每个单元最多候选数"
                    variant="outlined"
                    type="number"
                    min="1"
                    max="50"
                  />
                </v-col>
              </v-row>

              <div class="text-subtitle-2 font-weight-bold mt-2 mb-2">下载</div>
              <v-row dense>
                <v-col cols="12" md="6">
                  <v-select
                    v-if="downloaders.length"
                    v-model="config.downloader"
                    :items="downloaderOptions"
                    label="指定下载器（可选）"
                    variant="outlined"
                    hint="留空使用站点或默认下载器"
                    persistent-hint
                    clearable
                  />
                  <v-text-field
                    v-else
                    v-model="config.downloader"
                    label="指定下载器（可选）"
                    variant="outlined"
                    hint="留空使用站点或默认下载器"
                    persistent-hint
                  />
                </v-col>
                <v-col cols="12" md="6">
                  <v-select
                    v-if="directories.length"
                    v-model="config.save_path"
                    :items="directoryOptions"
                    label="指定保存目录（可选）"
                    variant="outlined"
                    hint="留空由 MoviePilot 按目录配置决定下载与整理路径"
                    persistent-hint
                    clearable
                  />
                  <v-text-field
                    v-else
                    v-model="config.save_path"
                    label="指定保存目录（可选）"
                    variant="outlined"
                    hint="留空由 MoviePilot 按目录配置决定下载与整理路径"
                    persistent-hint
                  />
                </v-col>
              </v-row>
            </v-expansion-panel-text>
          </v-expansion-panel>
        </v-expansion-panels>

        <v-alert type="info" variant="tonal" class="mt-4" density="compact">
          插件只负责体检与提交候选，下载完成后由 MoviePilot 自动整理入库，覆盖策略沿用宿主目录配置。
        </v-alert>
      </v-card-text>
      <v-card-actions>
        <v-btn variant="text" @click="refreshAll" :loading="loading">刷新库与规则组</v-btn>
        <v-spacer />
        <v-btn color="primary" :loading="saving" :disabled="!canSave" @click="saveConfig">保存配置</v-btn>
      </v-card-actions>
    </v-card>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'

const props = defineProps({
  initialConfig: { type: Object, default: () => ({}) },
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: '' },
  sourcePluginId: { type: String, default: '' },
})

const emit = defineEmits(['save', 'close', 'switch'])

const loading = ref(false)
const saving = ref(false)
const error = ref('')
const loadError = ref('')
const cronError = ref('')
const libraries = ref([])
const servers = ref([])
const ruleGroups = ref([])
const ruleRows = ref([])
const downloaders = ref([])
const directories = ref([])
const apikeySet = ref(false)
const apikeyInput = ref('')
const manualServerType = ref('emby')
// 避免把接口回填的配置当成用户操作
let applyingRemote = false

/** 配置的唯一事实来源是后端 GET /config；这里只给渲染前的空态，不另设默认值表。 */
const config = reactive({
  enabled: false,
  notify: true,
  server_name: '',
  server_host: '',
  server_apikey: '',
  server_username: '',
  mediaserver: 'emby',
  libraries: [],
  libraries_exclude: [],
  library_rule_map: {},
  specsub_keywords: '',
  min_size_gb: 0,
  cron: '',
  max_candidates: 10,
  downloader: '',
  save_path: '',
  ...(props.initialConfig || {}),
})

/** 服务器选择模式：自动 / 已连接服务器 / 手动填写。 */
const serverMode = ref('auto')
const linkedServer = ref('')
const cronPreset = ref('none')
const cronCustom = ref('')

/** 把接口返回的统一信封拆成业务数据，兼容宿主直接返回数据的情况。 */
function unwrap(response) {
  if (response && typeof response === 'object' && 'success' in response && 'data' in response) {
    return response.data
  }
  return response
}

/** 把历史逗号分隔的媒体库配置还原成数组。 */
function normalizeLibraries(value) {
  if (Array.isArray(value)) {
    return value.filter(Boolean)
  }
  if (typeof value === 'string') {
    return value.split(/[,，;；\s]+/).filter(Boolean)
  }
  return []
}

/** 把自定义映射配置规范成「键 -> 规则组名」的对象，非法值返回空对象。 */
function normalizeRuleMap(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    return {}
  }
  const result = {}
  Object.entries(value).forEach(([key, group]) => {
    const cleanKey = String(key || '').trim()
    const cleanGroup = String(group || '').trim()
    if (cleanKey && cleanGroup) {
      result[cleanKey] = cleanGroup
    }
  })
  return result
}

/** 从已保存配置推导界面上的选择状态（服务器模式、范围、定时预设）。 */
function deriveModes() {
  const serverName = String(config.server_name || '').trim()
  const serverHost = String(config.server_host || '').trim()
  manualServerType.value = String(config.mediaserver || 'emby')
  if (serverName) {
    serverMode.value = `linked:${serverName}`
    linkedServer.value = serverName
  } else if (serverHost) {
    serverMode.value = 'manual'
  } else {
    serverMode.value = 'auto'
  }
  const cron = String(config.cron || '').trim()
  if (!cron) cronPreset.value = 'none'
  else if (cron === '0 3 * * *') cronPreset.value = 'daily'
  else if (cron === '0 3 * * 0') cronPreset.value = 'weekly'
  else {
    cronPreset.value = 'custom'
    cronCustom.value = cron
  }
}

const serverModeOptions = computed(() => {
  const options = [{ title: '自动采用（推荐）', value: 'auto' }]
  servers.value.forEach(name => {
    options.push({ title: `已连接：${name}`, value: `linked:${name}` })
  })
  options.push({ title: '手动填写连接参数', value: 'manual' })
  return options
})

const serverHint = computed(() => {
  if (serverMode.value.startsWith('linked:')) {
    return `已选择服务器：${serverMode.value.slice(7)}`
  }
  if (serverMode.value === 'manual') {
    const host = String(config.server_host || '').trim()
    return host ? `手动连接：${host}` : '手动连接：请填写服务器地址与 API Key'
  }
  if (servers.value.length === 1) return `已自动采用服务器：${servers.value[0]}`
  if (servers.value.length > 1) return `已连接 ${servers.value.length} 台服务器，自动采用仅支持一台，请选择一台`
  return '未检测到已连接的媒体服务器，请手动连接'
})

const ruleGroupOptions = computed(() => [
  { title: '（跟随自动）', value: '' },
  ...ruleGroups.value.map(name => ({ title: name, value: name })),
])

const libraryOptions = computed(() =>
  libraries.value.map(item => ({ name: item.name, id: item.id, collection_type: item.collection_type })),
)

/** 体检范围多选里不出现已排除的库。 */
const selectableLibraries = computed(() => {
  const excluded = new Set(config.libraries_exclude || [])
  return libraryOptions.value.filter(item => !excluded.has(item.name))
})

const downloaderOptions = computed(() => [
  { title: '（默认）', value: '' },
  ...downloaders.value.map(name => ({ title: name, value: name })),
])

const directoryOptions = computed(() => [
  { title: '（按目录配置自动决定）', value: '' },
  ...directories.value.map(name => ({ title: name, value: name })),
])

const cronPresetOptions = [
  { title: '不定时体检', value: 'none' },
  { title: '每天凌晨 3 点', value: 'daily' },
  { title: '每周日凌晨 3 点', value: 'weekly' },
  { title: '自定义', value: 'custom' },
]

/** 校验五段 cron，与后端 _validate_cron 的规则一致。 */
function validateCron(text) {
  const value = String(text || '').trim()
  if (!value) return ''
  const parts = value.split(/\s+/)
  if (parts.length !== 5) return '定时表达式必须是五段（分 时 日 月 周），例如 0 3 * * *'
  const pattern = /^(\*|(\d+)(-\d+)?(,\d+(-\d+)?)*)(\/\d+)?$/
  const ranges = [[0, 59], [0, 23], [1, 31], [1, 12], [0, 7]]
  for (let index = 0; index < parts.length; index++) {
    for (const token of parts[index].split(',')) {
      if (!pattern.test(token)) return `第 ${index + 1} 段「${token}」格式不正确`
      const base = token.split('/')[0]
      if (base === '*') continue
      const [low, high] = ranges[index]
      for (const piece of base.split('-')) {
        const number = Number(piece)
        if (!Number.isInteger(number) || number < low || number > high) {
          return `第 ${index + 1} 段「${token}」超出范围 ${low}-${high}`
        }
      }
    }
  }
  return ''
}

const cronValidationError = computed(() => {
  if (cronPreset.value !== 'custom') return ''
  return validateCron(cronCustom.value)
})

const canSave = computed(() => {
  if (config.min_size_gb < 0) return false
  if (cronValidationError.value) return false
  const max = Number(config.max_candidates)
  if (!Number.isInteger(max) || max < 1 || max > 50) return false
  if (serverMode.value === 'manual') {
    if (!String(config.server_host || '').trim()) return false
    if (!apikeySet.value && !String(apikeyInput.value || '').trim()) return false
  }
  return true
})

/** 读取媒体库、已连接服务器、规则组、下载器与目录等元数据。 */
async function loadMeta() {
  loading.value = true
  loadError.value = ''
  try {
    const data = unwrap(await props.api.get(`plugin/${props.pluginId}/config`)) || {}
    libraries.value = Array.isArray(data.libraries) ? data.libraries : []
    servers.value = Array.isArray(data.servers) ? data.servers : []
    ruleGroups.value = Array.isArray(data.rule_groups) ? data.rule_groups : []
    ruleRows.value = Array.isArray(data.rule_rows) ? data.rule_rows : []
    downloaders.value = Array.isArray(data.downloaders) ? data.downloaders : []
    directories.value = Array.isArray(data.directories) ? data.directories : []
    cronError.value = data.cron_error || ''
    apikeySet.value = !!data.server_apikey_set
    if (data.error) {
      loadError.value = `媒体库读取失败：${data.error}`
    }
    if (data.config) {
      const incoming = data.config
      applyingRemote = true
      Object.keys(config).forEach(key => {
        if (incoming[key] !== undefined && incoming[key] !== null) {
          if (key === 'libraries' || key === 'libraries_exclude') {
            config[key] = normalizeLibraries(incoming[key])
          } else if (key === 'library_rule_map') {
            config[key] = normalizeRuleMap(incoming[key])
          } else if (key === 'server_apikey') {
            // API Key 不回传明文，留空表示不改
            config[key] = ''
          } else {
            config[key] = incoming[key]
          }
        }
      })
      deriveModes()
      applyingRemote = false
    }
  } catch (err) {
    loadError.value = err?.message || String(err)
  } finally {
    loading.value = false
  }
}

/** 按当前表单值预览媒体库；不写入配置，只在服务器选择变化或手动刷新时调用。 */
async function loadLibraries() {
  const serverName = serverMode.value.startsWith('linked:') ? serverMode.value.slice(7) : ''
  const serverHost = serverMode.value === 'manual' ? String(config.server_host || '').trim() : ''
  if (!serverName && !serverHost) {
    return
  }
  loading.value = true
  loadError.value = ''
  try {
    const data = unwrap(await props.api.post(`plugin/${props.pluginId}/libraries`, {
      server_name: serverName,
      mediaserver: manualServerType.value,
      server_host: serverHost,
      server_apikey: serverMode.value === 'manual' ? apikeyInput.value : '',
      server_username: '',
    })) || {}
    libraries.value = Array.isArray(data.libraries) ? data.libraries : []
    if (data.error) {
      loadError.value = `媒体库读取失败：${data.error}`
    }
  } catch (err) {
    loadError.value = err?.message || String(err)
  } finally {
    loading.value = false
  }
}

/** 刷新按钮：先刷新服务器与规则组，再按当前选择刷新媒体库。 */
async function refreshAll() {
  await loadMeta()
  await loadLibraries()
}

/** 自定义映射表里写一行：选空表示删除该行，跟随自动对应。 */
function setRuleMapping(key, value) {
  const next = { ...(config.library_rule_map || {}) }
  if (value) {
    next[key] = value
  } else {
    delete next[key]
  }
  config.library_rule_map = next
}

/** 仅保存新版白名单字段；API Key 只在用户输入了新值时才带上。 */
function saveConfig() {
  error.value = ''
  if (config.min_size_gb < 0) {
    error.value = '忽略体积不能为负数'
    return
  }
  if (cronValidationError.value) {
    error.value = cronValidationError.value
    return
  }
  const max = Number(config.max_candidates)
  if (!Number.isInteger(max) || max < 1 || max > 50) {
    error.value = '每个单元最多候选数需在 1-50 之间'
    return
  }
  if (serverMode.value === 'manual') {
    if (!String(config.server_host || '').trim()) {
      error.value = '手动连接请填写服务器地址'
      return
    }
    if (!apikeySet.value && !String(apikeyInput.value || '').trim()) {
      error.value = '手动连接请填写 API Key'
      return
    }
  }
  let cron = ''
  if (cronPreset.value === 'daily') cron = '0 3 * * *'
  else if (cronPreset.value === 'weekly') cron = '0 3 * * 0'
  else if (cronPreset.value === 'custom') cron = String(cronCustom.value || '').trim()
  const payload = {
    enabled: !!config.enabled,
    notify: !!config.notify,
    server_name: serverMode.value.startsWith('linked:') ? serverMode.value.slice(7) : '',
    server_host: serverMode.value === 'manual' ? String(config.server_host || '').trim() : '',
    server_apikey: serverMode.value === 'manual' ? apikeyInput.value : '',
    server_username: String(config.server_username || ''),
    mediaserver: manualServerType.value,
    libraries: [...(config.libraries || [])],
    libraries_exclude: [...(config.libraries_exclude || [])],
    library_rule_map: { ...(config.library_rule_map || {}) },
    specsub_keywords: String(config.specsub_keywords || ''),
    min_size_gb: Number(config.min_size_gb) || 0,
    cron,
    max_candidates: max,
    downloader: String(config.downloader || ''),
    save_path: String(config.save_path || ''),
  }
  saving.value = true
  emit('save', payload)
  setTimeout(() => {
    saving.value = false
  }, 800)
}

/** 通知宿主关闭配置页。 */
function notifyClose() {
  emit('close')
}

watch(serverMode, () => {
  if (applyingRemote) return
  if (serverMode.value.startsWith('linked:')) {
    linkedServer.value = serverMode.value.slice(7)
    loadLibraries()
  } else if (serverMode.value === 'manual') {
    if (String(config.server_host || '').trim()) loadLibraries()
  }
})

onMounted(() => {
  deriveModes()
  loadMeta()
})
</script>
