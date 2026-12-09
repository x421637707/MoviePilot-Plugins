<template>
  <div class="lwa-page">
    <v-card variant="flat">
      <v-card-title class="d-flex align-center flex-wrap ga-2">
        媒体库洗版体检
        <v-chip size="small" variant="tonal" :color="report?.running ? 'warning' : 'primary'">
          {{ report?.running ? '体检进行中' : '就绪' }}
        </v-chip>
        <v-spacer />
        <v-btn variant="text" prepend-icon="mdi-refresh" :loading="loading" @click="loadReport">刷新</v-btn>
        <v-btn color="primary" prepend-icon="mdi-stethoscope" :loading="scanning" @click="startScan">
          立即体检
        </v-btn>
        <v-btn icon variant="text" @click="notifyClose">
          <v-icon>mdi-close</v-icon>
        </v-btn>
      </v-card-title>
      <v-card-text>
        <v-alert v-if="error" type="error" variant="tonal" class="mb-4">{{ error }}</v-alert>
        <v-progress-linear v-if="report?.running" indeterminate color="primary" class="mb-3" />
        <div v-if="report?.running" class="text-caption text-medium-emphasis mb-3">
          {{ report.progress || '正在体检…' }}
        </div>

        <v-row v-if="wash" dense class="mb-2">
          <v-col cols="6" md="3">
            <v-card variant="tonal" color="primary">
              <v-card-text class="text-center">
                <div class="text-h5 font-weight-bold">{{ wash.total }}</div>
                <div class="text-caption">体检文件</div>
              </v-card-text>
            </v-card>
          </v-col>
          <v-col cols="6" md="3">
            <v-card variant="tonal" color="teal">
              <v-card-text class="text-center">
                <div class="text-h5 font-weight-bold">{{ wash.specsub_count }}</div>
                <div class="text-caption">含特效字幕</div>
              </v-card-text>
            </v-card>
          </v-col>
          <v-col cols="6" md="3">
            <v-card variant="tonal" color="orange">
              <v-card-text class="text-center">
                <div class="text-h5 font-weight-bold">{{ wash.below_top }}</div>
                <div class="text-caption">低于最高档</div>
              </v-card-text>
            </v-card>
          </v-col>
          <v-col cols="6" md="3">
            <v-card variant="tonal" color="grey">
              <v-card-text class="text-center">
                <div class="text-h5 font-weight-bold">{{ wash.unknown }}</div>
                <div class="text-caption">未判定</div>
              </v-card-text>
            </v-card>
          </v-col>
        </v-row>

        <v-alert v-if="wash && wash.errors && wash.errors.length" type="warning" variant="tonal" density="compact" class="mb-3">
          <div v-for="(item, index) in wash.errors" :key="index">{{ item }}</div>
        </v-alert>

        <div v-if="wash" class="d-flex align-center flex-wrap ga-2 mb-2">
          <v-select
            v-model="filterMode"
            :items="filterOptions"
            label="筛选"
            density="compact"
            variant="outlined"
            hide-details
            style="max-width: 240px"
          />
          <v-chip size="small" variant="tonal">
            规则组：{{ ruleGroupsLabel }}（{{ wash.max_level }} 档）
          </v-chip>
          <v-chip v-if="wash.season_wash_count" size="small" variant="tonal" color="warning">
            整季洗版额外纳入 {{ wash.season_wash_count }} 条
          </v-chip>
          <v-chip size="small" variant="tonal" :color="wash.submit_mode === 'confirm' ? 'primary' : 'purple'">
            {{ wash.submit_mode === 'confirm' ? '确认后可批量提交' : '候选模式：逐个挑选提交' }}
          </v-chip>
          <v-spacer />
          <v-btn
            size="small"
            variant="tonal"
            color="primary"
            prepend-icon="mdi-magnify"
            :disabled="!selectedIds.length"
            :loading="searching"
            @click="searchSelected"
          >
            为选中条目找候选（{{ selectedIds.length }}）
          </v-btn>
        </div>

        <v-alert v-if="!wash" type="info" variant="tonal">
          还没有体检结果，点击「立即体检」开始。体检只读取媒体库信息，不改动任何文件。
        </v-alert>

        <v-table v-if="wash && filteredItems.length" density="compact" class="lwa-table">
          <thead>
            <tr>
              <th style="width: 44px"></th>
              <th>标题</th>
              <th>库</th>
              <th style="width: 90px">档位</th>
              <th style="width: 150px">规格</th>
              <th style="width: 110px">字幕</th>
              <th style="width: 130px">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in filteredItems" :key="item.id">
              <td>
                <v-checkbox-btn v-model="selectedIds" :value="item.id" density="compact" />
              </td>
              <td>
                <div class="font-weight-medium">{{ item.title }}<span v-if="item.year">（{{ item.year }}）</span></div>
                <div class="text-caption text-medium-emphasis text-truncate" style="max-width: 380px">
                  {{ item.file_name }}
                </div>
                <div v-if="item.wash_reason" class="text-caption text-warning">
                  {{ item.wash_reason }}
                </div>
              </td>
              <td class="text-caption">
                {{ item.library }}
                <div v-if="item.rule_group" class="text-medium-emphasis">{{ item.rule_group }}</div>
                <v-chip v-if="item.season_wash" size="x-small" color="warning" variant="tonal" class="mt-1">整季洗版</v-chip>
              </td>
              <td>
                <v-chip
                  size="small"
                  :color="levelColor(item)"
                  variant="tonal"
                >
                  {{ item.status === 'matched' ? `${item.level}/${item.max_level}` : item.status }}
                </v-chip>
                <div v-if="item.status === 'matched'" class="text-caption text-medium-emphasis">
                  第 {{ item.tier }} 层
                </div>
              </td>
              <td class="text-caption">
                {{ [item.spec.resolution, item.spec.source, item.spec.dynamic_range].filter(Boolean).join(' / ') || '—' }}
                <div class="text-medium-emphasis">{{ item.spec.audio || '' }}</div>
              </td>
              <td>
                <v-chip v-if="item.spec.specsub" size="x-small" color="teal" variant="tonal" class="mr-1">特效</v-chip>
                <v-chip v-if="item.spec.cnsub" size="x-small" color="blue" variant="tonal">中字</v-chip>
                <span v-if="!item.spec.specsub && !item.spec.cnsub" class="text-caption text-medium-emphasis">—</span>
              </td>
              <td>
                <v-btn
                  size="small"
                  variant="text"
                  color="primary"
                  :loading="searchingItem === item.id"
                  @click="searchCandidates([item.id])"
                >
                  找候选
                </v-btn>
                <v-chip v-if="submittedIds.has(item.id)" size="x-small" color="success" variant="tonal">已提交</v-chip>
              </td>
            </tr>
          </tbody>
        </v-table>

        <v-alert v-else-if="wash && !filteredItems.length" type="info" variant="tonal" density="compact">
          当前筛选下没有条目。
        </v-alert>
      </v-card-text>
    </v-card>

    <v-dialog v-model="dialog" max-width="980" scrollable>
      <v-card v-if="activeGroup">
        <v-card-title class="d-flex align-center">
          <div>
            <div>{{ activeGroup.title }}</div>
            <div class="text-caption text-medium-emphasis">
              当前 {{ activeGroup.current_level }}/{{ activeGroup.max_level }} 档
              · 候选按下发档位与做种数排序
            </div>
          </div>
          <v-spacer />
          <v-btn icon variant="text" @click="dialog = false"><v-icon>mdi-close</v-icon></v-btn>
        </v-card-title>
        <v-card-text>
          <v-alert v-if="activeGroup.error" type="warning" variant="tonal" class="mb-3">
            {{ activeGroup.error }}
          </v-alert>
          <v-alert v-if="!activeGroup.candidates.length" type="info" variant="tonal">
            没有搜索到候选资源，可稍后重试或检查站点与规则组配置。
          </v-alert>

          <v-table v-if="activeGroup.candidates.length" density="compact">
            <thead>
              <tr>
                <th style="width: 44px"></th>
                <th>种子</th>
                <th style="width: 130px">档位</th>
                <th style="width: 100px">体积</th>
                <th style="width: 90px">做种</th>
                <th style="width: 110px">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="candidate in activeGroup.candidates" :key="candidate.id">
                <td>
                  <v-checkbox-btn
                    v-model="selectedCandidateIds"
                    :value="candidate.id"
                    density="compact"
                    :disabled="!candidate.upgrade"
                  />
                </td>
                <td>
                  <div class="font-weight-medium text-body-2">{{ candidate.title }}</div>
                  <div class="text-caption text-medium-emphasis">
                    {{ candidate.site_name }}
                    <template v-if="candidate.description"> · {{ candidate.description }}</template>
                  </div>
                  <div class="mt-1">
                    <v-chip v-if="candidate.upgrade" size="x-small" color="success" variant="tonal" class="mr-1">可升级</v-chip>
                    <v-chip v-else size="x-small" color="grey" variant="tonal" class="mr-1">不高于当前</v-chip>
                    <v-chip v-if="candidate.free" size="x-small" color="purple" variant="tonal" class="mr-1">免费</v-chip>
                    <v-chip v-if="candidate.specsub" size="x-small" color="teal" variant="tonal" class="mr-1">特效</v-chip>
                    <v-chip v-if="candidate.cnsub" size="x-small" color="blue" variant="tonal">中字</v-chip>
                  </div>
                </td>
                <td>
                  <v-chip size="small" :color="candidate.status === 'matched' ? 'primary' : 'grey'" variant="tonal">
                    {{ candidate.status === 'matched' ? `${candidate.level}/${candidate.max_level}` : candidate.status }}
                  </v-chip>
                </td>
                <td class="text-caption">{{ candidate.size_gb }} GB</td>
                <td class="text-caption">{{ candidate.seeders }}</td>
                <td>
                  <v-btn
                    size="small"
                    variant="tonal"
                    color="primary"
                    :loading="submittingId === candidate.id"
                    @click="submitOne(candidate)"
                  >
                    提交
                  </v-btn>
                </td>
              </tr>
            </tbody>
          </v-table>
        </v-card-text>
        <v-card-actions>
          <span class="text-caption text-medium-emphasis">
            已选 {{ confirmableSelection.length }} 个可升级候选
          </span>
          <v-spacer />
          <v-btn variant="text" @click="dialog = false">关闭</v-btn>
          <v-btn
            color="primary"
            :disabled="!confirmableSelection.length || wash?.submit_mode !== 'confirm'"
            :loading="submittingBatch"
            @click="submitSelected"
          >
            确认并提交选中
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<script setup>
import { computed, inject, onMounted, onUnmounted, ref } from 'vue'

const props = defineProps({
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: '' },
  sourcePluginId: { type: String, default: '' },
})

const emit = defineEmits(['action', 'switch', 'close'])

const toast = inject('moviepilot:toast', null)
const hostConfirm = inject('moviepilot:confirm', null)

const loading = ref(false)
const scanning = ref(false)
const searching = ref(false)
const searchingItem = ref('')
const submittingId = ref('')
const submittingBatch = ref(false)
const error = ref('')
const report = ref(null)
const selectedIds = ref([])
const filterMode = ref('below')
const dialog = ref(false)
const activeGroup = ref(null)
const selectedCandidateIds = ref([])
const submittedIds = ref(new Set())
const groups = ref({})

let timer = null

const wash = computed(() => report.value?.report || null)

const ruleGroupsLabel = computed(() => {
  const groups = wash.value?.rule_groups || []
  if (groups.length) return groups.join('、')
  return wash.value?.rule_group || '未指定'
})

const filterOptions = [
  { title: '低于最高档（可洗版）', value: 'below' },
  { title: '无特效字幕', value: 'nospec' },
  { title: '未命中规则组', value: 'unmatched' },
  { title: '全部条目', value: 'all' },
]

const filteredItems = computed(() => {
  const items = wash.value?.items || []
  if (filterMode.value === 'all') return items
  if (filterMode.value === 'unmatched') return items.filter(item => item.status !== 'matched')
  if (filterMode.value === 'nospec') return items.filter(item => !item.spec?.specsub)
  return items.filter(item => item.status === 'matched' && (item.level < item.max_level || item.season_wash))
})

const confirmableSelection = computed(() =>
  selectedCandidateIds.value.filter(id => {
    const group = activeGroup.value
    const candidate = group?.candidates?.find(entry => entry.id === id)
    return candidate && candidate.upgrade
  }),
)

/** 把接口返回的统一信封拆成业务数据，兼容宿主直接返回数据的情况。 */
function unwrap(response) {
  if (response && typeof response === 'object' && 'success' in response && 'data' in response) {
    return response.data
  }
  return response
}

/** 按档位给出颜色：最高档成功、低档警告、未命中灰色；整季纳入的顶档集用警告色提示。 */
function levelColor(item) {
  if (item.status !== 'matched') return 'grey'
  if (item.level >= item.max_level) return item.season_wash ? 'warning' : 'success'
  if (item.level <= 1) return 'error'
  return 'warning'
}

/** 读取最近一次体检结果，并在体检进行中自动轮询。 */
async function loadReport() {
  loading.value = true
  error.value = ''
  try {
    const data = unwrap(await props.api.get(`plugin/${props.pluginId}/report`)) || {}
    report.value = data
    if (data.running) {
      startPolling()
    } else {
      stopPolling()
    }
  } catch (err) {
    error.value = err?.message || String(err)
  } finally {
    loading.value = false
  }
}

/** 体检进行中时每 4 秒刷新一次进度。 */
function startPolling() {
  if (timer) return
  timer = setInterval(loadReport, 4000)
}

/** 停止进度轮询。 */
function stopPolling() {
  if (timer) {
    clearInterval(timer)
    timer = null
  }
}

/** 触发一次立即体检。 */
async function startScan() {
  scanning.value = true
  error.value = ''
  try {
    const data = unwrap(await props.api.post(`plugin/${props.pluginId}/scan`, {})) || {}
    if (data.queued) {
      toast?.success?.('已开始体检，稍后查看结果')
      startPolling()
    } else {
      error.value = '调度器未运行，无法排队体检'
    }
  } catch (err) {
    error.value = err?.message || String(err)
  } finally {
    scanning.value = false
  }
}

/** 为选中的体检条目搜索候选资源。 */
async function searchSelected() {
  await searchCandidates([...selectedIds.value])
}

/** 为指定条目搜索候选并打开候选弹窗。 */
async function searchCandidates(itemIds) {
  if (!itemIds.length) return
  searching.value = true
  searchingItem.value = itemIds.length === 1 ? itemIds[0] : ''
  error.value = ''
  try {
    const data = unwrap(
      await props.api.post(`plugin/${props.pluginId}/candidates`, { item_ids: itemIds }),
    ) || {}
    const found = Array.isArray(data.groups) ? data.groups : []
    found.forEach(group => {
      groups.value[group.item_id] = group
    })
    const target = found[0] || null
    if (target) {
      activeGroup.value = target
      selectedCandidateIds.value = []
      dialog.value = true
    } else {
      toast?.warning?.('没有搜索到候选资源')
    }
  } catch (err) {
    error.value = err?.message || String(err)
  } finally {
    searching.value = false
    searchingItem.value = ''
  }
}

/** 调用宿主确认弹窗；取不到确认一律按未确认处理。 */
async function askConfirm(title, content) {
  if (typeof hostConfirm !== 'function') {
    toast?.error?.(hostConfirm === null
      ? '当前宿主不支持确认弹窗，已取消提交'
      : '确认能力不可用，已取消提交')
    return false
  }
  try {
    const confirmed = await hostConfirm({
      type: 'warn',
      title,
      content,
      confirmText: '确认提交',
      cancelText: '取消',
    })
    return confirmed === true
  } catch {
    return false
  }
}

/** 提交单个候选，提交前必须获得用户明确确认。 */
async function submitOne(candidate) {
  if (!activeGroup.value) return
  const confirmed = await askConfirm(
    '确认提交洗版下载',
    `将提交「${candidate.title}」到 MoviePilot 下载，下载完成后由宿主自动整理入库。`,
  )
  if (!confirmed) {
    toast?.info?.('已取消提交')
    return
  }
  submittingId.value = candidate.id
  try {
    const data = unwrap(await props.api.post(`plugin/${props.pluginId}/submit`, {
      item_id: activeGroup.value.item_id,
      candidate_id: candidate.id,
      confirmed: true,
    })) || {}
    if (data.submitted) {
      submittedIds.value = new Set([...submittedIds.value, activeGroup.value.item_id])
      toast?.success?.('已提交，MoviePilot 将自动整理入库')
    } else {
      toast?.error?.(data.message || '提交失败')
    }
  } catch (err) {
    toast?.error?.(err?.message || String(err))
  } finally {
    submittingId.value = ''
  }
}

/** 批量提交选中的候选，仅在确认模式下可用。 */
async function submitSelected() {
  if (!activeGroup.value) return
  const chosen = confirmableSelection.value
  if (!chosen.length) return
  const confirmed = await askConfirm(
    '确认批量提交洗版下载',
    `将提交 ${chosen.length} 个候选到 MoviePilot 下载，下载完成后由宿主自动整理入库。`,
  )
  if (!confirmed) {
    toast?.info?.('已取消提交')
    return
  }
  submittingBatch.value = true
  try {
    const data = unwrap(await props.api.post(`plugin/${props.pluginId}/submit-batch`, {
      confirmed: true,
      candidates: chosen.map(id => ({
        item_id: activeGroup.value.item_id,
        candidate_id: id,
        confirmed: true,
      })),
    })) || {}
    if (data.submitted) {
      submittedIds.value = new Set([...submittedIds.value, activeGroup.value.item_id])
      toast?.success?.(`已提交 ${data.submitted} 个候选`)
      selectedCandidateIds.value = []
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

onMounted(loadReport)
onUnmounted(stopPolling)
</script>

<style scoped>
.lwa-table :deep(td) {
  vertical-align: top;
}
</style>
