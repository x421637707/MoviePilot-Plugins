<template>
  <div class="lwa-page">
    <v-card variant="flat">
      <v-card-title class="d-flex align-center flex-wrap ga-2">
        媒体库洗版体检
        <v-chip size="small" variant="tonal" :color="stateColor">
          {{ stateText }}
        </v-chip>
        <v-spacer />
        <v-btn variant="text" prepend-icon="mdi-refresh" :loading="loading" @click="loadReport">刷新</v-btn>
        <v-btn v-if="props.show_switch" variant="text" prepend-icon="mdi-cog-outline" @click="goSettings">插件设置</v-btn>
        <v-btn
          v-if="scanning"
          color="warning"
          variant="tonal"
          prepend-icon="mdi-close"
          :loading="cancelling"
          @click="cancelScan"
        >
          取消体检
        </v-btn>
        <v-btn
          v-else
          color="primary"
          prepend-icon="mdi-stethoscope"
          :loading="starting"
          @click="startScan"
        >
          立即体检
        </v-btn>
        <v-btn icon variant="text" @click="notifyClose">
          <v-icon>mdi-close</v-icon>
        </v-btn>
      </v-card-title>
      <v-card-text>
        <v-alert v-if="error" type="error" variant="tonal" class="mb-4">{{ error }}</v-alert>

        <div v-if="scanning" class="mb-3">
          <v-progress-linear :indeterminate="scanPercent === 0" :model-value="scanPercent" color="primary" class="mb-2" />
          <div class="text-caption text-medium-emphasis">
            {{ scanJob?.current_library ? `正在体检 ${scanJob.current_library}：` : '正在体检：' }}
            已体检 {{ scanJob?.processed || 0 }} 个文件
            <template v-if="scanJob?.elapsed_seconds"> · 已耗时 {{ Math.round(scanJob.elapsed_seconds) }} 秒</template>
          </div>
        </div>

        <v-alert v-if="scanFailed" type="error" variant="tonal" class="mb-4">
          体检失败：{{ scanJob?.error || '未知原因' }}
          <template #append>
            <v-btn size="small" variant="tonal" @click="startScan">重试</v-btn>
          </template>
        </v-alert>

        <v-alert v-if="scanCancelled" type="warning" variant="tonal" density="compact" class="mb-4">
          体检已取消，已扫部分已保留，未完成的媒体库请重新体检。
        </v-alert>

        <v-alert v-if="wash && configStale" type="warning" variant="tonal" density="compact" class="mb-4">
          配置已变更，上次体检结果可能已过期，建议重新体检。
          <template #append>
            <v-btn size="small" variant="tonal" @click="startScan">重新体检</v-btn>
          </template>
        </v-alert>

        <v-alert v-if="wash?.truncated" type="warning" variant="tonal" density="compact" class="mb-4">
          本次体检因 5000 条上限被截断，部分媒体库未完成，结果不完整，建议分库体检。
        </v-alert>

        <div v-if="wash" class="mb-3">
          <v-row dense>
            <v-col v-for="stat in summaryStats" :key="stat.label" cols="6" sm="3">
              <v-card variant="tonal" class="pa-3 text-center">
                <div class="text-h6" :class="stat.color ? `text-${stat.color}` : ''">{{ stat.value }}</div>
                <div class="text-caption text-medium-emphasis">{{ stat.label }}</div>
              </v-card>
            </v-col>
          </v-row>
          <div class="text-caption text-medium-emphasis mt-2">
            体检完成 {{ wash.scanned_at }} · 耗时 {{ wash.duration_seconds }} 秒 · 共 {{ wash.total }} 个文件
          </div>
        </div>

        <v-alert v-if="!wash && !scanning" type="info" variant="tonal">
          还没有体检结果，点击「立即体检」开始。体检只读取媒体库信息，不改动任何文件。
        </v-alert>

        <template v-if="wash">
          <div class="d-flex align-center flex-wrap ga-2 mb-2">
            <v-text-field
              v-model="searchText"
              label="搜索标题"
              density="compact"
              variant="outlined"
              hide-details
              clearable
              style="max-width: 240px"
            />
            <v-select
              v-model="libraryFilter"
              :items="libraryFilterOptions"
              label="媒体库"
              density="compact"
              variant="outlined"
              hide-details
              style="max-width: 200px"
            />
            <v-spacer />
            <v-btn
              size="small"
              variant="tonal"
              color="primary"
              prepend-icon="mdi-magnify"
              :disabled="!selectedUnits.length || searchingAll"
              :loading="searchingAll"
              @click="searchSelected"
            >
              为已选找候选
            </v-btn>
            <v-btn
              size="small"
              variant="tonal"
              color="primary"
              prepend-icon="mdi-magnify"
              :disabled="!washableUnits.length || searchingAll"
              :loading="searchingAll"
              @click="searchAll"
            >
              为全部找候选
            </v-btn>
            <v-btn
              size="small"
              color="primary"
              prepend-icon="mdi-send"
              :disabled="!selectedSubmissions.length"
              :loading="submittingBatch"
              @click="submitSelected"
            >
              提交已选（{{ selectedSubmissions.length }}）
            </v-btn>
          </div>

          <v-table v-if="pagedUnits.length" density="compact" class="lwa-table">
            <thead>
              <tr>
                <th style="width: 44px"></th>
                <th>标题</th>
                <th style="width: 110px">库</th>
                <th style="width: 130px">档位</th>
                <th style="width: 110px">特效</th>
                <th style="width: 110px">候选</th>
                <th style="width: 120px">操作</th>
              </tr>
            </thead>
            <tbody>
              <template v-for="unit in pagedUnits" :key="unit.key">
                <tr>
                  <td>
                    <v-checkbox-btn
                      v-model="selectedUnits"
                      :value="unit.key"
                      density="compact"
                      :disabled="unit.submitted"
                    />
                  </td>
                  <td>
                    <div class="font-weight-medium">
                      {{ unit.title }}<span v-if="unit.year">（{{ unit.year }}）</span>
                      <v-chip v-if="unit.kind === 'season'" size="x-small" color="primary" variant="tonal" class="ml-1">
                        {{ unit.episodeTotal }} 集
                      </v-chip>
                      <v-chip v-if="unit.missingEpisodes?.length" size="x-small" color="error" variant="tonal" class="ml-1">
                        缺 {{ formatMissing(unit.missingEpisodes) }}
                      </v-chip>
                    </div>
                    <div v-if="unit.washReason" class="text-caption text-warning">{{ unit.washReason }}</div>
                    <div v-if="unit.kind === 'movie'" class="text-caption text-medium-emphasis text-truncate" style="max-width: 380px">
                      {{ unit.fileName }}
                    </div>
                  </td>
                  <td class="text-caption">
                    {{ unit.library }}
                    <div v-if="unit.ruleGroup" class="text-medium-emphasis">{{ unit.ruleGroup }}</div>
                  </td>
                  <td>
                    <v-chip v-if="unit.currentLevel > 0" size="small" :color="unit.submitted ? 'success' : 'warning'" variant="tonal">
                      {{ unit.currentLevel }}/{{ unit.targetLevel }}
                    </v-chip>
                    <v-chip v-else size="small" color="grey" variant="tonal">未判定</v-chip>
                    <div class="text-caption text-medium-emphasis">目标最高档</div>
                  </td>
                  <td class="text-caption">
                    <template v-if="unit.kind === 'season'">
                      {{ unit.belowTopCount }} 集低档<span v-if="unit.missingEpisodes?.length"> · 缺 {{ unit.missingEpisodes.length }} 集</span>
                    </template>
                    <template v-else>
                      <v-chip v-if="unit.specsub" size="x-small" color="teal" variant="tonal" class="mr-1">特效</v-chip>
                      <v-chip v-if="unit.cnsub" size="x-small" color="blue" variant="tonal">中字</v-chip>
                      <span v-if="!unit.specsub && !unit.cnsub" class="text-medium-emphasis">—</span>
                    </template>
                  </td>
                  <td>
                    <v-chip size="x-small" variant="tonal" :color="candidateChipColor(unit)">
                      {{ candidateChipText(unit) }}
                    </v-chip>
                    <v-chip v-if="unit.submitted" size="x-small" color="success" variant="tonal" class="ml-1">已提交</v-chip>
                  </td>
                  <td>
                    <v-btn
                      size="small"
                      variant="text"
                      color="primary"
                      :loading="searchingUnits.has(unit.key)"
                      :disabled="unit.submitted"
                      @click="searchCandidates([unit.key])"
                    >
                      找候选
                    </v-btn>
                    <v-btn size="small" variant="text" @click="toggleExpand(unit.key)">
                      {{ expandedUnits.has(unit.key) ? '收起' : '展开' }}
                    </v-btn>
                  </td>
                </tr>
                <tr v-if="expandedUnits.has(unit.key)">
                  <td colspan="7" class="bg-surface-variant">
                    <div class="py-2">
                      <div v-if="unit.kind === 'season'" class="mb-2">
                        <div class="text-subtitle-2 mb-1">各集明细</div>
                        <div
                          v-for="episode in unit.episodes"
                          :key="episode.id"
                          class="d-flex flex-wrap ga-2 text-caption mb-1"
                        >
                          <span class="font-weight-medium">S{{ String(unit.season).padStart(2, '0') }}E{{ String(episode.episode).padStart(2, '0') }}</span>
                          <span>{{ episode.status === 'matched' ? `${episode.level}/${episode.max_level} 档` : statusText(episode.status) }}</span>
                          <span v-if="episode.spec.cnsub" class="text-blue">中字<span v-if="episode.spec.cnsub_source === 'audio'">（音轨豁免）</span><span v-else-if="episode.spec.cnsub_source === 'library'">（国产库兜底）</span></span>
                          <span v-if="episode.spec.specsub" class="text-teal">特效</span>
                          <span v-else class="text-warning">无特效</span>
                          <span class="text-medium-emphasis">{{ [episode.spec.resolution, episode.spec.source, episode.spec.dynamic_range, episode.spec.audio].filter(Boolean).join(' / ') }}</span>
                          <span v-if="episode.reason" class="text-medium-emphasis">{{ episode.reason }}</span>
                        </div>
                      </div>
                      <div v-else class="mb-2 text-caption">
                        <span class="font-weight-medium">规格：</span>
                        {{ [unit.spec?.resolution, unit.spec?.source, unit.spec?.video, unit.spec?.dynamic_range, unit.spec?.audio].filter(Boolean).join(' / ') || '—' }}
                        <span v-if="unit.spec?.specsub_titles?.length" class="ml-2">
                          特效字幕：{{ unit.spec.specsub_titles.join('、') }}
                        </span>
                        <span v-if="unit.reason" class="ml-2 text-medium-emphasis">{{ unit.reason }}</span>
                      </div>

                      <div class="mb-1">
                        <span class="text-subtitle-2">候选</span>
                        <span v-if="candidateGroups[unit.key]?.error" class="text-caption text-warning ml-2">
                          {{ candidateGroups[unit.key].error }}
                        </span>
                      </div>
                      <div v-if="!candidateGroups[unit.key]" class="text-caption text-medium-emphasis mb-2">
                        还没搜索候选，点「找候选」按{{ unit.kind === 'season' ? '季' : '部' }}搜索一次。
                      </div>
                      <div v-else-if="!candidateGroups[unit.key].candidates.length" class="text-caption text-medium-emphasis mb-2">
                        没有搜索到候选资源，可稍后重试或检查站点与规则组配置。
                      </div>
                      <v-radio-group
                        v-else
                        v-model="chosenCandidate[unit.key]"
                        hide-details
                        density="compact"
                        class="mb-2"
                      >
                        <div
                          v-for="candidate in candidateGroups[unit.key].candidates"
                          :key="candidate.id"
                          class="d-flex align-start ga-2 mb-2"
                        >
                          <v-radio :value="candidate.id" :disabled="!candidate.upgrade" density="compact" />
                          <div class="flex-grow-1">
                            <div class="text-body-2">{{ candidate.title }}</div>
                            <div class="text-caption text-medium-emphasis">
                              {{ candidate.site_name }} · {{ candidate.size_gb }} GB · 做种 {{ candidate.seeders }}
                            </div>
                            <div class="mt-1">
                              <v-chip size="x-small" :color="candidate.status === 'matched' ? 'primary' : 'grey'" variant="tonal" class="mr-1">
                                {{ candidate.status === 'matched' ? `${candidate.level}/${candidate.max_level} 档` : statusText(candidate.status) }}
                              </v-chip>
                              <v-chip v-if="candidate.upgrade" size="x-small" color="success" variant="tonal" class="mr-1">可升级</v-chip>
                              <v-chip v-else size="x-small" color="grey" variant="tonal" class="mr-1">不高于当前</v-chip>
                              <v-chip v-if="candidate.free" size="x-small" color="purple" variant="tonal" class="mr-1">免费</v-chip>
                              <v-chip v-if="candidate.specsub" size="x-small" color="teal" variant="tonal" class="mr-1">特效</v-chip>
                              <v-chip v-if="candidate.cnsub" size="x-small" color="blue" variant="tonal">中字</v-chip>
                            </div>
                          </div>
                        </div>
                      </v-radio-group>
                      <div class="d-flex align-center ga-2">
                        <v-btn
                          size="small"
                          color="primary"
                          variant="tonal"
                          :disabled="!chosenCandidate[unit.key] || unit.submitted"
                          :loading="submittingUnit === unit.key"
                          @click="submitUnit(unit)"
                        >
                          提交本{{ unit.kind === 'season' ? '季' : '部' }}
                        </v-btn>
                        <span v-if="unit.submitted" class="text-caption text-success">
                          已提交{{ unit.submittedCount ? ` ${unit.submittedCount} 集` : '' }}，下载完成后由 MoviePilot 自动整理入库
                        </span>
                        <span v-if="submitErrors[unit.key]" class="text-caption text-error">{{ submitErrors[unit.key] }}</span>
                      </div>
                    </div>
                  </td>
                </tr>
              </template>
            </tbody>
          </v-table>
          <v-alert v-else type="info" variant="tonal" density="compact">
            当前筛选下没有可洗版的条目，全部文件已达标或未判定。
          </v-alert>

          <v-pagination
            v-if="pageCount > 1"
            v-model="page"
            :length="pageCount"
            density="compact"
            class="mt-2"
          />

          <v-expansion-panels variant="accordion" class="mt-4">
            <v-expansion-panel>
              <v-expansion-panel-title>已达标清单（{{ doneCount }}）</v-expansion-panel-title>
              <v-expansion-panel-text>
                <div class="text-caption text-medium-emphasis mb-2">已达标指已是最高档的文件。</div>
                <div v-if="!doneItems.length" class="text-caption text-medium-emphasis">暂无已达标文件。</div>
                <div v-for="item in doneItems.slice(0, 100)" :key="item.id" class="text-caption mb-1">
                  {{ item.title }} · {{ item.library }} · {{ item.level }}/{{ item.max_level }} 档 · 特效
                </div>
                <div v-if="doneItems.length > 100" class="text-caption text-medium-emphasis">仅显示前 100 条。</div>
              </v-expansion-panel-text>
            </v-expansion-panel>
            <v-expansion-panel>
              <v-expansion-panel-title>未判定清单（{{ unknownItems.length }}）</v-expansion-panel-title>
              <v-expansion-panel-text>
                <div v-if="unknownItems.length" class="text-caption text-warning mb-2">
                  其中 {{ unknownNoCnsub }} 个未检测到中字，{{ unknownItems.length - unknownNoCnsub }} 个有中字但未命中任何档位。
                </div>
                <div v-if="!unknownItems.length" class="text-caption text-medium-emphasis">暂无未判定文件。</div>
                <div v-for="item in unknownItems.slice(0, 100)" :key="item.id" class="text-caption mb-1">
                  {{ item.title }} · {{ item.library }} · {{ statusText(item.status) }}
                  <span v-if="item.reason" class="text-medium-emphasis">（{{ item.reason }}）</span>
                </div>
                <div v-if="unknownItems.length > 100" class="text-caption text-medium-emphasis">仅显示前 100 条。</div>
              </v-expansion-panel-text>
            </v-expansion-panel>
            <v-expansion-panel>
              <v-expansion-panel-title>提示（{{ wash.errors.length }}）</v-expansion-panel-title>
              <v-expansion-panel-text>
                <div v-if="!wash.errors.length" class="text-caption text-medium-emphasis">本次体检没有提示。</div>
                <div v-for="(line, index) in wash.errors" :key="index" class="text-caption mb-1">{{ line }}</div>
              </v-expansion-panel-text>
            </v-expansion-panel>
          </v-expansion-panels>
        </template>
      </v-card-text>
    </v-card>
  </div>
</template>

<script setup>
import { computed, inject, onMounted, onUnmounted, ref, watch } from 'vue'

const props = defineProps({
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: '' },
  sourcePluginId: { type: String, default: '' },
  // 宿主是否允许本页切换到插件设置（数据弹窗默认 true）
  show_switch: { type: Boolean, default: true },
})

const emit = defineEmits(['action', 'switch', 'close'])

const toast = inject('moviepilot:toast', null)
const hostConfirm = inject('moviepilot:confirm', null)

const loading = ref(false)
const starting = ref(false)
const cancelling = ref(false)
const searchingAll = ref(false)
const submittingBatch = ref(false)
const submittingUnit = ref('')
const error = ref('')
const report = ref(null)
const scanJob = ref(null)
const configStale = ref(false)
const searchText = ref('')
const libraryFilter = ref('all')
const page = ref(1)
const pageSize = 50
const selectedUnits = ref([])
const expandedUnits = ref(new Set())
const searchingUnits = ref(new Set())
const candidateGroups = ref({})
const chosenCandidate = ref({})
const submitErrors = ref({})

let timer = null

const STATUS_TEXT = {
  matched: '已判定',
  unmatched: '未命中',
  unsupported: '暂不支持',
  error: '判定失败',
  missing: '规则组不存在',
}

const wash = computed(() => report.value?.report || null)
const scanning = computed(() => scanJob.value?.state === 'scanning')
const scanFailed = computed(() => scanJob.value?.state === 'failed')
const scanCancelled = computed(() => scanJob.value?.state === 'cancelled')
const scanPercent = computed(() => scanJob.value?.percent || 0)

const stateColor = computed(() => {
  if (scanning.value) return 'warning'
  if (scanFailed.value) return 'error'
  if (scanCancelled.value) return 'warning'
  return 'primary'
})

const stateText = computed(() => {
  if (scanning.value) return '体检进行中'
  if (scanFailed.value) return '体检失败'
  if (scanCancelled.value) return '体检已取消'
  if (wash.value) return '体检完成'
  return '就绪'
})

/** 可洗版的电影条目：只看是否满足规则组的档位需求，即已判定且低于最高档。 */
function isWashableItem(item) {
  return item.media_type === 'movie'
    && item.status === 'matched'
    && item.level < item.max_level
}

/** 报告主视图：电影按部、剧集按季，统一成展示单元。 */
const washableUnits = computed(() => {
  if (!wash.value) return []
  const units = []
  for (const item of wash.value.items || []) {
    if (!isWashableItem(item)) continue
    units.push({
      key: item.id,
      kind: 'movie',
      title: item.title,
      year: item.year,
      library: item.library,
      ruleGroup: item.rule_group,
      currentLevel: item.level,
      targetLevel: item.max_level,
      washReason: item.wash_reason || '',
      reason: item.reason || '',
      specsub: !!item.spec?.specsub,
      cnsub: !!item.spec?.cnsub,
      spec: item.spec,
      fileName: item.file_name || '',
      submitted: !!item.submitted,
      submittedCount: 0,
      episodes: [],
      season: 0,
      belowTopCount: 0,
      noSpecsubCount: 0,
      episodeTotal: 0,
    })
  }
  for (const season of wash.value.seasons || []) {
    if (!season.washable_episodes?.length) continue
    units.push({
      key: season.key,
      kind: 'season',
      title: `${season.title} S${String(season.season).padStart(2, '0')}`,
      year: season.year,
      library: season.library,
      ruleGroup: season.rule_group,
      currentLevel: season.current_level,
      targetLevel: season.target_level,
      washReason: season.wash_reason || '',
      reason: '',
      specsub: false,
      cnsub: false,
      spec: null,
      fileName: '',
      submitted: season.candidate_status === 'submitted',
      submittedCount: season.submitted_count || 0,
      episodes: season.episodes || [],
      season: season.season,
      belowTopCount: season.below_top_count || 0,
      noSpecsubCount: season.no_specsub_count || 0,
      missingEpisodes: season.missing_episodes || [],
      episodeTotal: season.episode_total || 0,
      washableEpisodes: season.washable_episodes || [],
    })
  }
  units.sort((a, b) => (a.library + a.title).localeCompare(b.library + b.title, 'zh-CN'))
  return units
})

const doneItems = computed(() => {
  if (!wash.value) return []
  return (wash.value.items || []).filter(item =>
    item.status === 'matched' && item.level >= item.max_level,
  )
})

const doneCount = computed(() => doneItems.value.length)

const unknownItems = computed(() => {
  if (!wash.value) return []
  return (wash.value.items || []).filter(item => item.status !== 'matched')
})

const unknownNoCnsub = computed(() =>
  unknownItems.value.filter(item => !item.spec?.cnsub).length,
)

/** 缺集集号格式化：[3, 5] -> "E03、E05"，超过 5 个加省略号。 */
function formatMissing(episodes) {
  const shown = (episodes || []).slice(0, 5)
    .map(n => `E${String(n).padStart(2, '0')}`).join('、')
  return (episodes || []).length > 5 ? `${shown}…` : shown
}

const submittedCount = computed(() => {
  if (!wash.value) return 0
  const seasons = (wash.value.seasons || []).filter(s => s.candidate_status === 'submitted').length
  const movies = (wash.value.items || []).filter(i => i.media_type === 'movie' && i.submitted).length
  return seasons + movies
})

/** 摘要数字卡片：可洗版 / 已达标 / 未判定 / 已提交。 */
const summaryStats = computed(() => {
  if (!wash.value) return []
  return [
    { label: '可洗版（部/季）', value: wash.value.washable_count, color: 'warning' },
    { label: '已达标（个文件）', value: doneCount.value, color: 'success' },
    { label: '未判定（个文件）', value: wash.value.unknown, color: '' },
    { label: '已提交（部/季）', value: submittedCount.value, color: 'primary' },
  ]
})

const libraryFilterOptions = computed(() => {
  const libs = [...new Set((wash.value?.libraries || []))]
  return [{ title: '全部媒体库', value: 'all' }, ...libs.map(name => ({ title: name, value: name }))]
})

const filteredUnits = computed(() => {
  const text = (searchText.value || '').trim()
  return washableUnits.value.filter(unit => {
    if (libraryFilter.value !== 'all' && unit.library !== libraryFilter.value) return false
    if (text && !unit.title.includes(text)) return false
    return true
  })
})

const pageCount = computed(() => Math.max(1, Math.ceil(filteredUnits.value.length / pageSize)))

const pagedUnits = computed(() => {
  const start = (page.value - 1) * pageSize
  return filteredUnits.value.slice(start, start + pageSize)
})

watch([searchText, libraryFilter], () => { page.value = 1 })

/** 已选且已挑好候选的待提交项（每单元一个候选）。 */
const selectedSubmissions = computed(() =>
  selectedUnits.value
    .map(key => ({ key, candidateId: chosenCandidate.value[key] }))
    .filter(entry => entry.candidateId),
)

function statusText(status) {
  return STATUS_TEXT[status] || status || '未知'
}

function candidateChipText(unit) {
  if (unit.submitted) return '已提交'
  const group = candidateGroups.value[unit.key]
  if (searchingUnits.value.has(unit.key)) return '搜索中'
  if (!group) return '未搜索'
  if (group.error) return '搜索失败'
  const upgrades = (group.candidates || []).filter(c => c.upgrade).length
  return upgrades ? `${upgrades} 个可升级候选` : '暂无候选'
}

function candidateChipColor(unit) {
  if (unit.submitted) return 'success'
  const group = candidateGroups.value[unit.key]
  if (!group) return 'grey'
  if (group.error) return 'error'
  const upgrades = (group.candidates || []).filter(c => c.upgrade).length
  return upgrades ? 'primary' : 'grey'
}

function toggleExpand(key) {
  const next = new Set(expandedUnits.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  expandedUnits.value = next
}

/** 把接口返回的统一信封拆开，同时保留 success 与 message 供调用方判断。 */
function callResult(response) {
  if (response && typeof response === 'object' && 'success' in response && 'data' in response) {
    return { ok: !!response.success, message: response.message || '', data: response.data }
  }
  return { ok: true, message: '', data: response }
}

function requireApi() {
  if (!props.api || typeof props.api.get !== 'function') {
    error.value = '本地预览：无宿主 API，无法读取体检结果'
    return false
  }
  return true
}

/** 读取最近一次体检结果与任务状态；扫描进行中时进入轮询。 */
async function loadReport() {
  if (!requireApi()) return
  loading.value = true
  error.value = ''
  try {
    const { data } = callResult(await props.api.get(`plugin/${props.pluginId}/report`))
    report.value = data || {}
    scanJob.value = data?.scan_job || null
    configStale.value = !!data?.config_stale
    if (scanJob.value?.state === 'scanning') startPolling()
    else stopPolling()
  } catch (err) {
    error.value = err?.message || String(err)
  } finally {
    loading.value = false
  }
}

/** 体检进行中时每 2 秒刷新一次任务状态。 */
function startPolling() {
  if (timer) return
  timer = setInterval(loadReport, 2000)
}

/** 停止进度轮询。 */
function stopPolling() {
  if (timer) {
    clearInterval(timer)
    timer = null
  }
}

/** 触发一次立即体检，成功后立即进入扫描中状态。 */
async function startScan() {
  if (!requireApi()) return
  starting.value = true
  error.value = ''
  try {
    const { ok, message } = callResult(await props.api.post(`plugin/${props.pluginId}/scan`, {}))
    if (ok) {
      toast?.success?.('已开始体检')
      startPolling()
      await loadReport()
    } else {
      error.value = message || '无法开始体检'
    }
  } catch (err) {
    error.value = err?.message || String(err)
  } finally {
    starting.value = false
  }
}

/** 取消正在进行的体检。 */
async function cancelScan() {
  if (!requireApi()) return
  cancelling.value = true
  try {
    const { ok, message, data } = callResult(await props.api.post(`plugin/${props.pluginId}/scan/cancel`, {}))
    if (ok) {
      if (data) scanJob.value = data
      toast?.info?.('已请求取消体检')
    } else {
      toast?.error?.(message || '取消失败')
    }
    await loadReport()
  } catch (err) {
    error.value = err?.message || String(err)
  } finally {
    cancelling.value = false
  }
}

/** 为指定展示单元搜索候选，一季只发一次请求，完成后就地更新该行。 */
async function searchCandidates(unitKeys) {
  if (!requireApi() || !unitKeys.length) return
  unitKeys.forEach(key => searchingUnits.value = new Set([...searchingUnits.value, key]))
  error.value = ''
  try {
    const { ok, message, data } = callResult(
      await props.api.post(`plugin/${props.pluginId}/candidates`, { item_ids: unitKeys }),
    )
    if (!ok) {
      error.value = message || '搜索候选失败'
      return
    }
    const found = Array.isArray(data?.groups) ? data.groups : []
    found.forEach(group => {
      candidateGroups.value = { ...candidateGroups.value, [group.item_id]: group }
      if (!chosenCandidate.value[group.item_id]) {
        const first = (group.candidates || []).find(c => c.upgrade)
        if (first) chosenCandidate.value = { ...chosenCandidate.value, [group.item_id]: first.id }
      }
      expandedUnits.value = new Set([...expandedUnits.value, group.item_id])
    })
    if (!found.length) toast?.warning?.('没有搜索到候选资源')
  } catch (err) {
    error.value = err?.message || String(err)
  } finally {
    unitKeys.forEach(key => {
      const next = new Set(searchingUnits.value)
      next.delete(key)
      searchingUnits.value = next
    })
  }
}

/** 为已勾选的单元逐个找候选；找到可升级候选后自动挑第一个，提交数随之更新。 */
async function searchSelected() {
  const keys = selectedUnits.value.filter(key => {
    const unit = findUnit(key)
    return unit && !unit.submitted
  })
  if (!keys.length) return
  searchingAll.value = true
  try {
    for (const key of keys) {
      await searchCandidates([key])
    }
    toast?.success?.('已选候选搜索完成')
  } finally {
    searchingAll.value = false
  }
}

/** 为全部可洗版单元逐个找候选，每完成一季就地更新状态。 */
async function searchAll() {
  searchingAll.value = true
  try {
    for (const unit of washableUnits.value) {
      if (unit.submitted) continue
      await searchCandidates([unit.key])
    }
    toast?.success?.('全部候选搜索完成')
  } finally {
    searchingAll.value = false
  }
}

/** 调用宿主确认弹窗；取不到确认一律按未确认处理。 */
async function askConfirm(title, content) {
  if (typeof hostConfirm !== 'function') {
    toast?.error?.('当前宿主不支持确认弹窗，已取消提交')
    return false
  }
  try {
    return (await hostConfirm({
      type: 'warn',
      title,
      content,
      confirmText: '确认提交',
      cancelText: '取消',
    })) === true
  } catch {
    return false
  }
}

function findUnit(key) {
  return washableUnits.value.find(unit => unit.key === key)
}

/** 提交单个展示单元的已选候选，提交前必须获得用户明确确认。 */
async function submitUnit(unit) {
  const candidateId = chosenCandidate.value[unit.key]
  if (!candidateId) return
  const group = candidateGroups.value[unit.key]
  const candidate = group?.candidates?.find(entry => entry.id === candidateId)
  if (!candidate) return
  const episodesText = unit.kind === 'season'
    ? `（第 ${unit.washableEpisodes.join('、')} 集）`
    : ''
  const confirmed = await askConfirm(
    '确认提交洗版下载',
    `将提交「${unit.title}${episodesText}」的候选「${candidate.title}」到 MoviePilot 下载，下载完成后由宿主自动整理入库。`,
  )
  if (!confirmed) {
    toast?.info?.('已取消提交')
    return
  }
  submittingUnit.value = unit.key
  submitErrors.value = { ...submitErrors.value, [unit.key]: '' }
  try {
    const { ok, data } = callResult(await props.api.post(`plugin/${props.pluginId}/submit`, {
      item_id: unit.key,
      candidate_id: candidateId,
      episodes: unit.kind === 'season' ? [...unit.washableEpisodes] : [],
      confirmed: true,
    }))
    if (ok && data?.submitted) {
      toast?.success?.('已提交，MoviePilot 将自动整理入库')
      selectedUnits.value = selectedUnits.value.filter(key => key !== unit.key)
      await loadReport()
    } else {
      submitErrors.value = { ...submitErrors.value, [unit.key]: data?.message || '提交失败' }
    }
  } catch (err) {
    submitErrors.value = { ...submitErrors.value, [unit.key]: err?.message || String(err) }
  } finally {
    submittingUnit.value = ''
  }
}

/** 批量提交已选单元（每单元一个候选），一次确认弹窗列出全部待提交项。 */
async function submitSelected() {
  const chosen = selectedSubmissions.value
  if (!chosen.length) return
  const lines = chosen.map(entry => {
    const unit = findUnit(entry.key)
    const group = candidateGroups.value[entry.key]
    const candidate = group?.candidates?.find(item => item.id === entry.candidateId)
    if (!unit || !candidate) return ''
    const episodesText = unit.kind === 'season' ? `（第 ${unit.washableEpisodes.join('、')} 集）` : ''
    return `· ${unit.title}${episodesText} → ${candidate.title}`
  }).filter(Boolean)
  const confirmed = await askConfirm(
    '确认批量提交洗版下载',
    `将提交以下 ${lines.length} 个候选到 MoviePilot 下载，下载完成后由宿主自动整理入库：\n${lines.join('\n')}`,
  )
  if (!confirmed) {
    toast?.info?.('已取消提交')
    return
  }
  submittingBatch.value = true
  try {
    const { ok, data } = callResult(await props.api.post(`plugin/${props.pluginId}/submit-batch`, {
      confirmed: true,
      candidates: chosen.map(entry => {
        const unit = findUnit(entry.key)
        return {
          item_id: entry.key,
          candidate_id: entry.candidateId,
          episodes: unit?.kind === 'season' ? [...(unit.washableEpisodes || [])] : [],
          confirmed: true,
        }
      }),
    }))
    if (ok && data) {
      toast?.success?.(`已提交 ${data.submitted || 0} 个候选，失败 ${data.failed || 0} 个`)
      const failedKeys = new Set((data.results || []).filter(r => !r.submitted).map(r => r.item_id))
      selectedUnits.value = selectedUnits.value.filter(key =>
        !chosen.some(c => c.key === key) || failedKeys.has(key),
      )
      ;(data.results || []).forEach(result => {
        if (!result.submitted) {
          submitErrors.value = { ...submitErrors.value, [result.item_id]: result.message || '提交失败' }
        }
      })
      await loadReport()
    } else {
      toast?.error?.('批量提交失败')
    }
  } catch (err) {
    toast?.error?.(err?.message || String(err))
  } finally {
    submittingBatch.value = false
  }
}

/** 通知宿主关闭页面。 */
function notifyClose() {
  emit('close')
}

function goSettings() {
  // 宿主把 switch 事件接到插件设置弹窗：关掉数据页，打开设置页
  emit('switch')
}

onMounted(loadReport)
onUnmounted(stopPolling)
</script>

<style scoped>
.lwa-table :deep(td) {
  vertical-align: top;
}
</style>
