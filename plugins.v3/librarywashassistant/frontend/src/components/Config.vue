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

        <div class="text-subtitle-1 font-weight-bold mb-2">基本设置</div>
        <v-row dense>
          <v-col cols="12" md="4">
            <v-switch v-model="config.enabled" label="启用插件" color="primary" inset hide-details />
          </v-col>
          <v-col cols="12" md="4">
            <v-switch v-model="config.notify" label="体检完成后通知" color="primary" inset hide-details />
          </v-col>
          <v-col cols="12" md="4">
            <v-switch v-model="config.onlyonce" label="保存后立即体检一次" color="primary" inset hide-details />
          </v-col>
        </v-row>

        <div class="text-subtitle-1 font-weight-bold mt-4 mb-2">媒体服务器</div>
        <v-row dense>
          <v-col cols="12" md="6">
            <v-select
              v-model="config.server_name"
              :items="serverOptions"
              label="使用已连接的媒体服务器"
              variant="outlined"
              hint="选择 MoviePilot 已连接的服务器可免填地址与密钥"
              persistent-hint
            />
          </v-col>
          <v-col cols="12" md="3">
            <v-select
              v-model="config.mediaserver"
              :items="[{ title: 'Emby', value: 'emby' }, { title: 'Jellyfin', value: 'jellyfin' }]"
              label="服务器类型"
              variant="outlined"
              hint="手动连接时生效"
              persistent-hint
            />
          </v-col>
          <v-col cols="12" md="3">
            <v-text-field
              v-model="config.server_username"
              label="取库用户名"
              variant="outlined"
              hint="留空取第一个用户"
              persistent-hint
            />
          </v-col>
        </v-row>
        <v-expansion-panels v-if="!config.server_name" variant="accordion" class="mt-2">
          <v-expansion-panel>
            <v-expansion-panel-title>手动连接参数（未选择已连接服务器时必填）</v-expansion-panel-title>
            <v-expansion-panel-text>
              <v-row dense>
                <v-col cols="12" md="6">
                  <v-text-field
                    v-model="config.server_host"
                    label="服务器地址"
                    variant="outlined"
                    placeholder="http://192.168.1.10:8096"
                  />
                </v-col>
                <v-col cols="12" md="6">
                  <v-text-field
                    v-model="config.server_apikey"
                    label="API Key"
                    variant="outlined"
                    type="password"
                  />
                </v-col>
              </v-row>
            </v-expansion-panel-text>
          </v-expansion-panel>
        </v-expansion-panels>

        <div class="text-subtitle-1 font-weight-bold mt-4 mb-2">体检范围</div>
        <v-row dense>
          <v-col cols="12" md="6">
            <v-select
              v-model="config.libraries"
              :items="libraryOptions"
              item-title="name"
              item-value="name"
              label="媒体库（可多选）"
              variant="outlined"
              multiple
              chips
              closable-chips
              hint="留空时体检全部未排除的媒体库（按条目类型过滤）"
              persistent-hint
            />
          </v-col>
          <v-col cols="12" md="3">
            <v-select
              v-model="config.item_types"
              :items="[
                { title: '电影', value: 'Movie' },
                { title: '剧集', value: 'Series' },
                { title: '电影和剧集', value: 'Movie,Series' },
              ]"
              label="条目类型"
              variant="outlined"
            />
          </v-col>
          <v-col cols="12" md="3">
            <v-select
              v-model="config.rule_group"
              :items="ruleGroups"
              label="兜底规则组"
              variant="outlined"
              hint="未匹配到专属规则组时使用；留空则用第一个可用规则组"
              persistent-hint
            />
          </v-col>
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
        </v-row>

        <div class="text-subtitle-1 font-weight-bold mt-4 mb-2">规则对应</div>
        <v-row dense>
          <v-col cols="12">
            <v-radio-group v-model="config.rule_mapping_mode" inline hide-details>
              <v-radio value="auto" label="默认自动：按文件路径类别与媒体库名自动对应规则组" />
              <v-radio value="custom" label="页面自定义：下面逐库选择规则组" />
            </v-radio-group>
          </v-col>
        </v-row>
        <v-table v-if="config.rule_mapping_mode === 'custom'" density="compact" class="mt-2">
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
              <td class="text-caption text-medium-emphasis">{{ row.auto || '未匹配' }}</td>
            </tr>
          </tbody>
        </v-table>
        <v-alert
          v-if="config.rule_mapping_mode === 'custom' && !ruleRows.length"
          type="info"
          variant="tonal"
          density="compact"
          class="mt-2"
        >
          未读取到媒体库，请先选择媒体服务器或点击「刷新库与规则组」。
        </v-alert>

        <div class="text-subtitle-1 font-weight-bold mt-4 mb-2">排除媒体库</div>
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
          <v-col cols="12" md="8">
            <v-text-field
              v-model="config.cron"
              label="体检 Cron 表达式"
              variant="outlined"
              placeholder="0 3 * * *"
              hint="标准五段 cron（分 时 日 月 周），留空表示不定时体检；保存后按宿主调度执行"
              persistent-hint
            />
          </v-col>
          <v-col cols="12" md="4" class="d-flex align-center">
            <v-chip v-if="config.cron" color="primary" variant="tonal" size="small">
              已设置：{{ config.cron }}
            </v-chip>
            <v-chip v-else color="grey" variant="tonal" size="small">未启用定时体检</v-chip>
          </v-col>
        </v-row>

        <div class="text-subtitle-1 font-weight-bold mt-4 mb-2">洗版提交</div>
        <v-row dense>
          <v-col cols="12">
            <v-radio-group v-model="config.submit_mode" inline hide-details>
              <v-radio value="confirm" label="确认后直接提交（可勾选多个，一次确认批量提交）" />
              <v-radio value="manual" label="只出候选，由我手动挑选并逐个提交" />
            </v-radio-group>
          </v-col>
          <v-col cols="12" md="3">
            <v-text-field
              v-model.number="config.max_candidates"
              label="每个条目最多候选数"
              variant="outlined"
              type="number"
              min="1"
              max="50"
            />
          </v-col>
          <v-col cols="12" md="3">
            <v-text-field
              v-model="config.downloader"
              label="指定下载器（可选）"
              variant="outlined"
              hint="留空使用站点或默认下载器"
              persistent-hint
            />
          </v-col>
          <v-col cols="12" md="6">
            <v-text-field
              v-model="config.save_path"
              label="指定保存目录（可选）"
              variant="outlined"
              hint="留空由 MoviePilot 按目录配置决定下载与整理路径"
              persistent-hint
            />
          </v-col>
        </v-row>

        <v-alert type="info" variant="tonal" class="mt-4" density="compact">
          插件只负责体检与提交候选，下载完成后由 MoviePilot 自动整理入库，覆盖策略沿用宿主目录配置。
        </v-alert>
      </v-card-text>
      <v-card-actions>
        <v-btn variant="text" @click="refreshAll" :loading="loading">刷新库与规则组</v-btn>
        <v-spacer />
        <v-btn color="primary" :loading="saving" @click="saveConfig">保存配置</v-btn>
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
const libraries = ref([])
const servers = ref([])
const ruleGroups = ref([])
const ruleRows = ref([])
// 避免把接口回填的配置当成用户操作，重复触发媒体库预览
let applyingRemote = false
let libraryTimer = null

const DEFAULTS = {
  enabled: false,
  notify: true,
  onlyonce: false,
  server_name: '',
  mediaserver: 'emby',
  server_host: '',
  server_apikey: '',
  server_username: '',
  libraries: [],
  libraries_exclude: ['少儿动画', 'SGNB特效', 'beAst兽', 'FRDS电影', '泡泡专享'],
  item_types: 'Movie,Series',
  rule_group: '',
  rule_mapping_mode: 'auto',
  library_rule_map: {},
  specsub_keywords: '特效',
  min_size_gb: 0,
  cron: '',
  submit_mode: 'confirm',
  max_candidates: 10,
  downloader: '',
  save_path: '',
}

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

const config = reactive({
  ...DEFAULTS,
  ...props.initialConfig,
  libraries: normalizeLibraries(props.initialConfig?.libraries),
  libraries_exclude: normalizeLibraries(props.initialConfig?.libraries_exclude),
  library_rule_map: normalizeRuleMap(props.initialConfig?.library_rule_map),
})

const serverOptions = computed(() => [
  { title: '（手动填写连接参数）', value: '' },
  ...servers.value.map(name => ({ title: name, value: name })),
])

const ruleGroupOptions = computed(() => [
  { title: '（跟随自动）', value: '' },
  ...ruleGroups.value.map(name => ({ title: name, value: name })),
])

const libraryOptions = computed(() =>
  libraries.value.map(item => ({ name: item.name, id: item.id, collection_type: item.collection_type })),
)

/** 读取媒体库、已连接服务器与规则组元数据。 */
async function loadMeta() {
  loading.value = true
  loadError.value = ''
  try {
    const data = unwrap(await props.api.get(`plugin/${props.pluginId}/config`)) || {}
    libraries.value = Array.isArray(data.libraries) ? data.libraries : []
    servers.value = Array.isArray(data.servers) ? data.servers : []
    ruleGroups.value = Array.isArray(data.rule_groups) ? data.rule_groups : []
    ruleRows.value = Array.isArray(data.rule_rows) ? data.rule_rows : []
    if (data.error) {
      loadError.value = `媒体库读取失败：${data.error}`
    }
    if (data.config) {
      const incoming = data.config
      applyingRemote = true
      Object.keys(DEFAULTS).forEach(key => {
        if (incoming[key] !== undefined && incoming[key] !== null) {
          if (key === 'libraries' || key === 'libraries_exclude') {
            config[key] = normalizeLibraries(incoming[key])
          } else if (key === 'library_rule_map') {
            config[key] = normalizeRuleMap(incoming[key])
          } else {
            config[key] = incoming[key]
          }
        }
      })
      applyingRemote = false
    }
  } catch (err) {
    loadError.value = err?.message || String(err)
  } finally {
    loading.value = false
  }
}

/** 按当前表单值预览媒体库；不写入配置，切换服务器后即可看到选项。 */
async function loadLibraries() {
  const serverName = String(config.server_name || '').trim()
  const serverHost = String(config.server_host || '').trim()
  if (!serverName && !serverHost) {
    return
  }
  loading.value = true
  loadError.value = ''
  try {
    const data = unwrap(await props.api.post(`plugin/${props.pluginId}/libraries`, {
      server_name: serverName,
      mediaserver: config.mediaserver,
      server_host: config.server_host,
      server_apikey: config.server_apikey,
      server_username: config.server_username,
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

/** 合并短时间内的多次输入，避免手动填写地址时频繁请求。 */
function scheduleLoadLibraries() {
  if (libraryTimer) {
    clearTimeout(libraryTimer)
  }
  libraryTimer = setTimeout(() => {
    const hasSelection = String(config.server_name || '').trim() || String(config.server_host || '').trim()
    // 切回“手动填写”且地址为空时，回到已保存配置的媒体库结果
    if (hasSelection) {
      loadLibraries()
    } else {
      loadMeta()
    }
  }, 350)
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

/** 提交配置给宿主保存，宿主会重新加载插件服务。 */
function saveConfig() {
  error.value = ''
  if (config.min_size_gb < 0) {
    error.value = '忽略体积不能为负数'
    return
  }
  if (config.libraries && !Array.isArray(config.libraries)) {
    config.libraries = normalizeLibraries(config.libraries)
  }
  if (config.libraries_exclude && !Array.isArray(config.libraries_exclude)) {
    config.libraries_exclude = normalizeLibraries(config.libraries_exclude)
  }
  saving.value = true
  emit('save', {
    ...config,
    libraries: [...config.libraries],
    libraries_exclude: [...(config.libraries_exclude || [])],
    library_rule_map: { ...(config.library_rule_map || {}) },
  })
  setTimeout(() => {
    saving.value = false
  }, 800)
}

/** 通知宿主关闭配置页。 */
function notifyClose() {
  emit('close')
}

watch(
  () => [config.server_name, config.mediaserver, config.server_host, config.server_username],
  () => {
    if (applyingRemote) {
      return
    }
    scheduleLoadLibraries()
  },
)

onMounted(loadMeta)
</script>
