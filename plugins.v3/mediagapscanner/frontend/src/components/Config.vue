<template>
  <div class="mgs-config">
    <v-card variant="flat">
      <v-card-title class="d-flex align-center">
        媒体库缺集扫描配置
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
                <v-switch v-model="config.notify" label="扫描后通知" color="primary" inset hide-details />
              </v-col>
              <v-col cols="6" md="3">
                <v-switch v-model="config.exempt_enabled" label="完结自动免检" color="primary" inset hide-details />
              </v-col>
              <v-col cols="6" md="3">
                <v-switch v-model="config.onlyonce" label="保存后立即扫描" color="primary" inset hide-details />
              </v-col>
            </v-row>
            <v-row dense class="mt-2">
              <v-col cols="12" md="6">
                <v-text-field
                  v-model="config.cron"
                  label="定时扫描"
                  variant="outlined"
                  density="compact"
                  placeholder="0 3 * * *"
                  hint="标准五段 cron，留空表示不定时扫描"
                  persistent-hint
                />
              </v-col>
              <v-col cols="12" md="6">
                <v-select
                  v-model="config.cache_refresh_hours"
                  :items="cacheOptions"
                  item-title="title"
                  item-value="value"
                  label="追剧缓存更新间隔"
                  variant="outlined"
                  density="compact"
                />
              </v-col>
            </v-row>
          </v-card-text>
        </v-card>

        <v-card variant="tonal" class="mb-4">
          <v-card-text>
            <div class="text-subtitle-1 font-weight-bold mb-1">屏蔽媒体库</div>
            <div class="text-caption text-medium-emphasis mb-3">选择不参与缺集扫描的媒体库</div>
            <div v-if="!libraries.length" class="text-medium-emphasis">未读取到电视剧媒体库，请确认 Emby 已在 MoviePilot 中连接。</div>
            <div v-for="lib in libraries" :key="lib.name" class="d-flex align-center ga-2 py-1">
              <v-checkbox-btn v-model="config.blocked_libraries" :value="lib.name" density="compact" hide-details />
              <div>
                <div>{{ lib.name }}</div>
                <div class="text-caption text-medium-emphasis">
                  {{ lib.series_count ? `${lib.series_count} 部剧集` : '空媒体库' }}
                </div>
              </div>
            </div>
          </v-card-text>
        </v-card>

        <v-card variant="tonal" class="mb-4">
          <v-card-text>
            <div class="text-subtitle-1 font-weight-bold mb-2">高级设置</div>
            <v-row dense>
              <v-col cols="12" md="4">
                <v-text-field v-model.number="config.air_buffer_days" label="播出缓冲天数" type="number" min="0" variant="outlined" density="compact" />
              </v-col>
              <v-col cols="12" md="4">
                <v-text-field v-model.number="config.max_series" label="单次扫描上限（0 不限）" type="number" min="0" variant="outlined" density="compact" />
              </v-col>
              <v-col cols="12" md="4">
                <v-switch v-model="config.include_specials" label="包含特别篇 S00" color="primary" inset hide-details />
                <v-switch v-model="config.only_existing_seasons" label="仅扫描已有季" color="primary" inset hide-details />
              </v-col>
            </v-row>
            <v-switch
              v-model="config.takeover_enabled"
              label="启用底层接管（v1 仅保存配置，整季包切除逻辑待后续）"
              color="primary"
              inset
              hide-details
            />
          </v-card-text>
        </v-card>
        <v-alert type="info" variant="tonal" density="compact">
          一键补齐通过 MoviePilot 按季订阅实现；本插件不删除任何媒体或下载文件。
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
import { onMounted, reactive, ref } from 'vue'

const props = defineProps({
  initialConfig: { type: Object, default: () => ({}) },
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: 'MediaGapScanner' },
  sourcePluginId: { type: String, default: '' },
})
const emit = defineEmits(['save', 'close', 'switch'])

const loading = ref(false)
const saving = ref(false)
const error = ref('')
const libraries = ref([])
const cacheOptions = [
  { title: '不自动刷新', value: 0 },
  { title: '每 1 小时', value: 1 },
  { title: '每 3 小时', value: 3 },
  { title: '每 6 小时', value: 6 },
  { title: '每 12 小时', value: 12 },
  { title: '每 24 小时', value: 24 },
]

const config = reactive({
  enabled: false,
  servers: [],
  blocked_libraries: [],
  cache_refresh_hours: 1,
  cron: '',
  onlyonce: false,
  notify: true,
  air_buffer_days: 1,
  include_specials: false,
  only_existing_seasons: true,
  max_series: 0,
  exempt_enabled: true,
  takeover_enabled: false,
  manual_blocked: [],
  completed_exempt: [],
  exempt_restored: [],
  ...(props.initialConfig || {}),
})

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
    if (data.config) {
      Object.keys(config).forEach(key => {
        if (data.config[key] !== undefined && data.config[key] !== null) {
          config[key] = data.config[key]
        }
      })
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
    // 先铺初始配置，保住本表单不认识的键（如屏蔽/免检记录），再覆盖表单字段
    ...(props.initialConfig || {}),
    enabled: !!config.enabled,
    servers: [...(config.servers || [])],
    blocked_libraries: [...(config.blocked_libraries || [])],
    cache_refresh_hours: Number(config.cache_refresh_hours) || 0,
    cron: String(config.cron || '').trim(),
    onlyonce: !!config.onlyonce,
    notify: !!config.notify,
    air_buffer_days: Number(config.air_buffer_days) || 0,
    include_specials: !!config.include_specials,
    only_existing_seasons: !!config.only_existing_seasons,
    max_series: Number(config.max_series) || 0,
    exempt_enabled: !!config.exempt_enabled,
    takeover_enabled: !!config.takeover_enabled,
    // 记录不在配置页编辑，始终以初始配置为准，避免本地空数组覆盖已存记录
    manual_blocked: [...((props.initialConfig || {}).manual_blocked || config.manual_blocked || [])],
    completed_exempt: [...((props.initialConfig || {}).completed_exempt || config.completed_exempt || [])],
    exempt_restored: [...((props.initialConfig || {}).exempt_restored || config.exempt_restored || [])],
  })
  setTimeout(() => { saving.value = false }, 800)
}

onMounted(loadOptions)
</script>
