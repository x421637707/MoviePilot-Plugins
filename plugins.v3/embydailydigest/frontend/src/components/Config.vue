<template>
  <div class="edd-page">
    <div class="edd-header">
      <div class="edd-title-wrap">
        <span class="edd-main-title">入库日报</span>
        <span v-if="dirty" class="edd-dot" title="有未保存修改"></span>
      </div>
      <div class="edd-tools">
        <v-btn icon variant="text" color="primary" title="返回数据页" aria-label="返回数据页"
          @click="emit('switch')">
          <v-icon>mdi-view-dashboard-outline</v-icon>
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
    <v-alert v-if="newLibraries.length" type="warning" variant="tonal" density="compact" class="mb-3">
      发现新媒体库：{{ newLibraries.map(lib => lib.name).join('、') }}，默认未纳入日报，
      需要的话在「媒体库」里勾选（新纳入的库先静默登记基线，不报存量）。
    </v-alert>

    <div class="edd-layout">
      <nav class="edd-nav">
        <button v-for="item in sections" :key="item.key" type="button"
          class="edd-nav-item" :class="{ 'edd-nav-on': section === item.key }"
          @click="section = item.key">
          {{ item.label }}<span v-if="changedSections.includes(item.key)" class="edd-nav-dot"></span>
        </button>
      </nav>

      <div class="edd-main">
        <div v-show="section === 'push'" class="edd-card">
          <div class="edd-section-title">推送</div>
          <div class="edd-row">
            <div class="edd-row-text">
              <div class="edd-row-label">启用插件</div>
              <div class="edd-row-desc">关闭后不定时推送，已有台账保留。</div>
            </div>
            <v-switch v-model="form.enabled" color="primary" density="compact" hide-details />
          </div>
          <div class="edd-field">
            <span class="edd-field-label">推送时间</span>
            <v-text-field v-model="form.push_time" type="time" density="compact"
              variant="outlined" hide-details class="edd-input" />
            <div class="edd-row-desc">每天定点汇总上次推送以来的新入库；改时间次日生效。</div>
          </div>
          <div class="edd-field">
            <span class="edd-field-label">PushPlus token</span>
            <v-text-field v-model="form.pushplus_token" density="compact" variant="outlined"
              hide-details class="edd-input-wide" autocomplete="off"
              :type="showToken ? 'text' : 'password'"
              :append-inner-icon="showToken ? 'mdi-eye-off-outline' : 'mdi-eye-outline'"
              @click:append-inner="showToken = !showToken" />
            <div class="edd-row-desc">在 pushplus.plus 注册实名后获取；只存插件配置，不进日志。</div>
          </div>
          <div class="edd-field">
            <span class="edd-field-label">群组编码（topic）</span>
            <v-text-field v-model="form.pushplus_topic" density="compact" variant="outlined"
              hide-details class="edd-input-wide" autocomplete="off" />
            <div class="edd-row-desc">
              PushPlus 控制台建群组后把二维码发给家人扫码加入（自己也要加），
              所有成员收到同一份日报；群组是订阅名单，成员间不能聊天。
            </div>
          </div>
        </div>

        <div v-show="section === 'libraries'" class="edd-card">
          <div class="edd-section-title">
            纳入日报的媒体库
            <v-chip size="x-small" variant="tonal">
              已选 {{ form.libraries.length }} / {{ libraries.length }}
            </v-chip>
          </div>
          <div v-if="!libraries.length" class="edd-meta">
            未能从 Emby 读取媒体库列表，请确认 MoviePilot 已连接 Emby 后刷新。
          </div>
          <div v-else class="edd-lib-grid">
            <label v-for="lib in libraries" :key="lib.id" class="edd-lib-card"
              :class="{ 'edd-lib-selected': form.libraries.includes(lib.id) }">
              <v-checkbox-btn v-model="form.libraries" :value="lib.id" density="compact" />
              <span class="edd-lib-name">{{ lib.name }}</span>
              <span class="edd-lib-type">{{ lib.type }}</span>
              <v-chip v-if="newLibraryIds.includes(lib.id)" size="x-small"
                color="warning" variant="tonal">新库</v-chip>
            </label>
          </div>
          <div class="edd-row-desc">
            存库 ID 不存库名，Emby 改名不失效。默认建议已排除 NSFW/合集/泡泡专享与特效版本库。
          </div>
        </div>

        <div v-show="section === 'limits'" class="edd-card">
          <div class="edd-section-title">折叠与阈值</div>
          <div class="edd-field">
            <span class="edd-field-label">明细折叠阈值（行/类，0=不折叠）</span>
            <v-text-field v-model.number="form.fold_limit" type="number" min="0" max="500"
              density="compact" variant="outlined" hide-details class="edd-input" />
            <div class="edd-row-desc">电影/剧集每类超过该行数只列前 N 行加汇总，完整清单在数据页。</div>
          </div>
          <div class="edd-field">
            <span class="edd-field-label">异常保护阈值（条，0=关闭）</span>
            <v-text-field v-model.number="form.anomaly_limit" type="number" min="0"
              density="compact" variant="outlined" hide-details class="edd-input" />
            <div class="edd-row-desc">
              单日新增超过阈值判定扫库重建类异常，拦截不发并报错；
              确认是真批量入库后调高再手动发送。
            </div>
          </div>
        </div>
      </div>
    </div>

    <div class="edd-savebar">
      <span v-if="dirty" class="edd-dirty">● 有未保存修改</span>
      <v-spacer />
      <v-btn variant="text" :disabled="!dirty" @click="reset">撤销修改</v-btn>
      <v-btn color="primary" variant="flat" :disabled="!dirty" @click="save">保存设置</v-btn>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'

const props = defineProps({
  initialConfig: { type: Object, default: () => ({}) },
  api: { type: Object, default: null },
  pluginId: { type: String, default: 'EmbyDailyDigest' },
  sourcePluginId: { type: String, default: '' },
})
const emit = defineEmits(['save', 'close', 'switch'])

const defaults = {
  enabled: false, push_time: '22:00', libraries: [], known_library_ids: [],
  pushplus_token: '', pushplus_topic: '', fold_limit: 50, anomaly_limit: 200,
}
const form = reactive({ ...defaults, ...(props.initialConfig || {}) })
form.libraries = [...(form.libraries || [])].map(String)
const saved = ref(JSON.parse(JSON.stringify(form)))
const section = ref('push')
const sections = [
  { key: 'push', label: '推送' },
  { key: 'libraries', label: '媒体库' },
  { key: 'limits', label: '折叠与阈值' },
]
const libraries = ref([])
const newLibraryIds = ref([])
const suggestedIds = ref([])
const showToken = ref(false)
const error = ref('')
const notice = ref('')

const dirty = computed(() => JSON.stringify(form) !== JSON.stringify(saved.value))
const newLibraries = computed(() =>
  libraries.value.filter(lib => newLibraryIds.value.includes(lib.id)))
const changedSections = computed(() => {
  const changed = []
  const pick = (obj, keys) => JSON.stringify(keys.map(k => obj[k]))
  if (pick(form, ['enabled', 'push_time', 'pushplus_token', 'pushplus_topic']) !==
      pick(saved.value, ['enabled', 'push_time', 'pushplus_token', 'pushplus_topic'])) {
    changed.push('push')
  }
  if (JSON.stringify(form.libraries) !== JSON.stringify(saved.value.libraries)) {
    changed.push('libraries')
  }
  if (pick(form, ['fold_limit', 'anomaly_limit']) !==
      pick(saved.value, ['fold_limit', 'anomaly_limit'])) {
    changed.push('limits')
  }
  return changed
})

function unwrap(response) {
  if (response && typeof response === 'object' && 'success' in response) {
    if (!response.success) throw new Error(response.message || '请求失败')
    return response.data
  }
  return response
}

async function loadLibraries() {
  if (!props.api || typeof props.api.get !== 'function') {
    libraries.value = [
      { id: '1', name: '电影', type: '电影' },
      { id: '2', name: '国产剧集', type: '电视剧' },
      { id: '3', name: '动漫番剧', type: '电视剧' },
      { id: '4', name: 'NSFW', type: '电影' },
      { id: '5', name: '合集', type: '电影' },
    ]
    suggestedIds.value = ['1', '2', '3']
    if (!form.libraries.length) form.libraries = [...suggestedIds.value]
    return
  }
  try {
    const data = unwrap(await props.api.get(`plugin/${props.pluginId}/status`)) || {}
    libraries.value = data.libraries || []
    newLibraryIds.value = data.new_library_ids || []
    suggestedIds.value = data.suggested_library_ids || []
    if (!form.libraries.length && suggestedIds.value.length) {
      form.libraries = [...suggestedIds.value]
    }
    if (data.last_error && !libraries.value.length) error.value = data.last_error
  } catch (err) {
    error.value = String(err && err.message ? err.message : err)
  }
}

function reset() {
  Object.assign(form, JSON.parse(JSON.stringify(saved.value)))
}

function save() {
  const payload = {
    ...(props.initialConfig || {}),
    enabled: !!form.enabled,
    push_time: form.push_time || '22:00',
    libraries: [...form.libraries],
    known_library_ids: libraries.value.map(lib => lib.id),
    pushplus_token: (form.pushplus_token || '').trim(),
    pushplus_topic: (form.pushplus_topic || '').trim(),
    fold_limit: Math.min(500, Math.max(0, Number(form.fold_limit) || 0)),
    anomaly_limit: Math.max(0, Number(form.anomaly_limit) || 0),
  }
  emit('save', payload)
  Object.assign(form, payload)
  saved.value = JSON.parse(JSON.stringify(form))
  notice.value = '设置已提交保存'
}

onMounted(loadLibraries)
</script>

<style scoped>
.edd-page { container-type: inline-size; padding: 4px 2px; }
.edd-header {
  display: flex; align-items: center; gap: 8px; min-height: 56px;
  padding: 0 2px 10px; border-bottom: 1px solid rgba(var(--v-theme-on-surface), 0.07);
  margin-bottom: 12px;
}
.edd-title-wrap { display: flex; align-items: center; gap: 8px; min-width: 0; }
.edd-main-title { font-size: 18px; font-weight: 700; white-space: nowrap; }
.edd-dot {
  width: 8px; height: 8px; border-radius: 50%; flex: none;
  background: rgb(var(--v-theme-primary));
  box-shadow: 0 0 0 3px rgba(var(--v-theme-primary), 0.18);
}
.edd-tools { display: flex; align-items: center; margin-left: auto; flex: none; }
.edd-layout { display: flex; gap: 14px; align-items: flex-start; }
.edd-nav {
  width: 160px; flex: none; display: flex; flex-direction: column; gap: 2px;
  padding: 6px; border-radius: 12px;
  background: rgba(var(--v-theme-on-surface), 0.02);
  border: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
.edd-nav-item {
  display: flex; align-items: center; gap: 6px; padding: 8px 10px;
  border: 0; border-radius: 12px; background: transparent; cursor: pointer;
  font-size: 13.5px; text-align: left; white-space: nowrap;
  color: rgba(var(--v-theme-on-surface), 0.75);
}
.edd-nav-on {
  background: rgba(var(--v-theme-primary), 0.10);
  color: rgba(var(--v-theme-on-surface), 0.92); font-weight: 600;
}
.edd-nav-dot {
  width: 8px; height: 8px; border-radius: 50%; margin-left: auto; flex: none;
  background: rgb(var(--v-theme-primary));
  box-shadow: 0 0 0 3px rgba(var(--v-theme-primary), 0.18);
}
.edd-main { flex: 1; min-width: 0; }
.edd-card {
  display: flex; flex-direction: column; gap: 12px; padding: 14px;
  border-radius: 12px; margin-bottom: 12px;
  background: rgba(var(--v-theme-on-surface), 0.02);
  border: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
.edd-section-title {
  font-size: 14px; font-weight: 650;
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
}
.edd-row { display: flex; align-items: center; gap: 12px; min-width: 0; }
.edd-row-text { flex: 1; min-width: 0; }
.edd-row-label { font-size: 13.5px; font-weight: 600; }
.edd-row-desc { font-size: 12px; color: rgba(var(--v-theme-on-surface), 0.6); line-height: 1.5; }
.edd-field { display: flex; flex-direction: column; gap: 3px; }
.edd-field-label { font-size: 12px; color: rgba(var(--v-theme-on-surface), 0.6); }
.edd-input { max-width: 220px; }
.edd-input-wide { max-width: 420px; }
.edd-meta { font-size: 12.5px; color: rgba(var(--v-theme-on-surface), 0.65); }
.edd-lib-grid {
  display: grid; gap: 8px;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
}
.edd-lib-card {
  display: flex; align-items: center; gap: 4px; padding: 6px 10px 6px 4px;
  border-radius: 12px; cursor: pointer; min-width: 0;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
.edd-lib-selected {
  background: rgba(var(--v-theme-primary), 0.08);
  border-color: rgba(var(--v-theme-primary), 0.35);
}
.edd-lib-name {
  font-size: 13.5px; font-weight: 600; min-width: 0;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.edd-lib-type { font-size: 11px; color: rgba(var(--v-theme-on-surface), 0.5); flex: none; }
.edd-savebar {
  position: sticky; bottom: 0; display: flex; align-items: center;
  justify-content: flex-end; gap: 8px;
  padding: 10px 2px; background: rgb(var(--v-theme-surface));
  border-top: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
.edd-dirty { font-size: 12px; color: rgb(var(--v-theme-warning)); }
@container (max-width: 640px) {
  .edd-layout { flex-direction: column; }
  .edd-nav { width: 100%; flex-direction: row; overflow-x: auto; }
  .edd-input, .edd-input-wide { max-width: 100%; }
}
</style>
