<template>
  <div class="mgf-config">
    <v-card variant="flat">
      <v-card-title class="d-flex align-center">
        查漏补缺配置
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
                <v-switch v-model="config.notify" label="扫描通知" color="primary" inset hide-details />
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
              <v-col cols="6" md="3">
                <v-switch v-model="config.auto_subscribe" label="定时自动订阅" color="primary" inset
                  hide-details :disabled="!config.scan_cron" />
                <div class="text-caption text-medium-emphasis">定时扫描后自动给缺失季建 MP 订阅（从首个缺集起订，已有订阅跳过）</div>
              </v-col>
            </v-row>
            <v-row dense class="mt-2">
              <v-col cols="6" md="3">
                <v-text-field v-model.number="config.batch_subscribe_limit" label="批量订阅单次上限"
                  type="number" min="1" max="200" variant="outlined" density="compact"
                  hint="一次最多新建几个订阅，超出留待下次" persistent-hint />
              </v-col>
              <v-col cols="6" md="3">
                <v-text-field v-model.number="config.auto_subscribe_limit" label="自动订阅单轮上限"
                  type="number" min="1" max="200" variant="outlined" density="compact"
                  hint="定时自动订阅一轮最多新建几个" persistent-hint />
              </v-col>
              <v-col cols="12" md="6">
                <div class="text-caption text-medium-emphasis">
                  护栏：批量/自动订阅都先算总量、按上限截断，已有订阅跳过不重置，
                  逐项结果在列表页回执；本插件新建的订阅可在「订阅记录」里撤销。</div>
              </v-col>
            </v-row>
          </v-card-text>
        </v-card>

        <v-card variant="tonal" class="mb-4">
          <v-card-text>
            <div class="text-subtitle-1 font-weight-bold mb-3">检查范围</div>
            <v-row dense>
              <v-col cols="6" md="3">
                <v-switch v-model="config.check_tv" label="剧集缺季/缺集" color="primary" inset hide-details />
              </v-col>
              <v-col cols="6" md="3">
                <v-switch v-model="config.check_collection" label="电影合集缺片" color="primary" inset hide-details />
              </v-col>
              <v-col cols="6" md="3">
                <v-switch v-model="config.only_subscribed" label="只查订阅中的季" color="primary" inset hide-details />
              </v-col>
              <v-col cols="6" md="3">
                <v-switch v-model="config.include_specials" label="包含特别篇（第0季）" color="primary" inset hide-details />
              </v-col>
            </v-row>
            <div class="text-caption text-medium-emphasis mt-1">
              剧集与合集至少保留一种；只查订阅中的季时按 MP 订阅的起始集起查，读不到订阅扫描直接失败。
            </div>
            <v-row dense class="mt-3">
              <v-col cols="6" md="3">
                <v-text-field v-model.number="config.concurrency" label="并发数" type="number" min="1" max="16"
                  variant="outlined" density="compact" hint="网络不稳定时调低" persistent-hint />
              </v-col>
              <v-col cols="6" md="3">
                <v-text-field v-model.number="config.air_buffer_days" label="播出缓冲天数" type="number" min="0"
                  variant="outlined" density="compact" hint="播出后隔几天才算缺失" persistent-hint />
              </v-col>
              <v-col cols="6" md="3">
                <v-text-field v-model.number="config.max_candidates" label="候选显示数量" type="number" min="1" max="50"
                  variant="outlined" density="compact" />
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
            <div class="text-subtitle-1 font-weight-bold mb-3">下载提交</div>
            <v-row dense>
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
          查漏只对比媒体库与 TMDB 资料；补齐靠 MP 搜索下载或订阅，插件本身不删除任何媒体文件。
          永久忽略整剧/整季/从第 N 集起查、合集单片/整个合集在列表页的「更多 → 永久忽略」里设置，保存后立即生效。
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
  pluginId: { type: String, default: 'MediaGapFinder' },
  sourcePluginId: { type: String, default: '' },
})
const emit = defineEmits(['save', 'close', 'switch'])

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
  only_subscribed: false,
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
    }
  } catch (err) {
    error.value = err?.message || String(err)
  } finally {
    loading.value = false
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
    only_subscribed: !!config.only_subscribed,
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
  setTimeout(() => { saving.value = false }, 800)
}

onMounted(loadOptions)
</script>
