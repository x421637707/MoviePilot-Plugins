<template>
  <div class="emt">
    <div class="emt-toolbar">
      <span class="emt-title">Emby元数据翻译</span>
      <div class="emt-sp"></div>
      <label class="emt-switchwrap">启用插件
        <button class="emt-sw" :class="{ on: config.enabled }"
          @click="config.enabled = !config.enabled"></button>
      </label>
      <button class="emt-iconbtn" title="返回数据页" @click="emit('switch')">
        <svg viewBox="0 0 24 24"><path d="M3,11H11V3H3M3,21H11V13H3M13,21H21V13H13M13,3V11H21V3"/></svg>
      </button>
      <button class="emt-iconbtn" title="关闭" @click="emit('close')">
        <svg viewBox="0 0 24 24"><path d="M19,6.41L17.59,5L12,10.59L6.41,5L5,6.41L10.59,12L5,17.59L6.41,19L12,13.41L17.59,19L19,17.59L13.41,12L19,6.41z"/></svg>
      </button>
    </div>

    <div v-if="error" class="emt-msg err">{{ error }}</div>

    <div class="emt-layout">
      <div class="emt-nav">
        <div class="gh">设置</div>
        <button v-for="s in sections" :key="s.key" class="ni" :class="{ on: section === s.key }"
          @click="section = s.key">
          {{ s.label }}<span v-if="s.dot" class="emt-dot" :class="s.dot"></span>
        </button>
      </div>

      <div class="emt-main" style="flex:1">
        <!-- 基本设置 -->
        <div v-if="section === 'basic'" class="emt-section">
          <div class="emt-sec-title">基本设置</div>
          <div class="emt-sec-sub" style="margin-bottom:10px">整理完成自动翻译，手动与每日增量兜底</div>
          <div class="emt-alert" :class="{ ok: cachepro.writable }">
            <b>注意事项：需挂载神医元数据缓存根目录。</b>{{ cachepro.message || '把神医元数据缓存根目录挂载到 MP 容器内下方路径。' }}
          </div>
          <div class="emt-swrow">
            <div>整理完成自动翻译<div class="hint">同条目 10 分钟内事件合并，指纹未变跳过</div></div>
            <button class="emt-sw" :class="{ on: config.auto_trigger }"
              @click="config.auto_trigger = !config.auto_trigger"></button>
          </div>
          <div class="emt-swrow">
            <div>发送通知</div>
            <button class="emt-sw" :class="{ on: config.notify }"
              @click="config.notify = !config.notify"></button>
          </div>
          <div class="emt-swrow">
            <div>写后刷新 Emby 元数据<div class="hint">写 override 后触发 Emby 全量元数据刷新消费译文</div></div>
            <button class="emt-sw" :class="{ on: config.refresh_after }"
              @click="config.refresh_after = !config.refresh_after"></button>
          </div>
          <div class="emt-formgrid" style="margin-top:14px">
            <div class="emt-field">
              <label>神医元数据缓存根目录（容器内路径）</label>
              <input class="emt-inp" v-model="config.cachepro_path" placeholder="/emby-cachepro">
              <div class="hint">自检：{{ cachepro.writable ? '可写' : '不可写' }} · override 目录{{ cachepro.override_exists ? '存在' : '不存在' }}</div>
            </div>
            <div class="emt-field">
              <label>Emby 服务名</label>
              <input class="emt-inp" v-model="config.emby_server" placeholder="留空取第一个 Emby 服务">
              <div class="hint">多服务时填写服务名区分</div>
            </div>
          </div>
        </div>

        <!-- 媒体库 -->
        <div v-if="section === 'libraries'" class="emt-section">
          <div class="emt-sec-head">
            <div>
              <div class="emt-sec-title">处理媒体库</div>
              <div class="emt-sec-sub">整理完成自动 / 手动 / 定时都只处理勾选的库；不勾选不处理任何库</div>
            </div>
            <span class="emt-chip pri">已选 {{ config.libraries.length }} / {{ libraries.length }}</span>
          </div>
          <div v-if="!libraries.length" class="emt-empty">
            {{ loading ? '加载媒体库…' : '未取到媒体库列表（检查 Emby 服务配置后刷新）' }}
          </div>
          <div v-else class="emt-libgrid">
            <button v-for="lib in libraries" :key="String(lib.value)" class="emt-lib"
              :class="{ on: isSelected(lib.value) }" @click="toggleLibrary(lib.value)">
              <span class="box">{{ isSelected(lib.value) ? '✓' : '' }}</span>
              <span class="nm">{{ lib.title }}</span>
            </button>
          </div>
          <div v-if="unknownLibraries.length" class="emt-sec-sub" style="margin-top:10px">
            另有 {{ unknownLibraries.length }} 个已选库不在当前列表中，保存时保留不丢弃。
          </div>
        </div>

        <!-- AI 与豆瓣 -->
        <div v-if="section === 'ai'" class="emt-section">
          <div class="emt-sec-title">AI 与豆瓣</div>
          <div class="emt-sec-sub" style="margin-bottom:10px">豆瓣中文优先，AI 兜底</div>
          <div class="emt-swrow">
            <div>豆瓣中文优先<div class="hint">关闭后全部走 AI 翻译</div></div>
            <button class="emt-sw" :class="{ on: config.douban_enabled }"
              @click="config.douban_enabled = !config.douban_enabled"></button>
          </div>
          <div class="emt-formgrid" style="margin-top:14px">
            <div class="emt-field">
              <label>AI 来源</label>
              <select class="emt-inp" v-model="config.ai_mode">
                <option value="mp">MP 自带 AI</option>
                <option value="custom">单独配置</option>
              </select>
              <div class="hint">默认用 MP 自带 AI；单独配置时填下方 Endpoint / 模型 / Key（凭据分区）</div>
            </div>
            <div class="emt-field">
              <label>翻译模式</label>
              <select class="emt-inp" v-model="config.ai_translate_mode">
                <option value="quality">顾问模式（带片名年份，30 条/批）</option>
                <option value="fast">快速模式（无上下文，50 条/批）</option>
              </select>
              <div class="hint">顾问模式带片名与年份上下文；快速模式只发词条列表</div>
            </div>
            <div class="emt-field">
              <label>AI Endpoint（单独配置时）</label>
              <input class="emt-inp" v-model="config.ai_endpoint"
                placeholder="OpenAI 兼容地址，如 https://api.example.com/v1">
            </div>
            <div class="emt-field">
              <label>AI 模型（单独配置时）</label>
              <input class="emt-inp" v-model="config.ai_model">
            </div>
          </div>
        </div>

        <!-- 翻译对象 -->
        <div v-if="section === 'objects'" class="emt-section">
          <div class="emt-sec-title">翻译对象</div>
          <div class="emt-sec-sub" style="margin-bottom:8px">片名默认关（TMDB 中文别名优先、AI 兜底）</div>
          <div v-for="item in objectSwitches" :key="item.key" class="emt-swrow">
            <div>{{ item.label }}<div v-if="item.hint" class="hint">{{ item.hint }}</div></div>
            <button class="emt-sw" :class="{ on: config[item.key] }"
              @click="config[item.key] = !config[item.key]"></button>
          </div>
        </div>

        <!-- 演职员口径 -->
        <div v-if="section === 'cast'" class="emt-section">
          <div class="emt-sec-title">演职员口径</div>
          <div class="emt-sec-sub" style="margin-bottom:8px">演员保留上限内全翻，其余演员与 crew 删除</div>
          <div class="emt-swrow">
            <div>角色前缀（动画配 / 非动画饰）</div>
            <button class="emt-sw" :class="{ on: config.add_role_prefix }"
              @click="config.add_role_prefix = !config.add_role_prefix"></button>
          </div>
          <div class="emt-swrow">
            <div>删除无头像演员<div class="hint">先删无头像再截上限，不补位</div></div>
            <button class="emt-sw" :class="{ on: config.remove_no_avatar }"
              @click="config.remove_no_avatar = !config.remove_no_avatar"></button>
          </div>
          <div class="emt-swrow">
            <div>源头补全复查<div class="hint">演职不完整条目排队复查，源头补齐后混合补全</div></div>
            <button class="emt-sw" :class="{ on: config.source_recheck_enabled }"
              @click="config.source_recheck_enabled = !config.source_recheck_enabled"></button>
          </div>
          <div class="emt-formgrid" style="margin-top:14px">
            <div class="emt-field">
              <label>每条目演员上限</label>
              <input class="emt-inp" type="number" min="1" v-model.number="config.max_actors">
              <div class="hint">默认 50</div>
            </div>
            <div class="emt-field">
              <label>每日补全上限</label>
              <input class="emt-inp" type="number" min="0" v-model.number="config.source_recheck_daily_cap">
              <div class="hint">默认 20</div>
            </div>
          </div>
        </div>

        <!-- 提示词 -->
        <div v-if="section === 'prompts'" class="emt-section">
          <div class="emt-sec-head">
            <div>
              <div class="emt-sec-title">提示词</div>
              <div class="emt-sec-sub">清空回内置默认，修改后保存生效</div>
            </div>
            <button class="emt-tonal" @click="restorePrompt">恢复内置默认</button>
          </div>
          <div class="emt-subtabs inline">
            <button v-for="p in promptTabs" :key="p.key" class="emt-subtab"
              :class="{ on: promptTab === p.key }" @click="promptTab = p.key">{{ p.label }}</button>
          </div>
          <div class="emt-field" style="margin-top:12px">
            <textarea class="emt-inp" v-model="config[promptTab]"
              :placeholder="promptHint"></textarea>
            <div class="hint">{{ promptHint }}</div>
          </div>
        </div>

        <!-- 延迟与上限 -->
        <div v-if="section === 'limits'" class="emt-section">
          <div class="emt-sec-title">延迟、冷却与上限</div>
          <div class="emt-sec-sub" style="margin-bottom:12px">指纹跳过不占每日上限名额</div>
          <div class="emt-formgrid">
            <div v-for="f in limitFields" :key="f.key" class="emt-field">
              <label>{{ f.label }}</label>
              <input class="emt-inp" :type="f.type || 'number'" :step="f.step"
                v-model="config[f.key]">
              <div class="hint">{{ f.hint }}</div>
            </div>
          </div>
        </div>

        <!-- 凭据 -->
        <div v-if="section === 'credentials'" class="emt-section">
          <div class="emt-sec-title">凭据</div>
          <div class="emt-sec-sub" style="margin-bottom:12px">
            已配置的凭据不回显明文；留空保存不修改，填写新值覆盖，点清除才清空。
          </div>
          <div class="emt-formgrid">
            <div v-for="f in secretFields" :key="f.key" class="emt-field">
              <label>{{ f.label }}</label>
              <div style="display:flex;gap:8px">
                <input class="emt-inp" type="password" autocomplete="off"
                  v-model="secrets[f.key]"
                  :placeholder="secretPlaceholder(f.key)">
                <button v-if="hasSecret(f.key) && !cleared[f.key]" class="emt-tonal"
                  @click="cleared[f.key] = true; secrets[f.key] = ''">清除</button>
                <button v-if="cleared[f.key]" class="emt-tonal"
                  @click="cleared[f.key] = false">撤销清除</button>
              </div>
              <div class="hint">{{ cleared[f.key] ? '保存后将清空此项' : f.hint }}</div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <div class="emt-footbar">
      <span v-if="dirty" class="emt-dirty">● 有未保存修改</span>
      <div class="emt-sp"></div>
      <button class="emt-tonal" :disabled="!dirty" @click="reset">取消</button>
      <button class="emt-primary" :disabled="saving" @click="save">
        {{ saving ? '保存中…' : '保存配置' }}
      </button>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import '../ui.css'

const props = defineProps({
  initialConfig: { type: Object, default: () => ({}) },
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: 'EmbyMetaTranslate' },
  sourcePluginId: { type: String, default: '' },
})
const emit = defineEmits(['save', 'close', 'switch'])

const DEFAULTS = {
  enabled: false, auto_trigger: false, notify: true, libraries: [],
  emby_server: '', cachepro_path: '/emby-cachepro',
  ai_mode: 'mp', ai_endpoint: '', ai_model: '',
  douban_enabled: true, max_actors: 50, add_role_prefix: true,
  remove_no_avatar: true, manual_cap: 20, daily_cap: 50, daily_days: 7,
  daily_cron: '30 3 * * *', delay_seconds: 120, refresh_after: true,
  item_delay_seconds: 0.5, ai_batch_delay_seconds: 1.5,
  douban_cooldown_seconds: 1, ai_translate_mode: 'quality',
  prompt_fast: '', prompt_quality: '', prompt_overview: '', prompt_title: '',
  translate_actors: true, translate_title: false, translate_overview: true,
  translate_episode_overview: true,
  source_recheck_enabled: true, source_recheck_daily_cap: 20,
}
const SECRET_KEYS = ['emby_admin_key', 'ai_key', 'douban_cookie']
const secretFields = [
  { key: 'emby_admin_key', label: 'Emby 管理员 API Key（可选）',
    hint: '演职人员改名回写需管理员权限；留空用 MP 媒体服务器 Key' },
  { key: 'ai_key', label: 'AI Key（单独配置时）', hint: 'AI 来源为单独配置时使用' },
  { key: 'douban_cookie', label: '豆瓣 Cookie（可选）',
    hint: '豆瓣取数走 MP 内置豆瓣模块，此项保留备用' },
]
const objectSwitches = [
  { key: 'translate_actors', label: '翻译演员与角色' },
  { key: 'translate_title', label: '翻译片名' },
  { key: 'translate_overview', label: '翻译简介' },
  { key: 'translate_episode_overview', label: '翻译分集简介' },
]
const promptTabs = [
  { key: 'prompt_quality', label: '顾问模式', hint: '顾问模式提示词，清空回内置默认' },
  { key: 'prompt_fast', label: '快速模式', hint: '快速模式提示词，清空回内置默认' },
  { key: 'prompt_overview', label: '简介', hint: '占位符 {title} {overview}，清空回内置默认' },
  { key: 'prompt_title', label: '片名', hint: '占位符 {media_type} {title} {year}，清空回内置默认' },
]
const limitFields = [
  { key: 'item_delay_seconds', label: '项目间延迟（秒）', step: '0.1', hint: '批量扫描每条目间隔，默认 0.5' },
  { key: 'ai_batch_delay_seconds', label: 'AI 批次间隔（秒）', step: '0.1', hint: '默认 1.5' },
  { key: 'douban_cooldown_seconds', label: '豆瓣冷却（秒）', step: '0.1', hint: '默认 1' },
  { key: 'delay_seconds', label: '整理后延迟（秒）', hint: '等 Emby 入库后核对库归属再翻译，默认 120' },
  { key: 'manual_cap', label: '手动扫描上限', hint: '默认 20' },
  { key: 'daily_cap', label: '每日增量上限', hint: '默认 50（现行配置以保存值为准）' },
  { key: 'daily_days', label: '增量回溯天数', hint: '默认 7' },
  { key: 'daily_cron', label: '每日增量 Cron', type: 'text', hint: '默认 30 3 * * *（03:30）' },
]

const section = ref('basic')
const promptTab = ref('prompt_quality')
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const libraries = ref([])
const cachepro = ref({})
const promptDefaults = ref({})

function initialState() {
  const init = props.initialConfig || {}
  const state = { ...DEFAULTS }
  Object.keys(DEFAULTS).forEach(k => {
    if (init[k] !== undefined && init[k] !== null) state[k] = init[k]
  })
  state.libraries = [...(state.libraries || [])]
  return state
}
const config = reactive(initialState())
const secrets = reactive({ emby_admin_key: '', ai_key: '', douban_cookie: '' })
const cleared = reactive({ emby_admin_key: false, ai_key: false, douban_cookie: false })
const snapshot = ref(JSON.stringify(config))

const sections = computed(() => [
  { key: 'basic', label: '基本设置', dot: cachepro.value.writable ? 'ok' : 'warn' },
  { key: 'libraries', label: '媒体库', dot: config.libraries.length ? 'ok' : 'warn' },
  { key: 'ai', label: 'AI 与豆瓣', dot: 'ok' },
  { key: 'objects', label: '翻译对象' },
  { key: 'cast', label: '演职员口径' },
  { key: 'prompts', label: '提示词' },
  { key: 'limits', label: '延迟与上限' },
  { key: 'credentials', label: '凭据' },
])
const promptHint = computed(() =>
  promptTabs.find(p => p.key === promptTab.value)?.hint || '')
const unknownLibraries = computed(() => {
  const known = new Set(libraries.value.map(l => String(l.value)))
  return config.libraries.filter(v => libraries.value.length && !known.has(String(v)))
})
const dirty = computed(() =>
  JSON.stringify(config) !== snapshot.value ||
  SECRET_KEYS.some(k => secrets[k] || cleared[k]))

function hasSecret(key) {
  return !!String((props.initialConfig || {})[key] || '').trim()
}
function secretPlaceholder(key) {
  if (cleared[key]) return '保存后清空'
  return hasSecret(key) ? '已配置（留空不修改）' : '未配置'
}
function isSelected(value) {
  return config.libraries.some(v => String(v) === String(value))
}
function toggleLibrary(value) {
  if (isSelected(value)) {
    config.libraries = config.libraries.filter(v => String(v) !== String(value))
  } else {
    config.libraries = [...config.libraries, value]
  }
}
function restorePrompt() {
  const def = promptDefaults.value[promptTab.value]
  config[promptTab.value] = def !== undefined ? def : ''
}
function unwrap(response) {
  if (response && typeof response === 'object' && 'success' in response && 'data' in response) {
    if (response.success === false) throw new Error(response.message || '请求失败')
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
    cachepro.value = data.cachepro || {}
    promptDefaults.value = data.prompt_defaults || {}
  } catch (err) {
    error.value = `加载选项失败：${err?.message || err}`
  } finally {
    loading.value = false
  }
}
function reset() {
  Object.assign(config, initialState())
  SECRET_KEYS.forEach(k => { secrets[k] = ''; cleared[k] = false })
  error.value = ''
}
function num(value, fallback, min = 0) {
  const n = Number(value)
  return Number.isFinite(n) ? Math.max(min, n) : fallback
}
function save() {
  const cron = String(config.daily_cron || '').trim()
  if (cron && cron.split(/\s+/).length !== 5) {
    error.value = '每日增量 Cron 需为五段（如 30 3 * * *）'
    section.value = 'limits'
    return
  }
  error.value = ''
  saving.value = true
  const init = props.initialConfig || {}
  const payload = { ...init }
  Object.keys(DEFAULTS).forEach(k => { payload[k] = config[k] })
  payload.libraries = [...config.libraries]
  payload.max_actors = Math.round(num(config.max_actors, 50, 1))
  payload.manual_cap = Math.round(num(config.manual_cap, 20))
  payload.daily_cap = Math.round(num(config.daily_cap, 50))
  payload.daily_days = Math.round(num(config.daily_days, 7, 1))
  payload.delay_seconds = Math.round(num(config.delay_seconds, 120))
  payload.source_recheck_daily_cap = Math.round(num(config.source_recheck_daily_cap, 20))
  payload.item_delay_seconds = num(config.item_delay_seconds, 0.5)
  payload.ai_batch_delay_seconds = num(config.ai_batch_delay_seconds, 1.5)
  payload.douban_cooldown_seconds = num(config.douban_cooldown_seconds, 1)
  payload.daily_cron = cron || '30 3 * * *'
  SECRET_KEYS.forEach(k => {
    if (cleared[k]) payload[k] = ''
    else if (secrets[k]) payload[k] = secrets[k]
    else payload[k] = init[k] ?? ''
  })
  emit('save', payload)
  snapshot.value = JSON.stringify(config)
  SECRET_KEYS.forEach(k => { secrets[k] = ''; cleared[k] = false })
  setTimeout(() => { saving.value = false }, 800)
}
onMounted(loadOptions)
</script>
