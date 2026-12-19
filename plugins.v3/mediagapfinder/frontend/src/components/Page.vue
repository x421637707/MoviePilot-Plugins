<template>
  <div class="mgf-page">
    <v-card variant="flat">
      <v-card-title class="d-flex align-center flex-wrap ga-2">
        <span>查漏补缺</span>
        <template v-if="report">
          <v-chip size="small" color="primary" variant="tonal">
            剧集缺失 {{ report.tv_units }} 季</v-chip>
          <v-chip size="small" color="secondary" variant="tonal">
            合集缺片 {{ report.collection_units }} 部</v-chip>
          <v-chip v-if="report.total_missing_episodes" size="small" variant="tonal">
            共缺 {{ report.total_missing_episodes }} 集</v-chip>
        </template>
        <v-spacer />
        <v-btn size="small" variant="text" prepend-icon="mdi-refresh"
          :loading="loading" @click="loadReport">刷新</v-btn>
        <v-btn size="small" variant="tonal" prepend-icon="mdi-shield-off-outline"
          @click="rulesDialog = true">忽略规则（{{ ignoreRules.length }}）</v-btn>
        <v-btn size="small" variant="tonal" prepend-icon="mdi-rss-box"
          @click="recordsDialog = true">订阅记录（{{ subscribeRecords.length }}）</v-btn>
        <v-btn size="small" variant="tonal" prepend-icon="mdi-rss"
          :disabled="!batchTargets.length || running" @click="openBatchConfirm">
          批量订阅{{ selected.length ? `（已选 ${selected.length}）` : '' }}</v-btn>
        <v-btn v-if="running" size="small" color="error" variant="tonal"
          prepend-icon="mdi-stop" @click="stopScan">停止</v-btn>
        <v-btn v-else size="small" color="primary" variant="flat"
          prepend-icon="mdi-magnify-scan" :loading="scanning" @click="startScan">开始查漏</v-btn>
      </v-card-title>

      <v-card-text>
        <v-alert v-if="message" :type="messageType" variant="tonal" density="compact"
          class="mb-3" closable @click:close="message = ''">{{ message }}</v-alert>
        <v-alert v-if="lastError" type="error" variant="tonal" density="compact" class="mb-3">
          上次扫描失败：{{ lastError }}（已保留上次结果）</v-alert>
        <v-progress-linear v-if="running" indeterminate color="primary" class="mb-2" />
        <div v-if="running" class="text-caption text-medium-emphasis mb-3">
          {{ progress || '处理中…' }}</div>

        <v-alert v-if="lastAction && !running" type="info" variant="tonal"
          density="compact" class="mb-3">
          <div class="d-flex align-center flex-wrap ga-2">
            <span>{{ lastAction.at }} {{ lastAction.action }}：新建 {{ lastAction.created }}，
              跳过已有 {{ lastAction.skipped }}，失败 {{ lastAction.failed }}<span
              v-if="lastAction.truncated">，超出上限 {{ lastAction.truncated }} 项留待下次</span></span>
            <v-spacer />
            <v-btn size="x-small" variant="text" @click="actionDialog = true">逐项结果</v-btn>
            <v-btn v-if="failedKeys.length" size="x-small" variant="text" color="error"
              @click="retryFailed">只重试失败的 {{ failedKeys.length }} 项</v-btn>
          </div>
        </v-alert>

        <div v-if="report" class="text-caption text-medium-emphasis mb-2">
          上次扫描 {{ report.scanned_at }}，耗时 {{ report.duration }} 秒；
          剧集 {{ report.stats?.series || 0 }} 部（无 TMDB 跳过 {{ report.stats?.series_no_tmdb || 0 }}）、
          电影 {{ report.stats?.movies || 0 }} 部、合集 {{ report.stats?.collections || 0 }} 个
          <span v-if="report.only_subscribed">；仅查订阅中的季</span>
          <span>；批量上限 {{ limits.batch_subscribe_limit }} 项/次</span>
        </div>
        <v-expansion-panels v-if="report?.errors?.length" variant="accordion" class="mb-3">
          <v-expansion-panel :title="`扫描错误 ${report.errors.length} 项（点开查看）`">
            <v-expansion-panel-text>
              <div v-for="(err, i) in report.errors.slice(0, 30)" :key="i"
                class="text-caption">{{ err }}</div>
            </v-expansion-panel-text>
          </v-expansion-panel>
        </v-expansion-panels>

        <v-row dense class="mb-1">
          <v-col cols="12" sm="6" lg="3">
            <v-btn-toggle v-model="kindFilter" mandatory density="compact"
              variant="outlined" class="w-100">
              <v-btn value="all" size="small" class="flex-grow-1">全部</v-btn>
              <v-btn value="tv" size="small" class="flex-grow-1">剧集</v-btn>
              <v-btn value="collection" size="small" class="flex-grow-1">合集</v-btn>
            </v-btn-toggle>
          </v-col>
          <v-col cols="6" sm="3" lg="2">
            <v-select v-model="gapFilter" :items="gapOptions" label="缺失类型"
              variant="outlined" density="compact" hide-details />
          </v-col>
          <v-col cols="6" sm="3" lg="2">
            <v-select v-model="sortBy" :items="sortOptions" label="排序"
              variant="outlined" density="compact" hide-details />
          </v-col>
          <v-col cols="6" sm="6" lg="2">
            <v-select v-model="libraryFilter" :items="libraryOptions" label="媒体库"
              variant="outlined" density="compact" hide-details clearable />
          </v-col>
          <v-col cols="6" sm="6" lg="3">
            <v-text-field v-model="keyword" label="搜索标题 / 合集名" variant="outlined"
              density="compact" hide-details clearable prepend-inner-icon="mdi-magnify" />
          </v-col>
        </v-row>

        <div v-if="report" class="d-flex align-center flex-wrap ga-2 mb-2">
          <span class="text-caption text-medium-emphasis">
            当前筛选 {{ filteredUnits.length }} 项 / 全部 {{ report.units?.length || 0 }} 项</span>
          <v-btn size="x-small" variant="text" :disabled="!pagedUnits.length"
            @click="selectPage">勾选本页</v-btn>
          <v-btn v-if="selected.length" size="x-small" variant="text"
            @click="selected = []">清空勾选（{{ selected.length }}）</v-btn>
          <v-spacer />
          <v-select v-model="pageSize" :items="[12, 24, 48, 96]" label="每页"
            variant="outlined" density="compact" hide-details style="max-width: 96px" />
        </div>

        <v-skeleton-loader v-if="loading && !report" type="card@3" />
        <div v-else-if="!report" class="text-medium-emphasis py-8 text-center">
          还没有扫描结果，点「开始查漏」扫描媒体库。</div>
        <div v-else-if="!filteredUnits.length" class="text-medium-emphasis py-8 text-center">
          当前筛选下没有缺失项<template v-if="keyword || libraryFilter">，可清空筛选再看</template>。</div>

        <v-row dense>
          <v-col v-for="unit in pagedUnits" :key="unit.key" cols="12" sm="6" xl="4">
            <v-card variant="outlined" class="h-100 mgf-card"
              :class="{ 'mgf-selected': selected.includes(unit.key) }">
              <div class="d-flex">
                <v-img v-if="unit.poster" :src="unit.poster" width="84" height="126"
                  cover class="flex-shrink-0" />
                <div v-else class="mgf-poster-empty flex-shrink-0">
                  <v-icon size="32" color="medium-emphasis">mdi-image-off-outline</v-icon>
                </div>
                <div class="pa-3 flex-grow-1" style="min-width: 0">
                  <div class="d-flex align-start ga-1">
                    <v-checkbox-btn :model-value="selected.includes(unit.key)"
                      density="compact" hide-details class="flex-shrink-0"
                      @update:model-value="toggleSelect(unit.key, $event)" />
                    <div class="font-weight-bold mgf-title" :title="unit.title">
                      {{ unit.title }}<span v-if="unit.year"
                        class="text-medium-emphasis font-weight-regular"> ({{ unit.year }})</span>
                    </div>
                  </div>
                  <div class="text-caption mt-1 d-flex flex-wrap ga-1 align-center">
                    <v-chip v-if="unit.kind === 'tv'" size="x-small" color="primary" variant="tonal">
                      第 {{ unit.season }} 季 · {{ unit.whole_season ? '整季缺失' : `缺 ${unit.missing.length} 集` }}
                    </v-chip>
                    <v-chip v-else size="x-small" color="secondary" variant="tonal">合集缺片</v-chip>
                    <v-chip v-if="unit.kind === 'tv' && subscribeStart(unit) > 1"
                      size="x-small" variant="outlined">订阅从 E{{ subscribeStart(unit) }} 起</v-chip>
                    <v-chip v-if="searchCounts[unit.key] !== undefined" size="x-small"
                      variant="outlined">MP 结果 {{ searchCounts[unit.key] }}</v-chip>
                    <v-chip v-if="doneKeys.includes(unit.key)" size="x-small"
                      color="success" variant="tonal">已处理</v-chip>
                    <span class="text-medium-emphasis">{{ (unit.libraries || []).join(' / ') }}</span>
                  </div>
                  <div v-if="unit.kind === 'tv'" class="text-caption text-medium-emphasis mt-1">
                    已播 {{ unit.aired }} 集，已有 {{ unit.existing_count }} 集
                    <span v-if="unit.start_episode > 1">，从第 {{ unit.start_episode }} 集起查</span>
                  </div>
                  <div v-else class="text-caption text-medium-emphasis mt-1">
                    {{ unit.collection_name }}<span v-if="unit.first_air_date"> · {{ unit.first_air_date }}</span>
                  </div>
                  <div v-if="unit.kind === 'tv' && !unit.whole_season"
                    class="text-caption mt-1" style="word-break: break-all">
                    缺集：{{ missingRanges(unit.missing) }}</div>
                </div>
              </div>
              <v-card-actions class="flex-wrap">
                <v-btn size="small" variant="text" @click="openDetail(unit)">详情</v-btn>
                <v-btn size="small" variant="text" :loading="searchingKey === unit.key"
                  @click="openCandidates(unit)">MP 搜索</v-btn>
                <v-btn size="small" variant="text" color="primary"
                  :loading="subscribingKey === unit.key"
                  @click="confirmUnit = unit">MP 订阅</v-btn>
                <v-spacer />
                <v-menu>
                  <template #activator="{ props: menuProps }">
                    <v-btn size="small" variant="text" v-bind="menuProps">更多</v-btn>
                  </template>
                  <v-list density="compact">
                    <v-list-item title="标记存在（仅本次）" @click="dismiss(unit)" />
                    <v-list-item title="删除（仅本次）" @click="dismiss(unit)" />
                    <v-list-item title="永久忽略…" @click="openIgnore(unit)" />
                  </v-list>
                </v-menu>
              </v-card-actions>
            </v-card>
          </v-col>
        </v-row>

        <div v-if="pageCount > 1" class="d-flex justify-center mt-3">
          <v-pagination v-model="page" :length="pageCount" density="compact"
            :total-visible="7" />
        </div>
      </v-card-text>
    </v-card>

    <!-- 详情 -->
    <v-dialog v-model="detailDialog" max-width="640">
      <v-card v-if="detailUnit">
        <v-card-title class="text-wrap">{{ detailUnit.title }}
          <span v-if="detailUnit.kind === 'tv'">第 {{ detailUnit.season }} 季</span>
        </v-card-title>
        <v-card-text>
          <div class="text-caption text-medium-emphasis mb-2">
            <span v-if="detailUnit.first_air_date">首播/上映 {{ detailUnit.first_air_date }}；</span>
            <span v-if="detailUnit.kind === 'tv'">共 {{ detailUnit.episode_count }} 集，
              已播 {{ detailUnit.aired }} 集，已有 {{ detailUnit.existing_count }} 集，
              缺 {{ detailUnit.missing.length }} 集（{{ missingRanges(detailUnit.missing) }}），
              订阅从第 {{ subscribeStart(detailUnit) }} 集起</span>
            <span v-else>{{ detailUnit.collection_name }}</span>
          </div>
          <p v-if="detailUnit.overview" class="mb-3">{{ detailUnit.overview }}</p>
          <div v-if="detailUnit.kind === 'tv'">
            <div class="text-subtitle-2 mb-1">缺失集</div>
            <v-chip v-for="ep in detailUnit.missing" :key="ep" size="small"
              class="ma-1" color="error" variant="tonal">
              E{{ ep }}<span v-if="detailUnit.episode_names?.[ep]"> {{ detailUnit.episode_names[ep] }}</span>
            </v-chip>
          </div>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="detailDialog = false">关闭</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 单项订阅确认 -->
    <v-dialog :model-value="!!confirmUnit" max-width="480"
      @update:model-value="confirmUnit = null">
      <v-card v-if="confirmUnit">
        <v-card-title>创建 MP 订阅</v-card-title>
        <v-card-text>
          <p>为《{{ confirmUnit.title }}》<span v-if="confirmUnit.kind === 'tv'">
            第 {{ confirmUnit.season }} 季</span>创建订阅<template
            v-if="confirmUnit.kind === 'tv'">，从首个缺集
            <b>第 {{ subscribeStart(confirmUnit) }} 集</b>起订（缺 {{ confirmUnit.missing.length }} 集）</template>。</p>
          <p class="text-caption text-medium-emphasis mt-2">
            已有同季订阅会跳过、不重置；创建后可在「订阅记录」里撤销本插件建的订阅。</p>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="confirmUnit = null">取消</v-btn>
          <v-btn color="primary" :loading="subscribingKey === confirmUnit.key"
            @click="subscribe(confirmUnit)">确认订阅</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 忽略设置 -->
    <v-dialog v-model="ignoreDialog" max-width="480">
      <v-card v-if="ignoreUnit">
        <v-card-title class="text-wrap">永久忽略「{{ ignoreUnit.title }}」</v-card-title>
        <v-card-text>
          <v-radio-group v-if="ignoreUnit.kind === 'tv'" v-model="ignoreType">
            <v-radio :label="`忽略第 ${ignoreUnit.season} 季（以后扫描不再提示这一季）`" value="season" />
            <v-radio label="忽略整部剧" value="show" />
            <v-radio label="从第 N 集开始查（之前的缺集不算缺失）" value="from_episode" />
          </v-radio-group>
          <v-radio-group v-else v-model="ignoreType">
            <v-radio label="永久忽略这一部（以后扫描不再提示）" value="movie" />
            <v-radio :label="`永久忽略整个合集「${ignoreUnit.collection_name}」（含以后新增续作）`"
              value="collection" />
          </v-radio-group>
          <v-text-field v-if="ignoreType === 'from_episode'" v-model.number="ignoreStart"
            label="起始集" type="number" min="1" variant="outlined" density="compact"
            :hint="`默认库内最新一集之后（${(ignoreUnit.latest_existing || 0) + 1}）`" persistent-hint />
          <div class="text-caption text-medium-emphasis mt-2">
            规则按 TMDB ID 记录，保存后立即从当前结果移除；可在「忽略规则」里删除恢复。</div>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="ignoreDialog = false">取消</v-btn>
          <v-btn color="primary" :loading="savingIgnore" @click="saveIgnore">保存忽略</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 忽略规则管理 -->
    <v-dialog v-model="rulesDialog" max-width="640">
      <v-card>
        <v-card-title>忽略规则</v-card-title>
        <v-card-text>
          <div v-if="!ignoreRules.length" class="text-medium-emphasis">暂无忽略规则。</div>
          <v-list v-else density="compact">
            <v-list-item v-for="rule in ignoreRules" :key="rule.key"
              :title="rule.title || rule.tmdb_id" :subtitle="ruleLabel(rule)">
              <template #append>
                <v-btn size="small" variant="text" color="error"
                  @click="deleteRule(rule)">删除</v-btn>
              </template>
            </v-list-item>
          </v-list>
          <div class="text-caption text-medium-emphasis mt-2">删除后下次扫描恢复检查。</div>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="rulesDialog = false">关闭</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 订阅记录 / 撤销 -->
    <v-dialog v-model="recordsDialog" max-width="720">
      <v-card>
        <v-card-title>本插件创建的订阅记录</v-card-title>
        <v-card-text>
          <div v-if="!subscribeRecords.length" class="text-medium-emphasis">
            暂无记录。通过本插件新建的订阅会记在这里，可批量撤销；你手动建的订阅不在此列、不会被动。</div>
          <template v-else>
            <div class="d-flex ga-2 mb-2">
              <v-btn size="small" variant="text" @click="selectAllRecords">全选</v-btn>
              <v-btn size="small" variant="text" :disabled="!selectedRecords.length"
                @click="selectedRecords = []">清空</v-btn>
              <v-spacer />
              <v-btn size="small" color="error" variant="tonal"
                :disabled="!selectedRecords.length" @click="confirmRevoke = true">
                撤销所选（{{ selectedRecords.length }}）</v-btn>
            </div>
            <v-list density="compact">
              <v-list-item v-for="rec in subscribeRecords" :key="rec.subscribe_id"
                :title="`${rec.title}${rec.kind === 'tv' ? ` 第 ${rec.season} 季` : ''}`"
                :subtitle="`${rec.created_at} · ${rec.source}${rec.start_episode > 1 ? ` · 从第 ${rec.start_episode} 集起订` : ''}`">
                <template #prepend>
                  <v-checkbox-btn :model-value="selectedRecords.includes(rec.subscribe_id)"
                    density="compact" hide-details
                    @update:model-value="toggleRecord(rec.subscribe_id, $event)" />
                </template>
              </v-list-item>
            </v-list>
          </template>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="recordsDialog = false">关闭</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <v-dialog v-model="confirmRevoke" max-width="440">
      <v-card>
        <v-card-title>撤销订阅</v-card-title>
        <v-card-text>将撤销所选 {{ selectedRecords.length }} 个本插件创建的 MP 订阅。
          不删除已下载文件，不影响你手动创建的订阅。确认？</v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="confirmRevoke = false">取消</v-btn>
          <v-btn color="error" :loading="revoking" @click="revokeRecords">确认撤销</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 逐项结果 -->
    <v-dialog v-model="actionDialog" max-width="640">
      <v-card v-if="lastAction">
        <v-card-title>{{ lastAction.action }}逐项结果</v-card-title>
        <v-card-text>
          <div class="text-caption text-medium-emphasis mb-2">
            共 {{ lastAction.total }} 项，单次上限 {{ lastAction.limit }}，
            本次处理 {{ lastAction.processed }} 项<span v-if="lastAction.truncated">
            ，超出上限 {{ lastAction.truncated }} 项未处理</span>。</div>
          <v-list density="compact">
            <v-list-item v-for="(item, i) in lastAction.items" :key="i"
              :title="item.label" :subtitle="item.message">
              <template #append>
                <v-chip size="x-small" variant="tonal"
                  :color="item.status === 'created' ? 'success' : item.status === 'skipped' ? 'grey' : 'error'">
                  {{ item.status === 'created' ? '已新建' : item.status === 'skipped' ? '跳过已有' : '失败' }}
                </v-chip>
              </template>
            </v-list-item>
          </v-list>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="actionDialog = false">关闭</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- MP 搜索候选 -->
    <v-dialog v-model="candidatesDialog" max-width="860">
      <v-card>
        <v-card-title class="d-flex align-center flex-wrap ga-2">
          <span class="text-wrap">MP 搜索：{{ candidateUnit?.title }}
            <span v-if="candidateUnit?.kind === 'tv'">第 {{ candidateUnit.season }} 季</span></span>
          <v-chip v-if="candidatesCached" size="x-small" variant="tonal">缓存结果（1 小时内）</v-chip>
          <v-spacer />
          <v-btn size="small" variant="text" :loading="searchingKey === candidateUnit?.key"
            @click="openCandidates(candidateUnit, true)">重新搜索</v-btn>
        </v-card-title>
        <v-card-text>
          <div class="text-caption text-medium-emphasis mb-2">
            已按 TMDB ID 与完整片名校验过滤，按规格与做种排序；提交下载前会再次确认。</div>
          <div v-if="!candidates.length" class="text-medium-emphasis">没有找到匹配的资源。</div>
          <v-list v-else density="compact">
            <v-list-item v-for="cand in candidates" :key="cand.id">
              <v-list-item-title class="text-body-2" style="white-space: normal">
                {{ cand.title }}</v-list-item-title>
              <v-list-item-subtitle>
                {{ cand.site_name }} · {{ cand.resolution }} {{ cand.codec }} {{ cand.source }}
                <span v-if="cand.pack">· 整季/合集包</span>
                <span v-if="cand.hdr">· HDR</span><span v-if="cand.cn_sub">· 中字</span>
                · {{ cand.size_gb }} GB · 做种 {{ cand.seeders }}
                <span v-if="cand.free">· 免费</span>
              </v-list-item-subtitle>
              <template #append>
                <v-btn size="small" color="primary" variant="tonal"
                  :disabled="submittedIds.includes(cand.id)"
                  :loading="submittingId === cand.id" @click="confirmCand = cand">
                  {{ submittedIds.includes(cand.id) ? '已提交' : '下载' }}</v-btn>
              </template>
            </v-list-item>
          </v-list>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="candidatesDialog = false">关闭</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 下载确认 -->
    <v-dialog :model-value="!!confirmCand" max-width="560"
      @update:model-value="confirmCand = null">
      <v-card v-if="confirmCand">
        <v-card-title>确认提交下载</v-card-title>
        <v-card-text>
          <p style="word-break: break-all">{{ confirmCand.title }}</p>
          <p class="text-caption text-medium-emphasis mt-2">
            {{ confirmCand.site_name }} · {{ confirmCand.size_gb }} GB ·
            做种 {{ confirmCand.seeders }}。提交后由 MoviePilot 下载并整理入库，同一资源不重复提交。</p>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="confirmCand = null">取消</v-btn>
          <v-btn color="primary" :loading="submittingId === confirmCand.id"
            @click="submitCandidate(confirmCand)">确认下载</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 批量订阅确认（预览） -->
    <v-dialog v-model="confirmSubscribeAll" max-width="520">
      <v-card>
        <v-card-title>批量订阅预览</v-card-title>
        <v-card-text>
          <p>目标共 <b>{{ batchTargets.length }}</b> 项
            （剧集 {{ batchTargets.filter(u => u.kind === 'tv').length }} 季、
            合集 {{ batchTargets.filter(u => u.kind !== 'tv').length }} 部）
            <template v-if="selected.length">，为你勾选的条目</template>
            <template v-else>，为当前筛选结果</template>。</p>
          <v-alert v-if="batchTargets.length > limits.batch_subscribe_limit"
            type="warning" variant="tonal" density="compact" class="mt-3">
            超出单次上限 {{ limits.batch_subscribe_limit }} 项：本次最多新建
            {{ limits.batch_subscribe_limit }} 项，其余
            {{ batchTargets.length - limits.batch_subscribe_limit }} 项留待下次，
            不会一次性全建。</v-alert>
          <p class="text-caption text-medium-emphasis mt-3">
            剧集按季订阅、从首个缺集起订；已有订阅跳过不重置；
            结果逐项回执，可只重试失败项；新建记录可在「订阅记录」撤销。
            上限可在插件配置里调整。</p>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="confirmSubscribeAll = false">取消</v-btn>
          <v-btn color="primary" @click="subscribeAll">
            确认订阅（最多 {{ Math.min(batchTargets.length, limits.batch_subscribe_limit) }} 项）</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'

const props = defineProps({
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: 'MediaGapFinder' },
})

const report = ref(null)
const ignoreRules = ref([])
const subscribeRecords = ref([])
const lastAction = ref(null)
const limits = ref({ batch_subscribe_limit: 20, auto_subscribe_limit: 20 })
const running = ref(false)
const progress = ref('')
const lastError = ref('')
const message = ref('')
const messageType = ref('success')
const loading = ref(false)
const scanning = ref(false)
const kindFilter = ref('all')
const gapFilter = ref('all')
const libraryFilter = ref(null)
const keyword = ref('')
const sortBy = ref('default')
const page = ref(1)
const pageSize = ref(24)
const selected = ref([])
const doneKeys = ref([])
const searchCounts = ref({})
const detailDialog = ref(false)
const detailUnit = ref(null)
const confirmUnit = ref(null)
const ignoreDialog = ref(false)
const ignoreUnit = ref(null)
const ignoreType = ref('season')
const ignoreStart = ref(1)
const savingIgnore = ref(false)
const rulesDialog = ref(false)
const recordsDialog = ref(false)
const selectedRecords = ref([])
const confirmRevoke = ref(false)
const revoking = ref(false)
const actionDialog = ref(false)
const candidatesDialog = ref(false)
const candidateUnit = ref(null)
const candidates = ref([])
const candidatesCached = ref(false)
const searchingKey = ref('')
const subscribingKey = ref('')
const submittingId = ref('')
const submittedIds = ref([])
const confirmCand = ref(null)
const confirmSubscribeAll = ref(false)
const retryKeys = ref(null)
let pollTimer = null

const gapOptions = [
  { title: '全部缺失', value: 'all' },
  { title: '整季缺失', value: 'whole' },
  { title: '缺集', value: 'episodes' },
]
const sortOptions = [
  { title: '默认（类型/标题）', value: 'default' },
  { title: '缺集多 → 少', value: 'missing_desc' },
  { title: '缺集少 → 多', value: 'missing_asc' },
  { title: '年份新 → 旧', value: 'year_desc' },
  { title: '标题 A-Z', value: 'title' },
]

const libraryOptions = computed(() => {
  const names = new Set()
  ;(report.value?.units || []).forEach(u => (u.libraries || []).forEach(n => names.add(n)))
  return [...names]
})

const filteredUnits = computed(() => {
  let units = [...(report.value?.units || [])]
  if (kindFilter.value !== 'all') units = units.filter(u => u.kind === kindFilter.value)
  if (gapFilter.value === 'whole') units = units.filter(u => u.kind === 'tv' && u.whole_season)
  if (gapFilter.value === 'episodes') units = units.filter(u => u.kind === 'tv' && !u.whole_season)
  if (libraryFilter.value) units = units.filter(u => (u.libraries || []).includes(libraryFilter.value))
  const kw = (keyword.value || '').trim().toLowerCase()
  if (kw) units = units.filter(u =>
    u.title.toLowerCase().includes(kw) ||
    (u.collection_name || '').toLowerCase().includes(kw))
  const miss = u => (u.missing || []).length
  if (sortBy.value === 'missing_desc') units.sort((a, b) => miss(b) - miss(a))
  else if (sortBy.value === 'missing_asc') units.sort((a, b) => miss(a) - miss(b))
  else if (sortBy.value === 'year_desc') units.sort((a, b) => (b.year || '').localeCompare(a.year || ''))
  else if (sortBy.value === 'title') units.sort((a, b) => a.title.localeCompare(b.title, 'zh'))
  return units
})

const pageCount = computed(() => Math.max(1, Math.ceil(filteredUnits.value.length / pageSize.value)))
const pagedUnits = computed(() =>
  filteredUnits.value.slice((page.value - 1) * pageSize.value, page.value * pageSize.value))

const batchTargets = computed(() => {
  if (retryKeys.value) {
    const keys = new Set(retryKeys.value)
    return (report.value?.units || []).filter(u => keys.has(u.key))
  }
  if (!selected.value.length) return filteredUnits.value
  const keys = new Set(selected.value)
  return (report.value?.units || []).filter(u => keys.has(u.key))
})

const failedKeys = computed(() =>
  (lastAction.value?.items || []).filter(i => i.status === 'failed').map(i => i.unit_key))

watch([kindFilter, gapFilter, libraryFilter, keyword, sortBy, pageSize],
  () => { page.value = 1 })
watch(pageCount, n => { if (page.value > n) page.value = n })

function subscribeStart(unit) {
  if (unit.kind !== 'tv') return 0
  return unit.subscribe_start_episode || unit.first_missing ||
    (unit.missing?.length ? unit.missing[0] : unit.start_episode || 1)
}

function missingRanges(missing) {
  const eps = [...(missing || [])].sort((a, b) => a - b)
  if (!eps.length) return ''
  const parts = []
  let start = eps[0], prev = eps[0]
  for (const ep of eps.slice(1)) {
    if (ep === prev + 1) { prev = ep; continue }
    parts.push(start === prev ? `${start}` : `${start}-${prev}`)
    start = prev = ep
  }
  parts.push(start === prev ? `${start}` : `${start}-${prev}`)
  return parts.join(', ')
}

function toggleSelect(key, value) {
  selected.value = value
    ? [...new Set([...selected.value, key])]
    : selected.value.filter(k => k !== key)
}
function selectPage() {
  selected.value = [...new Set([...selected.value, ...pagedUnits.value.map(u => u.key)])]
}
function toggleRecord(id, value) {
  selectedRecords.value = value
    ? [...new Set([...selectedRecords.value, id])]
    : selectedRecords.value.filter(x => x !== id)
}
function selectAllRecords() {
  selectedRecords.value = subscribeRecords.value.map(r => r.subscribe_id)
}

function unwrap(response) {
  if (response && typeof response === 'object' && 'success' in response && 'data' in response) {
    if (response.message) showMessage(response.message, response.success ? 'success' : 'error')
    return response.data
  }
  return response
}
function showMessage(text, type = 'success') {
  message.value = text
  messageType.value = type
}
function applyReportData(data) {
  if (!data) return
  if (data.report !== undefined) report.value = data.report
  if (data.ignore_rules) ignoreRules.value = data.ignore_rules
  if (data.subscribe_records) subscribeRecords.value = data.subscribe_records
  if (data.last_action !== undefined) lastAction.value = data.last_action
  if (data.limits) limits.value = { ...limits.value, ...data.limits }
}

async function loadReport() {
  if (!props.api || typeof props.api.get !== 'function') return
  loading.value = true
  try {
    const data = unwrap(await props.api.get(`plugin/${props.pluginId}/report`)) || {}
    applyReportData(data)
    running.value = !!data.running
    progress.value = data.progress || ''
    lastError.value = data.last_error || ''
    if (running.value && !pollTimer) pollTimer = setInterval(loadReport, 3000)
    else if (!running.value && pollTimer) { clearInterval(pollTimer); pollTimer = null }
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  } finally {
    loading.value = false
  }
}

async function startScan() {
  scanning.value = true
  try {
    unwrap(await props.api.post(`plugin/${props.pluginId}/scan`, {}))
    selected.value = []
    retryKeys.value = null
    running.value = true
    await loadReport()
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  } finally {
    scanning.value = false
  }
}

async function stopScan() {
  try {
    unwrap(await props.api.post(`plugin/${props.pluginId}/scan/stop`, {}))
    await loadReport()
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  }
}

function openDetail(unit) {
  detailUnit.value = unit
  detailDialog.value = true
}

async function subscribe(unit) {
  subscribingKey.value = unit.key
  try {
    const data = unwrap(await props.api.post(
      `plugin/${props.pluginId}/subscribe`, { unit_key: unit.key })) || {}
    if (data.success !== false) {
      doneKeys.value = [...new Set([...doneKeys.value, unit.key])]
      confirmUnit.value = null
      await loadReport()
    }
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  } finally {
    subscribingKey.value = ''
  }
}

function openBatchConfirm() {
  retryKeys.value = null
  confirmSubscribeAll.value = true
}
function retryFailed() {
  retryKeys.value = [...failedKeys.value]
  confirmSubscribeAll.value = true
}

async function subscribeAll() {
  const keys = batchTargets.value.map(u => u.key)
  confirmSubscribeAll.value = false
  try {
    unwrap(await props.api.post(`plugin/${props.pluginId}/subscribe_all`, {
      confirmed: true, keys,
    }))
    selected.value = []
    retryKeys.value = null
    running.value = true
    await loadReport()
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  }
}

async function dismiss(unit) {
  try {
    const data = unwrap(await props.api.post(
      `plugin/${props.pluginId}/dismiss`, { unit_key: unit.key })) || {}
    applyReportData(data)
    selected.value = selected.value.filter(k => k !== unit.key)
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  }
}

function openIgnore(unit) {
  ignoreUnit.value = unit
  ignoreType.value = unit.kind === 'tv' ? 'season' : 'movie'
  ignoreStart.value = (unit.latest_existing || 0) + 1
  ignoreDialog.value = true
}

async function saveIgnore() {
  const unit = ignoreUnit.value
  savingIgnore.value = true
  try {
    const data = unwrap(await props.api.post(`plugin/${props.pluginId}/ignore`, {
      tmdb_id: unit.tmdb_id,
      title: unit.title,
      type: ignoreType.value,
      season: unit.season || 0,
      start_episode: Number(ignoreStart.value) || 1,
      collection_id: unit.collection_id || '',
      collection_name: unit.collection_name || '',
    })) || {}
    applyReportData(data)
    selected.value = selected.value.filter(k => k !== unit.key)
    ignoreDialog.value = false
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  } finally {
    savingIgnore.value = false
  }
}

function ruleLabel(rule) {
  if (rule.type === 'show') return '忽略整剧（永久）'
  if (rule.type === 'season') return `忽略第 ${rule.season} 季（永久）`
  if (rule.type === 'movie') return '忽略合集缺片单片（永久）'
  if (rule.type === 'collection') return '忽略整个合集（永久，含新续作）'
  return `第 ${rule.season} 季从第 ${rule.start_episode} 集开始查`
}

async function deleteRule(rule) {
  try {
    const data = unwrap(await props.api.post(
      `plugin/${props.pluginId}/ignore_rules/delete`, { keys: [rule.key] })) || {}
    applyReportData(data)
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  }
}

async function revokeRecords() {
  revoking.value = true
  try {
    const data = unwrap(await props.api.post(
      `plugin/${props.pluginId}/subscribe_records/revoke`,
      { subscribe_ids: selectedRecords.value, confirmed: true })) || {}
    applyReportData(data)
    selectedRecords.value = []
    confirmRevoke.value = false
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  } finally {
    revoking.value = false
  }
}

async function openCandidates(unit, refresh = false) {
  if (!unit) return
  candidateUnit.value = unit
  searchingKey.value = unit.key
  try {
    const data = unwrap(await props.api.post(
      `plugin/${props.pluginId}/candidates`,
      { unit_key: unit.key, refresh })) || {}
    candidates.value = data.candidates || []
    candidatesCached.value = !!data.cached
    searchCounts.value = { ...searchCounts.value, [unit.key]: candidates.value.length }
    candidatesDialog.value = true
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  } finally {
    searchingKey.value = ''
  }
}

async function submitCandidate(cand) {
  submittingId.value = cand.id
  try {
    const data = unwrap(await props.api.post(`plugin/${props.pluginId}/submit`, {
      unit_key: candidateUnit.value.key,
      candidate_id: cand.id,
      confirmed: true,
    })) || {}
    if (data.submitted) {
      submittedIds.value = [...new Set([...submittedIds.value, cand.id])]
      doneKeys.value = [...new Set([...doneKeys.value, candidateUnit.value.key])]
    }
    confirmCand.value = null
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  } finally {
    submittingId.value = ''
  }
}

onMounted(loadReport)
onUnmounted(() => { if (pollTimer) clearInterval(pollTimer) })
</script>

<style scoped>
.mgf-title {
  word-break: break-word;
}
.mgf-poster-empty {
  width: 84px;
  height: 126px;
  display: flex;
  align-items: center;
  justify-content: center;
  background: rgba(127, 127, 127, 0.12);
}
.mgf-selected {
  outline: 2px solid rgb(var(--v-theme-primary));
  outline-offset: -2px;
}
</style>
