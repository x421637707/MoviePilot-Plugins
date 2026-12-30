<template>
  <div class="mwm-config">
    <v-card variant="flat" class="mwm-config-card">
      <div class="mwm-config-toolbar">
        <span class="mwm-config-heading">洗版管理</span>
        <v-chip size="small" variant="tonal">设置</v-chip>
        <v-spacer />
        <v-switch v-model="config.enabled" label="启用插件" color="primary" inset
          hide-details class="mwm-master-switch"
          :class="{ 'mwm-changed': isChanged('enabled') }" />
        <v-btn icon variant="text" color="primary" title="返回数据页" aria-label="返回数据页"
          @click="emit('switch')">
          <v-icon>mdi-view-list-outline</v-icon>
        </v-btn>
        <v-btn icon variant="text" color="primary" title="关闭" aria-label="关闭"
          @click="emit('close')">
          <v-icon>mdi-close</v-icon>
        </v-btn>
      </div>

      <v-alert v-if="error" type="error" variant="tonal" density="compact"
        class="mx-4 mt-3" closable @click:close="error = ''">{{ error }}</v-alert>

      <div class="mwm-layout">
        <nav class="mwm-nav" ref="navEl" aria-label="设置分区">
          <div class="mwm-nav-group">设置</div>
          <button type="button" v-for="s in sections" :key="s.key" class="mwm-nav-item"
            :class="{ 'mwm-nav-on': section === s.key }"
            :aria-current="section === s.key ? 'page' : undefined"
            :title="sectionChanged(s.key) ? '有未保存修改' : undefined"
            @click="section = s.key">
            {{ s.label }}<span v-if="sectionChanged(s.key)"
              class="mwm-dot mwm-dot-dirty" aria-hidden="true"></span>
          </button>
        </nav>

        <div class="mwm-main">
          <!-- 基本设置 -->
          <div v-show="section === 'basic'" class="mwm-section">
            <v-card-text>
              <div class="mwm-section-title">基本设置</div>
              <div class="mwm-field-hint mwm-sec-sub">扫描体检与通知；定时自动洗版在「洗版执行」里配</div>
              <div class="mwm-switch-rows">
                <v-switch v-model="config.notify" label="扫描/洗版通知" color="primary" inset
                  hide-details :class="{ 'mwm-changed': isChanged('notify') }" />
                <v-switch v-model="config.onlyonce" label="保存后立即扫描" color="primary" inset
                  hide-details :class="{ 'mwm-changed': isChanged('onlyonce') }" />
              </div>
              <div class="mwm-field-grid mwm-cron-grid">
                <div class="mwm-field" :class="{ 'mwm-changed': isChanged('scan_cron') }">
                  <label class="mwm-field-label" for="mwm-scan-cron">定时扫描</label>
                  <v-text-field id="mwm-scan-cron" v-model="config.scan_cron"
                    variant="outlined" density="compact" hide-details
                    placeholder="0 3 * * *" class="mwm-cron-field" />
                  <div class="mwm-field-hint mwm-field-desc">标准五段 cron，留空不定时</div>
                </div>
                <div class="mwm-field-note">扫描只体检出不达标清单，不提交下载；洗版提交走数据页预览确认或定时自动洗版。</div>
              </div>
            </v-card-text>
          </div>

          <!-- 扫描媒体库 -->
          <div v-show="section === 'libraries'" class="mwm-section">
            <v-card-text>
              <div class="mwm-sec-head">
                <div>
                  <div class="mwm-section-title mwm-section-title-inline">扫描媒体库</div>
                  <div class="mwm-field-hint mwm-sec-sub">不勾选表示扫描全部电影与电视剧库</div>
                </div>
                <div class="mwm-headbtns">
                  <v-chip size="small" variant="tonal" color="primary">
                    {{ config.libraries.length ? `已选 ${config.libraries.length} / ${libraries.length}` : '全部库' }}
                  </v-chip>
                  <v-btn size="small" variant="tonal" :loading="loading" @click="loadOptions">刷新</v-btn>
                  <v-btn size="small" variant="tonal" :disabled="!libraries.length"
                    @click="selectAllLibraries">全选</v-btn>
                  <v-btn size="small" variant="tonal" :disabled="!config.libraries.length"
                    @click="config.libraries = []">清空</v-btn>
                </div>
              </div>
              <div v-if="!libraries.length" class="mwm-empty">
                {{ loading ? '加载媒体库…' : '未读取到媒体库，请确认 Emby 已在 MoviePilot 中连接。' }}
              </div>
              <div v-else class="mwm-lib-grid">
                <div v-for="lib in libraries" :key="lib.id" class="mwm-lib-card"
                  :class="{ 'mwm-lib-selected': isLibrarySelected(lib.name),
                            'mwm-lib-changed': isLibraryChanged(lib.name) }"
                  @click="toggleLibrary(lib.name)">
                  <v-checkbox-btn :model-value="isLibrarySelected(lib.name)"
                    density="compact" hide-details @click.stop="toggleLibrary(lib.name)" />
                  <span class="mwm-lib-name" :title="lib.name">{{ lib.name }}</span>
                  <span class="mwm-lib-type">{{ lib.type }}</span>
                </div>
              </div>
              <div v-if="unknownLibraries.length" class="mwm-field-hint mwm-section-note">
                另有 {{ unknownLibraries.length }} 个已选库不在当前列表中，保存时保留不丢弃。
              </div>
            </v-card-text>
          </div>

          <!-- 画质要求 -->
          <div v-show="section === 'quality'" class="mwm-section">
            <v-card-text>
              <div class="mwm-section-title">全局画质要求</div>
              <div class="mwm-field-hint mwm-sec-sub">低于要求判定为待洗版；数值填 0、编码选「不限」、开关关闭都表示该项不要求</div>
              <div class="mwm-field-grid mwm-quality-grid">
                <div class="mwm-field" :class="{ 'mwm-changed': isChanged('min_resolution') }">
                  <label class="mwm-field-label">最低分辨率</label>
                  <MwmSelect v-model="config.min_resolution" :options="resolutionOptions"
                    aria-label="最低分辨率" />
                </div>
                <div class="mwm-field" :class="{ 'mwm-changed': isChanged('require_codec') }">
                  <label class="mwm-field-label">要求编码</label>
                  <MwmSelect v-model="config.require_codec" :options="codecOptions"
                    aria-label="要求编码" />
                </div>
                <div class="mwm-field" :class="{ 'mwm-changed': isChanged('min_bitrate_mbps') }">
                  <label class="mwm-field-label" for="mwm-min-bitrate">最低码率 Mbps</label>
                  <v-text-field id="mwm-min-bitrate" v-model.number="config.min_bitrate_mbps"
                    type="number" min="0" variant="outlined" density="compact" hide-details
                    placeholder="0 不限" class="mwm-num-field" />
                </div>
                <div class="mwm-field" :class="{ 'mwm-changed': isChanged('min_channels') }">
                  <label class="mwm-field-label" for="mwm-min-channels">最低声道数</label>
                  <v-text-field id="mwm-min-channels" v-model.number="config.min_channels"
                    type="number" min="0" variant="outlined" density="compact" hide-details
                    placeholder="0 不限，5.1=6" class="mwm-num-field" />
                </div>
                <div class="mwm-field" :class="{ 'mwm-changed': isChanged('specsub_bonus') }">
                  <label class="mwm-field-label" for="mwm-specsub-bonus">特效字幕候选加分</label>
                  <v-text-field id="mwm-specsub-bonus" v-model.number="config.specsub_bonus"
                    type="number" min="0" max="200" variant="outlined" density="compact" hide-details
                    placeholder="默认 80，0 关加分" class="mwm-num-field" />
                  <div class="mwm-field-hint mwm-field-desc">只影响候选排序，不判定存量；特效同时得中字分</div>
                </div>
              </div>
              <div class="mwm-switch-rows mwm-switch-block">
                <v-switch v-model="config.require_hdr" label="要求 HDR/杜比视界" color="primary"
                  inset hide-details :class="{ 'mwm-changed': isChanged('require_hdr') }" />
                <v-switch v-model="config.require_cnsub" label="要求中文字幕" color="primary"
                  inset hide-details :class="{ 'mwm-changed': isChanged('require_cnsub') }" />
                <v-switch v-model="config.require_subtitle" label="无字幕轨视为不达标" color="primary"
                  inset hide-details :class="{ 'mwm-changed': isChanged('require_subtitle') }" />
              </div>
              <div class="mwm-fold">
                <button type="button" class="mwm-fold-head" :aria-expanded="advancedOpen"
                  @click="advancedOpen = !advancedOpen">
                  <span class="mwm-fold-title">体积与音轨</span>
                  <span v-if="anyChanged(advancedKeys)" class="mwm-markdot" title="此子区有未保存修改"></span>
                  <span class="mwm-field-hint">默认不限，超限标不达标且候选自动过滤</span>
                  <span class="mwm-fold-arrow" :class="{ open: advancedOpen }" aria-hidden="true">›</span>
                </button>
                <div v-if="advancedOpen" class="mwm-fold-body">
                  <div class="mwm-field-grid mwm-quality-grid">
                    <div class="mwm-field" :class="{ 'mwm-changed': isChanged('max_movie_size_gb') }">
                      <label class="mwm-field-label" for="mwm-max-movie">电影体积上限 GB</label>
                      <v-text-field id="mwm-max-movie" v-model.number="config.max_movie_size_gb"
                        type="number" min="0" variant="outlined" density="compact" hide-details
                        placeholder="0 不限" class="mwm-num-field" />
                    </div>
                    <div class="mwm-field" :class="{ 'mwm-changed': isChanged('max_episode_size_gb') }">
                      <label class="mwm-field-label" for="mwm-max-episode">单集体积上限 GB</label>
                      <v-text-field id="mwm-max-episode" v-model.number="config.max_episode_size_gb"
                        type="number" min="0" variant="outlined" density="compact" hide-details
                        placeholder="0 不限" class="mwm-num-field" />
                      <div class="mwm-field-hint mwm-field-desc">整季包按集数折算单集体积</div>
                    </div>
                    <div class="mwm-field" :class="{ 'mwm-changed': isChanged('min_audio_tracks') }">
                      <label class="mwm-field-label" for="mwm-min-audio">最低音轨数</label>
                      <v-text-field id="mwm-min-audio" v-model.number="config.min_audio_tracks"
                        type="number" min="0" variant="outlined" density="compact" hide-details
                        placeholder="0 不查" class="mwm-num-field" />
                    </div>
                  </div>
                </div>
              </div>
            </v-card-text>
          </div>

          <!-- 分类规则 -->
          <div v-show="section === 'rules'" class="mwm-section">
            <v-card-text>
              <div class="mwm-sec-head">
                <div>
                  <div class="mwm-section-title mwm-section-title-inline">二级分类规则</div>
                  <div class="mwm-field-hint mwm-sec-sub">
                    按媒体库单独套规则，整套覆盖全局要求、不继承；未添加规则的库用全局要求，
                    关闭「参与洗版」的库整库跳过。改规则后下次扫描全量重检。
                  </div>
                </div>
                <div class="mwm-headbtns">
                  <v-btn size="small" variant="tonal" prepend-icon="mdi-plus"
                    :disabled="!unusedLibraries.length" @click="addRule">添加分类规则</v-btn>
                </div>
              </div>
              <div v-if="!config.category_rules.length" class="mwm-empty">
                暂无分类规则，全部媒体库按全局要求判定。
              </div>
              <div v-for="(rule, idx) in config.category_rules" :key="idx" class="mwm-rule-card"
                :class="{ 'mwm-lib-changed': isRuleChanged(idx) }">
                <div class="mwm-rule-head">
                  <div class="mwm-field mwm-rule-lib">
                    <label class="mwm-field-label">媒体库（二级分类）</label>
                    <MwmSelect v-model="rule.library" :options="ruleLibraryOptions(rule)"
                      aria-label="媒体库（二级分类）" />
                  </div>
                  <v-switch v-model="rule.wash_enabled" label="参与洗版" color="primary" inset
                    hide-details class="mwm-rule-switch" />
                  <v-btn icon variant="text" color="error" title="删除规则" aria-label="删除规则"
                    @click="config.category_rules.splice(idx, 1)">
                    <v-icon>mdi-delete-outline</v-icon>
                  </v-btn>
                </div>
                <div class="mwm-field-grid mwm-rule-grid" :class="{ 'mwm-dim': !rule.wash_enabled }">
                  <div class="mwm-field">
                    <label class="mwm-field-label">最低分辨率</label>
                    <MwmSelect v-model="rule.min_resolution" :options="resolutionOptions"
                      aria-label="最低分辨率" :disabled="!rule.wash_enabled" />
                  </div>
                  <div class="mwm-field">
                    <label class="mwm-field-label">要求编码</label>
                    <MwmSelect v-model="rule.require_codec" :options="codecOptions"
                      aria-label="要求编码" :disabled="!rule.wash_enabled" />
                  </div>
                  <div class="mwm-field">
                    <label class="mwm-field-label">最低码率 Mbps</label>
                    <v-text-field v-model.number="rule.min_bitrate_mbps" type="number" min="0"
                      variant="outlined" density="compact" hide-details placeholder="0 不限"
                      class="mwm-num-field" :disabled="!rule.wash_enabled" />
                  </div>
                  <div class="mwm-field">
                    <label class="mwm-field-label">最低声道数</label>
                    <v-text-field v-model.number="rule.min_channels" type="number" min="0"
                      variant="outlined" density="compact" hide-details placeholder="0 不限"
                      class="mwm-num-field" :disabled="!rule.wash_enabled" />
                  </div>
                </div>
                <div class="mwm-switch-rows mwm-switch-block" :class="{ 'mwm-dim': !rule.wash_enabled }">
                  <v-switch v-model="rule.require_hdr" label="要求 HDR/杜比视界" color="primary"
                    inset hide-details :disabled="!rule.wash_enabled" />
                  <v-switch v-model="rule.require_cnsub" label="要求中文字幕" color="primary"
                    inset hide-details :disabled="!rule.wash_enabled" />
                  <v-switch v-model="rule.require_specsub" label="候选必须特效字幕" color="primary"
                    inset hide-details :disabled="!rule.wash_enabled" />
                  <div class="mwm-field-hint mwm-field-desc">仅约束候选提交（非特效不提交），不判定存量、不新增不达标</div>
                </div>
              </div>
            </v-card-text>
          </div>

          <!-- 洗版执行 -->
          <div v-show="section === 'wash'" class="mwm-section">
            <v-card-text>
              <div class="mwm-section-title">洗版执行</div>
              <div class="mwm-field-hint mwm-sec-sub">单次总量上限与冷却窗口是防重复提交的护栏，超出部分留待下次</div>

              <div class="mwm-auto-panel" :class="{ 'mwm-auto-off': !String(config.wash_cron || '').trim() }">
                <div class="mwm-field" :class="{ 'mwm-changed': isChanged('wash_cron') }">
                  <label class="mwm-field-label" for="mwm-wash-cron">定时自动洗版</label>
                  <v-text-field id="mwm-wash-cron" v-model="config.wash_cron"
                    variant="outlined" density="compact" hide-details
                    placeholder="0 4 * * *" class="mwm-cron-field" />
                  <div class="mwm-field-hint mwm-field-desc">到点自动一键洗版，留空不定时</div>
                </div>
                <div v-if="String(config.wash_cron || '').trim()" class="mwm-field mwm-auto-limit"
                  :class="{ 'mwm-changed': isChanged('auto_wash_limit') }">
                  <label class="mwm-field-label" for="mwm-auto-limit">定时上限（项/轮）</label>
                  <v-text-field id="mwm-auto-limit" v-model.number="config.auto_wash_limit"
                    type="number" min="1" max="200" variant="outlined" density="compact"
                    hide-details class="mwm-num-field" />
                </div>
                <div v-else class="mwm-auto-limit-note"
                  :class="{ 'mwm-changed-note': isChanged('auto_wash_limit') }">
                  定时上限 {{ config.auto_wash_limit }} 项/轮 · 填写定时后可调整
                </div>
              </div>

              <div class="mwm-field-grid mwm-limit-grid">
                <div class="mwm-field" :class="{ 'mwm-changed': isChanged('batch_wash_limit') }">
                  <label class="mwm-field-label" for="mwm-batch-limit">单次批量上限（项）</label>
                  <v-text-field id="mwm-batch-limit" v-model.number="config.batch_wash_limit"
                    type="number" min="1" max="200" variant="outlined" density="compact"
                    hide-details class="mwm-num-field" />
                  <div class="mwm-field-hint mwm-field-desc">勾选/一键洗版单次最多提交项数</div>
                </div>
                <div class="mwm-field" :class="{ 'mwm-changed': isChanged('retry_window_days') }">
                  <label class="mwm-field-label" for="mwm-retry-window">提交后冷却（天）</label>
                  <v-text-field id="mwm-retry-window" v-model.number="config.retry_window_days"
                    type="number" min="0" max="90" variant="outlined" density="compact"
                    hide-details class="mwm-num-field" />
                  <div class="mwm-field-hint mwm-field-desc">窗口内不重复提交，过期可重试；0 不设窗口</div>
                </div>
                <div class="mwm-field-note">
                  已有订阅、下载进行中、已放弃与冷却中的条目会自动跳过并在回执里明示；
                  插件不删除任何文件，新版本由 MoviePilot 整理入库替换。
                </div>
                <div class="mwm-field" :class="{ 'mwm-changed': isChanged('season_cap') }">
                  <label class="mwm-field-label" for="mwm-season-cap">单季上限（集）</label>
                  <v-text-field id="mwm-season-cap" v-model.number="config.season_cap"
                    type="number" min="0" variant="outlined" density="compact"
                    hide-details class="mwm-num-field" />
                  <div class="mwm-field-hint mwm-field-desc">不达标集数超过上限的季跳过自动洗版，0 不限</div>
                </div>
                <div class="mwm-field" :class="{ 'mwm-changed': isChanged('max_candidates') }">
                  <label class="mwm-field-label" for="mwm-max-candidates">候选显示数量</label>
                  <v-text-field id="mwm-max-candidates" v-model.number="config.max_candidates"
                    type="number" min="1" max="50" variant="outlined" density="compact"
                    hide-details class="mwm-num-field" />
                </div>
              </div>

              <div class="mwm-switch-rows mwm-switch-block">
                <div>
                  <v-switch v-model="config.whole_season_wash" label="完结剧整季洗版"
                    color="primary" inset hide-details
                    :class="{ 'mwm-changed': isChanged('whole_season_wash') }" />
                  <div class="mwm-field-hint mwm-switch-row-hint">
                    默认关。开启后已完结剧优先整季包、不按集过滤，仍受批量/单季上限与更优版本条件约束。
                  </div>
                </div>
              </div>

              <div class="mwm-sub-title">下载去向</div>
              <div class="mwm-field-grid mwm-download-grid">
                <div class="mwm-field" :class="{ 'mwm-changed': isChanged('downloader') }">
                  <label class="mwm-field-label" for="mwm-downloader">下载器</label>
                  <v-text-field id="mwm-downloader" v-model="config.downloader"
                    variant="outlined" density="compact" hide-details placeholder="留空默认" />
                </div>
                <div class="mwm-field" :class="{ 'mwm-changed': isChanged('save_path') }">
                  <label class="mwm-field-label" for="mwm-save-path">保存路径</label>
                  <v-text-field id="mwm-save-path" v-model="config.save_path"
                    variant="outlined" density="compact" hide-details placeholder="留空默认" />
                </div>
              </div>
            </v-card-text>
          </div>

          <div class="mwm-foot-note">洗版只把更优版本提交给 MoviePilot 下载整理，插件本身不删除任何媒体文件。</div>
        </div>
      </div>

      <v-card-actions class="mwm-config-actions">
        <span v-if="dirty" class="mwm-dirty">● {{ changedSectionLabels.join('、') }} 有未保存修改</span>
        <v-spacer />
        <v-btn variant="tonal" :disabled="!dirty" @click="reset">取消</v-btn>
        <v-btn color="primary" variant="flat" :loading="saving" @click="saveConfig">保存配置</v-btn>
      </v-card-actions>
    </v-card>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import MwmSelect from './MwmSelect.vue'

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
const section = ref('basic')
const advancedOpen = ref(false)
const navEl = ref(null)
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

const DEFAULTS = {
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
  specsub_bonus: 80,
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
}
const config = reactive({
  ...DEFAULTS,
  ...(props.initialConfig || {}),
})
config.libraries = [...(config.libraries || [])]
config.category_rules = normalizeRules(config.category_rules)
// 已保存基线：取消回到这里，保存/选项加载后更新；未保存粉点只认它
const savedState = ref(JSON.parse(JSON.stringify(config)))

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
    require_specsub: !!rule.require_specsub,
  }))
}

// 未保存定位：字段→分区映射（数组集合比、数字数值比、规则深比）
const FIELD_SECTION = {
  enabled: 'basic', notify: 'basic', onlyonce: 'basic', scan_cron: 'basic',
  libraries: 'libraries',
  min_resolution: 'quality', require_codec: 'quality', min_bitrate_mbps: 'quality',
  min_channels: 'quality', require_hdr: 'quality', require_cnsub: 'quality',
  specsub_bonus: 'quality',
  max_movie_size_gb: 'quality', max_episode_size_gb: 'quality',
  min_audio_tracks: 'quality', require_subtitle: 'quality',
  category_rules: 'rules',
  wash_cron: 'wash', auto_wash_limit: 'wash', batch_wash_limit: 'wash',
  retry_window_days: 'wash', season_cap: 'wash', whole_season_wash: 'wash',
  max_candidates: 'wash', downloader: 'wash', save_path: 'wash',
}
const SECTION_LABELS = {
  basic: '基本设置', libraries: '扫描媒体库', quality: '画质要求',
  rules: '分类规则', wash: '洗版执行',
}
const sections = Object.keys(SECTION_LABELS).map(key => ({ key, label: SECTION_LABELS[key] }))
const advancedKeys = ['max_movie_size_gb', 'max_episode_size_gb', 'min_audio_tracks']

function eqVal(a, b) {
  if (Array.isArray(a) || Array.isArray(b)) {
    if (a?.some?.(v => v && typeof v === 'object') ||
        b?.some?.(v => v && typeof v === 'object')) {
      return JSON.stringify(normalizeRules(a)) === JSON.stringify(normalizeRules(b))
    }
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
const changedFields = computed(() => {
  const out = new Set()
  Object.keys(DEFAULTS).forEach(k => {
    if (!eqVal(config[k], savedState.value[k])) out.add(k)
  })
  return out
})
function isChanged(key) { return changedFields.value.has(key) }
function anyChanged(keys) { return keys.some(k => changedFields.value.has(k)) }
const changedSections = computed(() =>
  Object.keys(SECTION_LABELS).filter(sec =>
    [...changedFields.value].some(k => FIELD_SECTION[k] === sec)))
const changedSectionLabels = computed(() =>
  changedSections.value.map(sec => SECTION_LABELS[sec]))
const dirty = computed(() => changedFields.value.size > 0)
function sectionChanged(sec) { return changedSections.value.includes(sec) }
function isLibrarySelected(name) {
  return config.libraries.some(v => String(v) === String(name))
}
function isLibraryChanged(name) {
  const was = (savedState.value.libraries || []).some(v => String(v) === String(name))
  return was !== isLibrarySelected(name)
}
function isRuleChanged(idx) {
  const before = (savedState.value.category_rules || [])[idx]
  return JSON.stringify(before || null) !==
    JSON.stringify(normalizeRules([config.category_rules[idx]])[0] || null)
}

watch(section, async () => {
  await nextTick()
  navEl.value?.querySelector('.mwm-nav-on')
    ?.scrollIntoView({ inline: 'center', block: 'nearest', behavior: 'smooth' })
})

const unusedLibraries = computed(() => {
  const used = new Set(config.category_rules.map(rule => rule.library))
  return libraries.value.map(lib => lib.name).filter(name => !used.has(name))
})
const unknownLibraries = computed(() => {
  const known = new Set(libraries.value.map(l => String(l.name)))
  return config.libraries.filter(v => libraries.value.length && !known.has(String(v)))
})

function ruleLibraryOptions(rule) {
  const names = new Set([rule.library, ...unusedLibraries.value].filter(Boolean))
  return [...names].map(name => ({ title: name, value: name }))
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
    require_specsub: false,
  })
}

function toggleLibrary(name) {
  if (isLibrarySelected(name)) {
    config.libraries = config.libraries.filter(v => String(v) !== String(name))
  } else {
    config.libraries = [...config.libraries, name]
  }
}
function selectAllLibraries() {
  config.libraries = [...libraries.value.map(l => l.name), ...unknownLibraries.value]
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
    // 用户已开始改动时不让迟到的选项响应覆盖表单（旧版无条件覆盖）
    if (data.config && !dirty.value) {
      Object.keys(DEFAULTS).forEach(key => {
        if (data.config[key] !== undefined && data.config[key] !== null) {
          config[key] = data.config[key]
        }
      })
      config.libraries = [...(config.libraries || [])]
      config.category_rules = normalizeRules(config.category_rules)
      savedState.value = JSON.parse(JSON.stringify(config))
    }
  } catch (err) {
    error.value = err?.message || String(err)
  } finally {
    loading.value = false
  }
}

function reset() {
  Object.assign(config, JSON.parse(JSON.stringify(savedState.value)))
  error.value = ''
}

function saveConfig() {
  saving.value = true
  const payload = {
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
    specsub_bonus: config.specsub_bonus === '' || config.specsub_bonus === null ||
      config.specsub_bonus === undefined
      ? 80 : Math.min(200, Math.max(0, Number(config.specsub_bonus) || 0)),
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
  }
  emit('save', payload)
  // 规范化回写表单并更新基线：粉点清零、取消回到这次保存的值
  Object.keys(DEFAULTS).forEach(k => { config[k] = payload[k] })
  config.libraries = [...payload.libraries]
  config.category_rules = normalizeRules(payload.category_rules)
  savedState.value = JSON.parse(JSON.stringify(config))
  setTimeout(() => { saving.value = false }, 800)
}

onMounted(loadOptions)
</script>

<style scoped>

/* 设置页整体：宽屏用满宽度规整网格，与列表页同风格
   （12px 圆角、主题变量深浅色、tonal 区块），不再全堆左侧。
   注意：宿主控件覆盖必须用属性选择器 [class~="v-..."] 写，
   不能写 .v-... 类选择器——构建的 vuetify-filter 会删掉一切
   含 ".v-" 的规则，v1.2.6/1.2.7 的开关/输入框覆盖就是这样
   没进 dist，手机端标签被宿主布局挤成一字一行。 */
.mwm-config {
  width: 100%; max-width: 100%; min-width: 0; text-align: left;
  container-type: inline-size;
}
.mwm-config *, .mwm-config *::before, .mwm-config *::after { box-sizing: border-box; }
.mwm-config-card { border-radius: 12px; }
.mwm-config-toolbar {
  display: flex; align-items: center; gap: 8px; min-height: 56px;
  padding: 6px 8px 6px 16px; flex-wrap: nowrap;
  border-bottom: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
.mwm-config-heading { font-size: 18px; font-weight: 600; white-space: nowrap; }
.mwm-master-switch { flex: none; width: auto; }
.mwm-master-switch :deep([class~="v-selection-control"]) {
  flex-direction: row-reverse; gap: 8px; min-height: 40px;
}
.mwm-master-switch :deep([class~="v-label"]) {
  white-space: nowrap; font-size: 14px; opacity: 1;
}
.mwm-config-body { padding: 0; }
.mwm-layout { display: flex; align-items: stretch; }
.mwm-nav {
  width: 160px; flex: 0 0 160px; padding: 6px 0;
  border-right: 1px solid rgba(var(--v-theme-on-surface), 0.07);
  background: rgba(var(--v-theme-on-surface), 0.02);
}
.mwm-nav-group {
  padding: 8px 16px 3px; font-size: 10px; letter-spacing: 0.06em;
  color: rgba(var(--v-theme-on-surface), 0.45);
}
.mwm-nav-item {
  min-height: 40px; margin: 2px 8px; padding: 0 10px; width: calc(100% - 16px);
  display: flex; align-items: center; gap: 8px; border-radius: 8px;
  font-size: 13px; color: rgba(var(--v-theme-on-surface), 0.75);
  cursor: pointer; white-space: nowrap; border: 0; background: transparent;
  text-align: left;
}
.mwm-nav-on {
  background: rgba(var(--v-theme-primary), 0.10);
  color: rgba(var(--v-theme-on-surface), 0.92); font-weight: 600;
}
.mwm-dot {
  width: 6px; height: 6px; border-radius: 50%; margin-left: auto; flex: none;
  background: rgba(var(--v-theme-on-surface), 0.35);
}
/* 左菜单小点只表示未保存修改（粉色，与 Emby元数据翻译一致），不再表示启用状态 */
.mwm-dot-dirty {
  width: 8px; height: 8px; background: rgb(var(--v-theme-primary));
  box-shadow: 0 0 0 3px rgba(var(--v-theme-primary), 0.18);
}
/* 字段级未保存标记：标签小圆点 + 主色边框/左色条，改回原值自动消失 */
.mwm-changed :deep([class~="v-label"])::after {
  content: ""; display: inline-block; width: 6px; height: 6px; border-radius: 50%;
  background: rgb(var(--v-theme-primary)); margin-left: 6px; vertical-align: 2px;
}
.mwm-switch-rows .mwm-changed, .mwm-auto-panel .mwm-changed {
  box-shadow: inset 3px 0 0 rgb(var(--v-theme-primary)); border-radius: 4px;
}
.mwm-changed :deep([class~="v-field__outline"]) {
  color: rgba(var(--v-theme-primary), 0.8);
}
.mwm-mode-toggle.mwm-changed {
  outline: 2px dashed rgba(var(--v-theme-primary), 0.75); outline-offset: -2px;
}
.mwm-lib-changed {
  outline: 2px dashed rgba(var(--v-theme-primary), 0.75); outline-offset: -2px;
}
.mwm-main { flex: 1; min-width: 0; padding: 18px 20px; }
.mwm-section, .mwm-foot-note { max-width: 920px; }
.mwm-dirty { font-size: 12px; color: rgb(var(--v-theme-warning)); }
.mwm-config-actions {
  padding: 12px 16px; border-top: 1px solid rgba(var(--v-theme-on-surface), 0.09);
  position: sticky; bottom: 0; z-index: 3;
  background: rgb(var(--v-theme-surface));
}
.mwm-section {
  border-radius: 12px; margin-bottom: 12px;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.07);
  background: rgba(var(--v-theme-on-surface), 0.02);
}
.mwm-section :deep([class~="v-card-text"]) { padding: 18px 20px; }
.mwm-section-title {
  font-size: 14px; font-weight: 600; line-height: 1.3; margin-bottom: 10px;
  text-align: left;
}
.mwm-section-title-inline { margin-bottom: 0; }
.mwm-sub-title {
  font-size: 14px; font-weight: 700; line-height: 1.3;
  margin: 18px 0 10px; text-align: left;
}
.mwm-field-hint {
  font-size: 12px; line-height: 1.55; text-align: left;
  color: rgba(var(--v-theme-on-surface), 0.62);
}
.mwm-section-note { margin-top: 10px; }

/* 开关行：标签横排靠左、开关靠右，标签不许被挤成竖排。
   宿主会改 selection-control 方向/收缩，全部显式钉死。 */
.mwm-switch-rows { display: flex; flex-direction: column; }
.mwm-switch-rows > * { padding: 2px 14px; }
.mwm-switch-rows > * + * {
  border-top: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
.mwm-switch-row-hint { padding: 0 0 8px; }
/* width:100% 只限开关行内，顶栏总开关保持自然宽（否则撑满整行把
   标题/图标挤到下一行，顶栏变三行） */
.mwm-switch-rows :deep([class~="v-switch"]),
.mwm-auto-panel :deep([class~="v-switch"]) { width: 100%; min-width: 0; }
.mwm-switch-rows :deep([class~="v-selection-control"]),
.mwm-auto-panel :deep([class~="v-selection-control"]) {
  display: flex !important; flex-direction: row-reverse !important;
  align-items: center; justify-content: space-between;
  width: 100%; min-height: 44px;
}
.mwm-switch-rows :deep([class~="v-selection-control__wrapper"]),
.mwm-auto-panel :deep([class~="v-selection-control__wrapper"]) { flex: none; }
.mwm-switch-rows :deep([class~="v-switch"] [class~="v-label"]),
.mwm-auto-panel :deep([class~="v-switch"] [class~="v-label"]) {
  flex: 1 1 auto; min-width: 0; width: auto;
  white-space: normal; word-break: keep-all; overflow-wrap: normal;
  font-size: 14px; line-height: 1.35; opacity: 1; text-align: left;
  padding-inline-end: 12px;
}

/* 输入框等宽列 + 说明对齐；标签/提示不许竖排 */
.mwm-field-grid { display: grid; gap: 14px 20px; margin-top: 16px; align-items: start; }
.mwm-cron-grid { grid-template-columns: 300px minmax(0, 1fr); }
.mwm-limit-grid { grid-template-columns: 200px 200px minmax(0, 1fr); }
.mwm-advanced-grid { grid-template-columns: 200px 200px; margin-top: 0; }
.mwm-download-grid { grid-template-columns: minmax(0, 1fr) minmax(0, 2fr); }
.mwm-num-field[class~="v-text-field"] { width: 200px; max-width: 100%; }
.mwm-cron-field { width: 300px; max-width: 100%; }
.mwm-field-grid :deep([class~="v-text-field"]) { width: 100%; min-width: 0; }
.mwm-config :deep([class~="v-input__control"]),
.mwm-config :deep([class~="v-field"]) { width: 100%; min-width: 0; }
.mwm-config :deep([class~="v-text-field"] [class~="v-label"]) {
  white-space: nowrap; word-break: keep-all; max-width: 100%;
}
.mwm-config :deep([class~="v-field__input"]) { text-align: left; min-width: 0; }
.mwm-config :deep([class~="v-messages"]) { width: 100%; min-width: 0; }
.mwm-config :deep([class~="v-messages__message"]) {
  white-space: normal; word-break: normal; overflow-wrap: break-word;
  line-height: 1.5; text-align: left;
}
/* 静态标签在输入框上方（豆瓣/下载中心式），不用浮动标签压边框 */
.mwm-field { min-width: 0; }
.mwm-field-label {
  display: block; font-size: 13px; font-weight: 500; line-height: 1.35;
  margin-bottom: 6px; text-align: left;
  color: rgba(var(--v-theme-on-surface), 0.88);
}
.mwm-field.mwm-changed .mwm-field-label::after {
  content: ""; display: inline-block; width: 6px; height: 6px; border-radius: 50%;
  background: rgb(var(--v-theme-primary)); margin-left: 6px; vertical-align: 2px;
}
.mwm-field-desc { margin-top: 6px; }
/* 定时自动订阅子面板：开关+说明+上限收成一组，上限关时折叠成弱化一行 */
.mwm-auto-panel {
  min-width: 0; padding: 2px 14px 12px; border-radius: 12px;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.07);
  background: rgba(var(--v-theme-on-surface), 0.02);
}
.mwm-auto-panel .mwm-field-hint { margin-top: 0; }
.mwm-auto-limit { margin-top: 12px; width: 200px; max-width: 100%; }
.mwm-auto-limit-note {
  margin-top: 10px; padding-top: 10px; font-size: 12px; line-height: 1.5;
  color: rgba(var(--v-theme-on-surface), 0.45);
  border-top: 1px dashed rgba(var(--v-theme-on-surface), 0.12);
}
.mwm-auto-limit-note.mwm-changed-note { color: rgb(var(--v-theme-primary)); }
.mwm-auto-off :deep([class~="v-switch"] [class~="v-label"]) {
  color: rgba(var(--v-theme-on-surface), 0.75);
}
.mwm-field-note {
  font-size: 12px; line-height: 1.6; text-align: left; padding-top: 6px;
  color: rgba(var(--v-theme-on-surface), 0.62);
}
.mwm-limit-grid .mwm-field-note { padding-top: 26px; }

/* 三选一分段控件铺满容器、三等分；高度不许被宿主压扁重叠 */
.mwm-mode-toggle {
  display: flex; flex-direction: row; width: fit-content; max-width: 100%;
  height: auto !important; min-height: 40px; padding: 3px;
  border-radius: 11px; border: 1px solid rgba(var(--v-theme-on-surface), 0.07);
  background: rgba(var(--v-theme-on-surface), 0.02); overflow-x: auto;
  scrollbar-width: none;
}
.mwm-mode-toggle :deep([class~="v-btn"]) {
  flex: none; width: auto; min-width: 0;
  height: auto !important; min-height: 32px;
  white-space: nowrap; word-break: keep-all; line-height: 1.3;
  padding: 6px 14px; border: 0 !important; border-radius: 8px !important;
  font-size: 13px; letter-spacing: 0; text-transform: none;
}
.mwm-mode-toggle :deep([class~="v-btn--active"]) {
  background: rgba(var(--v-theme-on-surface), 0.06); font-weight: 600;
}
.mwm-mode-desc { margin: 10px 0 6px; }

/* 媒体库两列/多列卡片铺满 */
.mwm-lib-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(260px, 100%), 1fr));
  gap: 10px;
}
.mwm-lib-card {
  display: flex; align-items: center; gap: 6px; min-width: 0; cursor: pointer;
  padding: 8px 12px 8px 4px; border-radius: 12px;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.14);
  background: rgba(var(--v-theme-on-surface), 0.04);
}
.mwm-lib-selected {
  border-color: rgb(var(--v-theme-primary));
  background: rgba(var(--v-theme-primary), 0.10);
}
.mwm-lib-card :deep([class~="v-checkbox-btn"]) { flex: 0 0 auto; }
.mwm-lib-name {
  flex: 1; min-width: 0; font-size: 14px; text-align: left;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.mwm-foot-note {
  font-size: 12px; line-height: 1.6; padding: 2px 4px 6px;
  color: rgba(var(--v-theme-on-surface), 0.55);
}
.mwm-fold { margin-top: 8px; }
.mwm-fold summary {
  font-size: 12px; cursor: pointer; padding: 4px 0;
  color: rgba(var(--v-theme-on-surface), 0.62);
}
.mwm-fold .mwm-field-hint { padding: 2px 0 4px; }

/* 半屏降列 */
@media (max-width: 960px) {
  .mwm-limit-grid { grid-template-columns: 200px 200px; }
  .mwm-field-note { grid-column: 1 / -1; padding-top: 0; }
}
@container (max-width: 960px) {
  .mwm-limit-grid { grid-template-columns: 200px 200px; }
  .mwm-field-note { grid-column: 1 / -1; padding-top: 0; }
}
/* 手机/窄容器：全部单列，标签横排、开关靠右、输入满宽、
   三选一纵向三行不重叠 */
@media (max-width: 760px) {
  .mwm-layout { flex-direction: column; }
  .mwm-nav {
    width: 100%; flex: none; display: flex; overflow-x: auto;
    scrollbar-width: none; padding: 6px 10px; gap: 5px;
    mask-image: linear-gradient(to right, #000 calc(100% - 32px), transparent);
    -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 32px), transparent);
    border-right: 0;
    border-bottom: 1px solid rgba(var(--v-theme-on-surface), 0.07);
  }
  .mwm-nav-group { display: none; }
  .mwm-nav-item {
    flex: 0 0 auto; min-width: 96px; margin: 0; width: auto;
    justify-content: center;
  }
  .mwm-dot { margin-left: 2px; }
  .mwm-main { padding: 14px; }
  .mwm-config-heading { font-size: 16px; }
}
@media (max-width: 640px) {
  .mwm-config-actions { padding: 10px 12px; }
  .mwm-section :deep([class~="v-card-text"]) { padding: 14px; }
  .mwm-cron-grid, .mwm-download-grid,
  .mwm-limit-grid, .mwm-advanced-grid { grid-template-columns: minmax(0, 1fr); }
  .mwm-num-field[class~="v-text-field"], .mwm-cron-field { width: 100%; }
  .mwm-field-grid { gap: 12px; }
  .mwm-mode-toggle {
    width: 100%;
    mask-image: linear-gradient(to right, #000 calc(100% - 28px), transparent);
    -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 28px), transparent);
  }
}
@container (max-width: 760px) {
  .mwm-layout { flex-direction: column; }
  .mwm-nav {
    width: 100%; flex: none; display: flex; overflow-x: auto;
    scrollbar-width: none; padding: 6px 10px; gap: 5px;
    mask-image: linear-gradient(to right, #000 calc(100% - 32px), transparent);
    -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 32px), transparent);
    border-right: 0;
    border-bottom: 1px solid rgba(var(--v-theme-on-surface), 0.07);
  }
  .mwm-nav-group { display: none; }
  .mwm-nav-item {
    flex: 0 0 auto; min-width: 96px; margin: 0; width: auto;
    justify-content: center;
  }
  .mwm-dot { margin-left: 2px; }
  .mwm-main { padding: 14px; }
}
@container (max-width: 640px) {
  .mwm-config-actions { padding: 10px 12px; }
  .mwm-section :deep([class~="v-card-text"]) { padding: 14px; }
  .mwm-cron-grid, .mwm-download-grid,
  .mwm-limit-grid, .mwm-advanced-grid { grid-template-columns: minmax(0, 1fr); }
  .mwm-num-field[class~="v-text-field"], .mwm-cron-field { width: 100%; }
  .mwm-field-grid { gap: 12px; }
  .mwm-mode-toggle {
    width: 100%;
    mask-image: linear-gradient(to right, #000 calc(100% - 28px), transparent);
    -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 28px), transparent);
  }
}

/* 洗版特有：分区副标题/头行、媒体库类型、规则卡、折叠子区、弱化态 */
.mwm-sec-sub { margin: 2px 0 10px; }
.mwm-sec-head > div:first-child { flex: 1; min-width: 0; }
.mwm-sec-head .mwm-sec-sub { margin-bottom: 0; }
.mwm-sec-head {
  display: flex; align-items: flex-start; justify-content: space-between;
  gap: 12px; flex-wrap: wrap; margin-bottom: 10px;
}
.mwm-headbtns { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.mwm-empty {
  padding: 22px 10px; text-align: center; font-size: 12.5px;
  color: rgba(var(--v-theme-on-surface), 0.65);
}
.mwm-lib-type {
  flex: none; font-size: 11px;
  color: rgba(var(--v-theme-on-surface), 0.55);
}
.mwm-quality-grid, .mwm-rule-grid {
  grid-template-columns: repeat(auto-fit, minmax(min(200px, 100%), 1fr));
}
.mwm-switch-block { margin-top: 10px; }
.mwm-rule-card {
  border: 1px solid rgba(var(--v-theme-on-surface), 0.07); border-radius: 12px;
  background: rgba(var(--v-theme-on-surface), 0.02);
  padding: 14px 16px; margin-bottom: 12px;
}
.mwm-rule-head {
  display: flex; align-items: flex-end; gap: 12px; flex-wrap: wrap;
}
.mwm-rule-lib { flex: 1 1 220px; max-width: 360px; }
.mwm-rule-switch { flex: none; }
.mwm-dim { opacity: 0.55; }
.mwm-fold { margin-top: 14px; border-top: 1px solid rgba(var(--v-theme-on-surface), 0.07); padding-top: 6px; }
.mwm-fold-head {
  display: flex; align-items: center; gap: 10px; width: 100%; border: 0;
  background: transparent; cursor: pointer; padding: 8px 2px;
  text-align: left; color: inherit; font-family: inherit;
}
.mwm-fold-title { font-size: 13px; font-weight: 600; color: rgba(var(--v-theme-on-surface), 0.9); }
.mwm-markdot {
  display: inline-block; width: 7px; height: 7px; border-radius: 50%;
  background: rgb(var(--v-theme-primary)); flex: none;
}
.mwm-fold-arrow {
  margin-left: auto; font-size: 18px; line-height: 1;
  color: rgba(var(--v-theme-on-surface), 0.65); transition: transform 0.15s;
}
.mwm-fold-arrow.open { transform: rotate(90deg); }
.mwm-fold-body { padding: 4px 2px 6px; }
@media (max-width: 640px) {
  .mwm-quality-grid, .mwm-rule-grid { grid-template-columns: minmax(0, 1fr); }
  .mwm-rule-lib { max-width: none; }
  .mwm-lib-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
  .mwm-lib-type { display: none; }
}
@container (max-width: 640px) {
  .mwm-quality-grid, .mwm-rule-grid { grid-template-columns: minmax(0, 1fr); }
  .mwm-rule-lib { max-width: none; }
  .mwm-lib-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
  .mwm-lib-type { display: none; }
}

</style>
