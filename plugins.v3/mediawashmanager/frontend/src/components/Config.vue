<template>
  <div class="mwm-config">
    <v-card variant="flat">
      <v-card-title class="d-flex align-center">
        洗版管理配置
        <v-spacer />
        <v-btn icon variant="text" @click="emit('close')"><v-icon>mdi-close</v-icon></v-btn>
      </v-card-title>
      <v-card-text>
        <v-alert v-if="error" type="error" variant="tonal" class="mb-4">{{ error }}</v-alert>

        <v-card variant="tonal" class="mb-4">
          <v-card-text>
            <div class="text-subtitle-1 font-weight-bold mb-3">基本设置</div>
            <v-row dense>
              <v-col cols="6" md="3">
                <v-switch v-model="config.enabled" label="启用插件" color="primary" inset hide-details />
              </v-col>
              <v-col cols="6" md="3">
                <v-switch v-model="config.notify" label="扫描/洗版通知" color="primary" inset hide-details />
              </v-col>
              <v-col cols="6" md="3">
                <v-switch v-model="config.onlyonce" label="保存后立即扫描" color="primary" inset hide-details />
              </v-col>
            </v-row>
            <v-row dense class="mt-2">
              <v-col cols="12" md="6">
                <v-text-field v-model="config.scan_cron" label="定时扫描" variant="outlined" density="compact"
                  placeholder="0 3 * * *" hint="标准五段 cron，留空不定时" persistent-hint />
              </v-col>
              <v-col cols="12" md="6">
                <v-text-field v-model="config.wash_cron" label="定时自动洗版" variant="outlined" density="compact"
                  placeholder="0 4 * * *" hint="到点自动一键洗版，留空不定时" persistent-hint />
              </v-col>
            </v-row>
          </v-card-text>
        </v-card>

        <v-card variant="tonal" class="mb-4">
          <v-card-text>
            <div class="text-subtitle-1 font-weight-bold mb-1">扫描媒体库</div>
            <div class="text-caption text-medium-emphasis mb-3">不勾选表示扫描全部电影与电视剧库</div>
            <div v-if="!libraries.length" class="text-medium-emphasis">
              未读取到媒体库，请确认 Emby 已在 MoviePilot 中连接。
            </div>
            <div v-for="lib in libraries" :key="lib.id" class="d-flex align-center ga-2 py-1">
              <v-checkbox-btn v-model="config.libraries" :value="lib.name" density="compact" hide-details />
              <div>{{ lib.name }} <span class="text-caption text-medium-emphasis">{{ lib.type }}</span></div>
            </div>
          </v-card-text>
        </v-card>

        <v-card variant="tonal" class="mb-4">
          <v-card-text>
            <div class="text-subtitle-1 font-weight-bold mb-3">全局画质要求（低于要求判定为待洗版）</div>
            <v-row dense>
              <v-col cols="12" md="4">
                <v-select v-model="config.min_resolution" :items="resolutionOptions"
                  label="最低分辨率" variant="outlined" density="compact" />
              </v-col>
              <v-col cols="12" md="4">
                <v-select v-model="config.require_codec" :items="codecOptions"
                  label="要求编码" variant="outlined" density="compact" />
              </v-col>
              <v-col cols="12" md="4">
                <v-text-field v-model.number="config.min_bitrate_mbps" label="最低码率 Mbps（0 不限）"
                  type="number" min="0" variant="outlined" density="compact" />
              </v-col>
              <v-col cols="12" md="4">
                <v-text-field v-model.number="config.min_channels" label="最低声道数（0 不限，5.1=6）"
                  type="number" min="0" variant="outlined" density="compact" />
              </v-col>
              <v-col cols="6" md="4">
                <v-switch v-model="config.require_hdr" label="要求 HDR/杜比视界" color="primary" inset hide-details />
              </v-col>
              <v-col cols="6" md="4">
                <v-switch v-model="config.require_cnsub" label="要求中文字幕" color="primary" inset hide-details />
              </v-col>
              <v-col cols="12" md="4">
                <v-text-field v-model.number="config.max_movie_size_gb" label="电影体积上限 GB（0 不限）"
                  type="number" min="0" variant="outlined" density="compact"
                  hint="超限标不达标，候选超限自动过滤" persistent-hint />
              </v-col>
              <v-col cols="12" md="4">
                <v-text-field v-model.number="config.max_episode_size_gb" label="单集体积上限 GB（0 不限）"
                  type="number" min="0" variant="outlined" density="compact"
                  hint="整季包按集数折算单集体积" persistent-hint />
              </v-col>
              <v-col cols="12" md="4">
                <v-text-field v-model.number="config.min_audio_tracks" label="最低音轨数（0 不查）"
                  type="number" min="0" variant="outlined" density="compact" />
              </v-col>
              <v-col cols="6" md="4">
                <v-switch v-model="config.require_subtitle" label="无字幕轨视为不达标"
                  color="primary" inset hide-details />
              </v-col>
            </v-row>
          </v-card-text>
        </v-card>

        <v-card variant="tonal" class="mb-4">
          <v-card-text>
            <div class="d-flex align-center mb-1">
              <div class="text-subtitle-1 font-weight-bold">二级分类规则</div>
              <v-spacer />
              <v-btn size="small" variant="tonal" prepend-icon="mdi-plus"
                :disabled="!unusedLibraries.length" @click="addRule">添加分类规则</v-btn>
            </div>
            <div class="text-caption text-medium-emphasis mb-3">
              按媒体库（二级分类）单独套规则，整套覆盖上面的全局要求，不继承全局：
              数值填 0、编码选「不限」、开关关闭都表示该项不要求；未添加规则的库用全局要求。
              关闭「参与洗版」的库整库跳过扫描判定。改规则后下次扫描全量重检。
            </div>
            <div v-if="!config.category_rules.length" class="text-medium-emphasis">
              暂无分类规则，全部媒体库按全局要求判定。
            </div>
            <v-card v-for="(rule, idx) in config.category_rules" :key="idx"
              variant="outlined" class="mb-3">
              <v-card-text>
                <v-row dense class="align-center">
                  <v-col cols="12" md="4">
                    <v-select v-model="rule.library" :items="ruleLibraryOptions(rule)"
                      label="媒体库（二级分类）" variant="outlined" density="compact" hide-details />
                  </v-col>
                  <v-col cols="6" md="3">
                    <v-switch v-model="rule.wash_enabled" label="参与洗版" color="primary" inset hide-details />
                  </v-col>
                  <v-col cols="6" md="5" class="d-flex justify-end">
                    <v-btn size="small" variant="text" color="error" prepend-icon="mdi-delete"
                      @click="config.category_rules.splice(idx, 1)">删除规则</v-btn>
                  </v-col>
                </v-row>
                <v-row dense class="mt-1">
                  <v-col cols="12" md="3">
                    <v-select v-model="rule.min_resolution" :items="resolutionOptions"
                      label="最低分辨率" variant="outlined" density="compact" hide-details
                      :disabled="!rule.wash_enabled" />
                  </v-col>
                  <v-col cols="12" md="3">
                    <v-select v-model="rule.require_codec" :items="codecOptions"
                      label="要求编码" variant="outlined" density="compact" hide-details
                      :disabled="!rule.wash_enabled" />
                  </v-col>
                  <v-col cols="6" md="3">
                    <v-text-field v-model.number="rule.min_bitrate_mbps" label="最低码率 Mbps（0 不限）"
                      type="number" min="0" variant="outlined" density="compact" hide-details
                      :disabled="!rule.wash_enabled" />
                  </v-col>
                  <v-col cols="6" md="3">
                    <v-text-field v-model.number="rule.min_channels" label="最低声道数（0 不限）"
                      type="number" min="0" variant="outlined" density="compact" hide-details
                      :disabled="!rule.wash_enabled" />
                  </v-col>
                  <v-col cols="6" md="3">
                    <v-switch v-model="rule.require_hdr" label="要求 HDR/杜比视界"
                      color="primary" inset hide-details :disabled="!rule.wash_enabled" />
                  </v-col>
                  <v-col cols="6" md="3">
                    <v-switch v-model="rule.require_cnsub" label="要求中文字幕"
                      color="primary" inset hide-details :disabled="!rule.wash_enabled" />
                  </v-col>
                </v-row>
              </v-card-text>
            </v-card>
          </v-card-text>
        </v-card>

        <v-card variant="tonal" class="mb-4">
          <v-card-text>
            <div class="text-subtitle-1 font-weight-bold mb-3">洗版执行</div>
            <v-row dense>
              <v-col cols="12" md="4">
                <v-text-field v-model.number="config.batch_wash_limit" label="单次批量洗版上限（项）"
                  type="number" min="1" max="200" variant="outlined" density="compact"
                  hint="勾选/一键洗版单次最多提交项数，超出留待下次" persistent-hint />
              </v-col>
              <v-col cols="12" md="4">
                <v-text-field v-model.number="config.auto_wash_limit" label="定时自动洗版上限（项/轮）"
                  type="number" min="1" max="200" variant="outlined" density="compact"
                  hint="定时洗版每轮最多提交项数" persistent-hint />
              </v-col>
              <v-col cols="12" md="4">
                <v-text-field v-model.number="config.retry_window_days" label="提交后冷却窗口（天）"
                  type="number" min="0" max="90" variant="outlined" density="compact"
                  hint="窗口内不重复提交，过期可重试；0 不设窗口" persistent-hint />
              </v-col>
              <v-col cols="12" md="4">
                <v-text-field v-model.number="config.season_cap" label="单季自动处理上限（集）"
                  type="number" min="0" variant="outlined" density="compact"
                  hint="超过上限的季跳过自动洗版，0 不限" persistent-hint />
              </v-col>
              <v-col cols="12" md="8">
                <v-switch v-model="config.whole_season_wash" color="primary" inset hide-details
                  label="完结剧整季洗版（已完结剧优先整季包、不按集过滤）" />
                <div class="text-caption text-medium-emphasis">
                  默认关。开启后仅对 Emby 标记已完结的剧生效，仍受批量/单季上限与更优版本条件约束。
                </div>
              </v-col>
              <v-col cols="12" md="4">
                <v-text-field v-model.number="config.max_candidates" label="候选显示数量"
                  type="number" min="1" max="50" variant="outlined" density="compact" />
              </v-col>
              <v-col cols="12" md="4">
                <v-text-field v-model="config.downloader" label="下载器（留空默认）"
                  variant="outlined" density="compact" />
              </v-col>
              <v-col cols="12" md="8">
                <v-text-field v-model="config.save_path" label="保存路径（留空默认）"
                  variant="outlined" density="compact" />
              </v-col>
            </v-row>
          </v-card-text>
        </v-card>

        <v-alert type="info" variant="tonal" density="compact">
          洗版只把更优版本提交给 MoviePilot 下载整理，插件本身不删除任何媒体文件。
        </v-alert>
      </v-card-text>
      <v-card-actions>
        <v-btn variant="text" :loading="loading" @click="loadOptions">刷新媒体库</v-btn>
        <v-spacer />
        <v-btn color="primary" :loading="saving" @click="saveConfig">保存配置</v-btn>
      </v-card-actions>
    </v-card>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'

const props = defineProps({
  initialConfig: { type: Object, default: () => ({}) },
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: 'MediaWashManager' },
  sourcePluginId: { type: String, default: '' },
})
const emit = defineEmits(['save', 'close', 'switch'])

const loading = ref(false)
const saving = ref(false)
const error = ref('')
const libraries = ref([])
const resolutionOptions = [
  { title: '不限', value: 0 },
  { title: '720p', value: 720 },
  { title: '1080p', value: 1080 },
  { title: '2160p (4K)', value: 2160 },
]
const codecOptions = [
  { title: '不限', value: '' },
  { title: 'H265 / HEVC', value: 'h265' },
  { title: 'AV1', value: 'av1' },
  { title: 'H264 / AVC', value: 'h264' },
]

const config = reactive({
  enabled: false,
  notify: true,
  onlyonce: false,
  libraries: [],
  min_resolution: 1080,
  require_codec: '',
  min_bitrate_mbps: 0,
  require_hdr: false,
  require_cnsub: false,
  min_channels: 0,
  max_movie_size_gb: 0,
  max_episode_size_gb: 0,
  min_audio_tracks: 0,
  require_subtitle: false,
  season_cap: 50,
  batch_wash_limit: 20,
  auto_wash_limit: 20,
  retry_window_days: 7,
  whole_season_wash: false,
  scan_cron: '',
  wash_cron: '',
  max_candidates: 20,
  downloader: '',
  save_path: '',
  category_rules: [],
  ...(props.initialConfig || {}),
})
config.category_rules = normalizeRules(config.category_rules)

function normalizeRules(rules) {
  if (!Array.isArray(rules)) return []
  return rules.filter(rule => rule && typeof rule === 'object').map(rule => ({
    library: String(rule.library || ''),
    wash_enabled: rule.wash_enabled !== false,
    min_resolution: Number(rule.min_resolution) || 0,
    require_codec: String(rule.require_codec || ''),
    min_bitrate_mbps: Number(rule.min_bitrate_mbps) || 0,
    require_hdr: !!rule.require_hdr,
    require_cnsub: !!rule.require_cnsub,
    min_channels: Number(rule.min_channels) || 0,
  }))
}

const unusedLibraries = computed(() => {
  const used = new Set(config.category_rules.map(rule => rule.library))
  return libraries.value.map(lib => lib.name).filter(name => !used.has(name))
})

function ruleLibraryOptions(rule) {
  // 本行已选库始终可选，其余只列未被其他规则占用的库，避免同库两条规则
  const names = new Set([rule.library, ...unusedLibraries.value].filter(Boolean))
  return [...names]
}

function addRule() {
  const library = unusedLibraries.value[0]
  if (!library) return
  config.category_rules.push({
    library,
    wash_enabled: true,
    min_resolution: Number(config.min_resolution) || 0,
    require_codec: String(config.require_codec || ''),
    min_bitrate_mbps: Number(config.min_bitrate_mbps) || 0,
    require_hdr: !!config.require_hdr,
    require_cnsub: !!config.require_cnsub,
    min_channels: Number(config.min_channels) || 0,
  })
}

function unwrap(response) {
  if (response && typeof response === 'object' && 'success' in response && 'data' in response) {
    return response.data
  }
  return response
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
      config.category_rules = normalizeRules(config.category_rules)
    }
  } catch (err) {
    error.value = err?.message || String(err)
  } finally {
    loading.value = false
  }
}

function saveConfig() {
  saving.value = true
  emit('save', {
    ...(props.initialConfig || {}),
    enabled: !!config.enabled,
    notify: !!config.notify,
    onlyonce: !!config.onlyonce,
    libraries: [...(config.libraries || [])],
    min_resolution: Number(config.min_resolution) || 0,
    require_codec: String(config.require_codec || ''),
    min_bitrate_mbps: Number(config.min_bitrate_mbps) || 0,
    require_hdr: !!config.require_hdr,
    require_cnsub: !!config.require_cnsub,
    min_channels: Number(config.min_channels) || 0,
    max_movie_size_gb: Number(config.max_movie_size_gb) || 0,
    max_episode_size_gb: Number(config.max_episode_size_gb) || 0,
    min_audio_tracks: Number(config.min_audio_tracks) || 0,
    require_subtitle: !!config.require_subtitle,
    season_cap: Number(config.season_cap) || 0,
    batch_wash_limit: Math.min(200, Math.max(1, Number(config.batch_wash_limit) || 20)),
    auto_wash_limit: Math.min(200, Math.max(1, Number(config.auto_wash_limit) || 20)),
    retry_window_days: Math.min(90, Math.max(0, Number(config.retry_window_days) || 0)),
    whole_season_wash: !!config.whole_season_wash,
    scan_cron: String(config.scan_cron || '').trim(),
    wash_cron: String(config.wash_cron || '').trim(),
    max_candidates: Number(config.max_candidates) || 20,
    downloader: String(config.downloader || '').trim(),
    save_path: String(config.save_path || '').trim(),
    category_rules: normalizeRules(config.category_rules)
      .filter(rule => rule.library),
  })
  setTimeout(() => { saving.value = false }, 800)
}

onMounted(loadOptions)
</script>
