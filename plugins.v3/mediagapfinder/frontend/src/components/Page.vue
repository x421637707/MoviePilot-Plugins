<template>
  <div class="mgf-page">
    <div class="mgf-header">
      <div class="mgf-title-wrap">
        <div class="mgf-main-title">Emby查漏补缺</div>
        <v-chip v-if="report" size="small" variant="tonal">
          {{ checkModeLabel(report.tv_check_mode || (report.only_subscribed ? 'subscribed' : 'all')) }}</v-chip>
      </div>
      <div class="mgf-tools">
        <v-btn icon variant="text" color="primary" :title="`忽略与免检清单（${ignoreRules.length}）`"
          :aria-label="`忽略与免检清单（${ignoreRules.length}）`" @click="openRules">
          <v-icon>mdi-trash-can-outline</v-icon></v-btn>
        <v-btn icon variant="text" color="primary" :title="`订阅记录（${subscribeRecords.length}）`"
          :aria-label="`订阅记录（${subscribeRecords.length}）`" @click="openRecords">
          <v-icon>mdi-rss-box</v-icon></v-btn>
        <v-btn icon variant="text" color="primary" title="进入设置页" aria-label="进入设置页" @click="emit('switch')">
          <v-icon>mdi-cog-outline</v-icon></v-btn>
        <v-btn v-if="running" icon variant="text" color="error" title="停止扫描" aria-label="停止扫描"
          @click="stopScan"><v-icon>mdi-stop</v-icon></v-btn>
        <v-btn v-else icon variant="text" color="primary" title="重新扫描" aria-label="重新扫描"
          :loading="scanning" @click="startScan"><v-icon>mdi-refresh</v-icon></v-btn>
        <v-btn icon variant="text" color="primary" title="关闭" aria-label="关闭" @click="emit('close')">
          <v-icon>mdi-close</v-icon></v-btn>
      </div>
    </div>

    <div v-if="report" class="mgf-statcards">
      <div class="mgf-statcard">
        <div class="mgf-stat-label">剧集缺失</div>
        <div class="mgf-stat-value">{{ report.tv_units }} <span class="mgf-stat-unit">季</span></div>
        <div class="mgf-stat-foot">共缺 {{ report.total_missing_episodes || 0 }} 集</div>
      </div>
      <div class="mgf-statcard">
        <div class="mgf-stat-label">合集缺片</div>
        <div class="mgf-stat-value">{{ report.collection_units }} <span class="mgf-stat-unit">部</span></div>
        <div class="mgf-stat-foot">合集 {{ report.stats?.collections || 0 }} 个</div>
      </div>
      <div class="mgf-statcard">
        <div class="mgf-stat-label">当前筛选</div>
        <div class="mgf-stat-value">{{ filteredUnits.length }} <span class="mgf-stat-unit">项</span></div>
        <div class="mgf-stat-foot">{{ filteredCards.length }} 张卡 · 忽略规则 {{ ignoreRules.length }} 条</div>
      </div>
      <div class="mgf-statcard">
        <div class="mgf-stat-label">更新时间</div>
        <div class="mgf-stat-value mgf-stat-time">{{ report.updated_at || report.scanned_at || '—' }}</div>
        <div class="mgf-stat-foot">扫描 {{ report.scanned_at || '—' }} · 耗时 {{ report.duration }} 秒 · 剧集 {{ report.stats?.series || 0 }} / 电影 {{ report.stats?.movies || 0 }}</div>
      </div>
    </div>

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
      无 TMDB 跳过 {{ report.stats?.series_no_tmdb || 0 }} 部
      <span v-if="report.stats?.completed_exempt_added">；完结免检新增 {{ report.stats.completed_exempt_added }} 部</span>
      <span>；批量上限 {{ limits.batch_subscribe_limit }} 项/次，分页按卡片、批量订阅按项（季/部）计</span>
    </div>
    <v-expansion-panels v-if="report?.errors?.length" variant="accordion" class="mb-3">
      <v-expansion-panel :title="`扫描错误 ${report.errors.length} 项（点开查看）`">
        <v-expansion-panel-text>
          <div v-for="(err, i) in report.errors.slice(0, 30)" :key="i"
            class="text-caption">{{ err }}</div>
        </v-expansion-panel-text>
      </v-expansion-panel>
    </v-expansion-panels>

    <div class="mgf-filters">
      <v-btn-toggle v-model="kindFilter" mandatory density="compact"
        variant="outlined" class="mgf-kind-toggle">
        <v-btn value="all" size="small">全部</v-btn>
        <v-btn value="tv" size="small">剧集</v-btn>
        <v-btn value="collection" size="small">合集</v-btn>
      </v-btn-toggle>
      <div class="mgf-filter-field">
        <span class="mgf-filter-label">缺失类型</span>
        <MgfSelect v-model="gapFilter" aria-label="缺失类型" :options="gapOptions" />
      </div>
      <div class="mgf-filter-field">
        <span class="mgf-filter-label">排序</span>
        <MgfSelect v-model="sortBy" aria-label="排序" :options="sortOptions" />
      </div>
      <div class="mgf-filter-field mgf-filter-library">
        <span class="mgf-filter-label">媒体库</span>
        <MgfSelect v-model="libraryFilter" aria-label="媒体库"
          :options="librarySelectOptions" />
      </div>
      <div class="mgf-filter-field mgf-filter-search">
        <span class="mgf-filter-label">搜索</span>
        <v-text-field v-model="keyword" placeholder="搜索标题 / 合集名"
          variant="outlined" density="compact" hide-details clearable
          prepend-inner-icon="mdi-magnify" class="mgf-search" />
      </div>
    </div>
    <div class="mgf-toolbar">
      <div v-if="report" class="mgf-toolbar-select">
        <v-btn size="x-small" variant="text" class="mgf-select-page"
          :disabled="!pagedCards.length" @click="selectPage">勾选本页</v-btn>
        <v-btn v-if="selected.length" size="x-small" variant="text"
          @click="selected = []">清空勾选（{{ selected.length }}）</v-btn>
      </div>
      <div class="mgf-toolbar-actions">
        <v-btn size="small" variant="tonal" rounded="pill" prepend-icon="mdi-refresh"
          :loading="loading" @click="loadReport">刷新</v-btn>
        <v-btn size="small" variant="tonal" rounded="pill" color="primary" prepend-icon="mdi-rss"
          :disabled="!batchTargets.length || running" @click="openBatchConfirm">
          批量订阅{{ selected.length ? `（已选 ${selected.length}）` : '' }}</v-btn>
      </div>
    </div>

    <v-skeleton-loader v-if="loading && !report" type="card@3" />
    <div v-else-if="!report" class="text-medium-emphasis py-8 text-center">
      还没有扫描结果，点「重新扫描」扫描媒体库。</div>
    <div v-else-if="!filteredUnits.length" class="text-medium-emphasis py-8 text-center">
      当前筛选下没有缺失项<template v-if="keyword || libraryFilter">，可清空筛选再看</template>。</div>

    <div class="mgf-grid">
      <div v-for="card in pagedCards" :key="card.key" class="mgf-card"
        :class="{ 'mgf-selected': cardState(card) === 'all' }">
        <img v-if="card.poster" :src="card.poster" class="mgf-poster" alt="" />
        <div v-else class="mgf-poster mgf-poster-empty">
          <v-icon size="40" color="medium-emphasis">
            {{ card.kind === 'tv' ? 'mdi-television' : 'mdi-movie-outline' }}</v-icon>
        </div>
        <div class="mgf-card-body">
          <div class="mgf-card-head">
            <div class="mgf-title" :title="card.title">
              {{ card.title }}<span v-if="card.year"
                class="text-medium-emphasis font-weight-regular"> ({{ card.year }})</span>
            </div>
            <div class="mgf-card-icons">
              <v-btn icon size="x-small" variant="tonal"
                :title="card.kind === 'tv' ? '重新扫描该剧（忙时排队逐个执行）' : '重新扫描该系列（忙时排队逐个执行）'"
                :loading="rescanningKey === card.key"
                @click="rescanCard(card)">
                <v-icon size="16">mdi-refresh</v-icon></v-btn>
              <v-btn icon size="x-small" variant="tonal"
                :title="card.kind === 'tv'
                  ? '屏蔽全剧（永久忽略整剧，可在忽略清单恢复）'
                  : '屏蔽整个系列（永久忽略整个系列，可在忽略清单恢复）'"
                :aria-label="card.kind === 'tv' ? '屏蔽全剧' : '屏蔽整个系列'"
                @click="confirmBlockCard = card">
                <v-icon size="16">mdi-eye-off-outline</v-icon></v-btn>
              <v-checkbox-btn
                :model-value="cardState(card) === 'all'"
                :indeterminate="cardState(card) === 'some'"
                density="compact" hide-details class="mgf-card-check"
                :title="card.kind === 'tv' ? '全选该剧各季' : '全选该系列缺片'"
                :aria-label="card.kind === 'tv' ? '全选该剧各季' : '全选该系列缺片'"
                @update:model-value="toggleCard(card, $event)" />
            </div>
          </div>
          <div class="mgf-meta" :title="card.libraries.join(' / ')">
            <span v-if="card.kind === 'tv'">发现
              <span class="mgf-count">{{ card.totalMissing }}</span> 处断层 ·
              {{ card.units.length }} 季有缺失 · {{ card.libraries.join(' / ') }}</span>
            <span v-else>合集缺片
              <span class="mgf-count">{{ card.units.length }}</span> 部 ·
              {{ card.libraries.join(' / ') }}</span>
          </div>
          <div class="mgf-units">
            <div v-for="unit in card.units" :key="unit.key" class="mgf-unit">
              <div class="mgf-unit-head">
                <div class="mgf-unit-info">
                  <v-checkbox-btn :model-value="selected.includes(unit.key)"
                    density="compact" hide-details class="flex-shrink-0"
                    @update:model-value="toggleSelect(unit.key, $event)" />
                  <span v-if="unit.kind === 'tv'" class="mgf-season-name">
                    S{{ String(unit.season).padStart(2, '0') }}</span>
                  <span v-else class="font-weight-medium mgf-unit-title" :title="unit.title">
                    {{ unit.title }}<span v-if="unit.year"
                      class="text-medium-emphasis font-weight-regular"> ({{ unit.year }})</span></span>
                  <v-chip v-if="unit.kind === 'tv' && unit.whole_season"
                    size="x-small" color="error" variant="tonal">整季缺失</v-chip>
                  <v-chip v-else-if="unit.kind === 'tv'" size="x-small" variant="tonal">
                    缺 {{ unit.missing.length }} 集</v-chip>
                  <v-chip v-if="doneKeys.includes(unit.key)" size="x-small"
                    color="success" variant="tonal">已处理</v-chip>
                  <v-chip v-if="unit.stale" size="x-small" color="warning"
                    variant="tonal" :title="`重扫发现已不在库中（${unit.stale_at || ''}），可一键忽略清退`">已不在库中</v-chip>
                </div>
                <div class="mgf-unit-actions">
                  <v-btn size="x-small" variant="tonal" rounded="pill"
                    @click="openDetail(unit)">详情</v-btn>
                  <v-btn size="x-small" variant="tonal" rounded="pill"
                    title="选择站点后在 MP 原生搜索中查找（带片名与季信息）"
                    :loading="searchingKey === unit.key"
                    @click="openSearchSiteDialog(unit)">搜索</v-btn>
                  <v-btn size="x-small" variant="tonal" rounded="pill" color="primary"
                    :loading="subscribingKey === unit.key"
                    @click="confirmUnit = unit">订阅</v-btn>
                  <v-btn size="x-small" variant="tonal" rounded="pill"
                    :title="unit.kind === 'tv'
                      ? '标记存在：已确认本季存在/误报，永久不再提示，可在忽略清单恢复'
                      : '标记存在：已确认这一部存在/误报，永久不再提示，可在忽略清单恢复'"
                    @click="confirmMarkUnit = unit">标记存在</v-btn>
                  <v-btn v-if="unit.stale" size="x-small" variant="tonal" color="warning"
                    rounded="pill" title="已不在库中，一键忽略清退（可在忽略清单恢复）"
                    @click="openIgnore(unit)">清退</v-btn>
                  <v-btn icon size="x-small" variant="tonal"
                    :title="unit.kind === 'tv'
                      ? '忽略本季：不想补这一季，永久不再提示，可在忽略清单恢复'
                      : '忽略这一部：不想补这一部，永久不再提示，可在忽略清单恢复'"
                    :aria-label="unit.kind === 'tv' ? '忽略本季' : '忽略这一部'"
                    @click="openIgnore(unit)">
                    <v-icon size="16">mdi-eye-off-outline</v-icon></v-btn>
                </div>
              </div>
              <div v-if="unit.kind === 'tv'" class="text-caption text-medium-emphasis mgf-unit-meta">
                已播 {{ unit.aired }} 集，已有 {{ unit.existing_count }} 集<span
                  v-if="unit.start_episode > 1">，从第 {{ unit.start_episode }} 集起查</span>
              </div>
              <!-- 缺集全部逐集标签；多时在标签区内滚动（限高三行），
                   不压成范围文本、不撑高卡片 -->
              <div v-if="unit.kind === 'tv' && !unit.whole_season && unit.missing.length"
                class="mgf-chips">
                <span v-for="ep in unit.missing" :key="ep" class="mgf-chip">E{{ ep }}</span>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <div v-if="report && filteredCards.length" class="mgf-pager">
      <span class="mgf-pager-range">第 {{ (page - 1) * pageSize + 1 }}–{{ Math.min(filteredCards.length, page * pageSize) }} 张卡 / 共 {{ filteredCards.length }} 张（{{ filteredUnits.length }} 项）</span>
      <v-pagination v-if="pageCount > 1" v-model="page" :length="pageCount" density="compact"
        :total-visible="7" class="mgf-pager-pages" />
      <div class="mgf-page-size-wrap">
        <span class="mgf-page-size-label">每页</span>
        <MgfSelect v-model="pageSize" aria-label="每页卡片数量"
          class="mgf-page-size" :options="pageSizeOptions" />
        <span class="mgf-page-size-label">张</span>
      </div>
    </div>

    <!-- 搜索站点选择：默认勾选 MP 搜索站点，可自选/全选，确认后跳原生搜索 -->
    <v-dialog v-model="searchSiteDialog" max-width="640">
      <v-card class="mgf-site-card">
        <v-card-title class="text-wrap">选择搜索站点</v-card-title>
        <v-card-text>
          <div class="text-caption text-medium-emphasis mb-3">
            搜索「{{ searchKeyword }}」：默认勾选 MP 搜索站点，可改选其他启用站点或全选；
            确认后进入 MP 原生搜索并按所选站点搜索。</div>
          <div class="mgf-site-tools">
            <span class="mgf-site-count">已选 {{ selectedSiteIds.length }} / {{ searchSites.length }} 个站点</span>
            <v-spacer />
            <v-btn size="x-small" variant="tonal" rounded="pill"
              :disabled="!searchSites.length" @click="selectAllSites">全选</v-btn>
            <v-btn size="x-small" variant="tonal" rounded="pill"
              :disabled="!searchSites.length" @click="resetDefaultSites">恢复默认</v-btn>
            <v-btn size="x-small" variant="text" rounded="pill"
              :disabled="!selectedSiteIds.length" @click="selectedSiteIds = []">清空</v-btn>
          </div>
          <v-skeleton-loader v-if="searchSitesLoading" type="list-item@4" />
          <v-alert v-else-if="searchSitesError" type="error" variant="tonal" density="compact">
            {{ searchSitesError }}</v-alert>
          <div v-else-if="!searchSites.length" class="text-medium-emphasis py-4 text-center">
            没有启用的站点，请先在 MP 站点管理中启用。</div>
          <div v-else class="mgf-site-list">
            <label v-for="site in searchSites" :key="site.id" class="mgf-site-row"
              :class="{ 'mgf-site-selected': selectedSiteIds.includes(site.id) }">
              <v-checkbox-btn v-model="selectedSiteIds" :value="site.id"
                density="compact" hide-details class="flex-shrink-0" />
              <span class="mgf-site-name">{{ site.name }}</span>
              <v-chip v-if="site.is_search" size="x-small" color="primary" variant="tonal"
                class="flex-shrink-0">搜索站点</v-chip>
            </label>
          </div>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="searchSiteDialog = false">取消</v-btn>
          <v-btn color="primary" :loading="searchingKey !== ''"
            :disabled="!selectedSiteIds.length || searchSitesLoading"
            @click="confirmSearchSites">搜索（{{ selectedSiteIds.length }} 个站点）</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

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
        <v-card-title>创建订阅</v-card-title>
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

    <!-- 标记存在确认（本季/单片一级按钮） -->
    <v-dialog :model-value="!!confirmMarkUnit" max-width="460"
      @update:model-value="confirmMarkUnit = null">
      <v-card v-if="confirmMarkUnit">
        <v-card-title>标记存在</v-card-title>
        <v-card-text>
          <p>确认《{{ confirmMarkUnit.title }}》<span v-if="confirmMarkUnit.kind === 'tv'">
            第 {{ confirmMarkUnit.season }} 季</span>已存在（或属误报）？
            标记后永久不再提示这一{{ confirmMarkUnit.kind === 'tv' ? '季' : '部' }}，
            可在忽略清单删除恢复。</p>
          <p class="text-caption text-medium-emphasis mt-2">
            与「忽略」的区别：标记存在是已确认有/误报；忽略是不想补。</p>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="confirmMarkUnit = null">取消</v-btn>
          <v-btn color="primary" :loading="markingKey === confirmMarkUnit.key"
            @click="markExisting(confirmMarkUnit)">确认标记存在</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 屏蔽全剧/整个系列确认（卡片右上图标，整卡级唯一入口） -->
    <v-dialog :model-value="!!confirmBlockCard" max-width="460"
      @update:model-value="confirmBlockCard = null">
      <v-card v-if="confirmBlockCard">
        <v-card-title>{{ confirmBlockCard.kind === 'tv' ? '屏蔽全剧' : '屏蔽整个系列' }}</v-card-title>
        <v-card-text>
          <p>永久忽略《{{ confirmBlockCard.title }}》{{
            confirmBlockCard.kind === 'tv' ? '整剧' : '整个系列（含以后新增续作）' }}？
            以后扫描不再提示，可在忽略清单删除恢复。</p>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="confirmBlockCard = null">取消</v-btn>
          <v-btn color="error" :loading="blocking"
            @click="blockCard(confirmBlockCard)">确认屏蔽</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 忽略设置 -->
    <v-dialog v-model="ignoreDialog" max-width="480">
      <v-card v-if="ignoreUnit">
        <v-card-title class="text-wrap">{{ ignoreUnit.kind === 'tv'
          ? `忽略本季「${ignoreUnit.title}」第 ${ignoreUnit.season} 季`
          : `忽略这一部「${ignoreUnit.title}」` }}</v-card-title>
        <v-card-text>
          <p class="mb-2">不想补这一{{ ignoreUnit.kind === 'tv' ? '季' : '部' }}时用忽略：
            保存后永久不再提示，可在忽略清单删除恢复。
            若是已确认存在/误报，请改用「标记存在」。</p>
          <v-radio-group v-if="ignoreUnit.kind === 'tv'" v-model="ignoreType">
            <v-radio :label="`忽略第 ${ignoreUnit.season} 季（以后扫描不再提示这一季）`" value="season" />
            <v-radio label="从第 N 集开始查（之前的缺集不算缺失）" value="from_episode" />
          </v-radio-group>
          <v-text-field v-if="ignoreType === 'from_episode'" v-model.number="ignoreStart"
            label="起始集" type="number" min="1" variant="outlined" density="compact"
            :hint="`默认库内最新一集之后（${(ignoreUnit.latest_existing || 0) + 1}）`" persistent-hint />
          <div class="text-caption text-medium-emphasis mt-2">
            规则按 TMDB ID 记录，保存后立即从当前结果移除；可在忽略清单里删除恢复。</div>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="ignoreDialog = false">取消</v-btn>
          <v-btn color="primary" :loading="savingIgnore" @click="saveIgnore">保存忽略</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 忽略与免检清单（整剧/整季/从第N集/合集/完结免检同一清单） -->
    <v-dialog v-model="rulesDialog" max-width="760">
      <v-card>
        <v-card-title>忽略与免检清单</v-card-title>
        <v-card-text>
          <v-text-field v-model="ruleSearch" placeholder="搜索名称..."
            prepend-inner-icon="mdi-magnify" density="compact" variant="outlined"
            hide-details clearable class="mb-3" />
          <div class="d-flex align-center ga-2 mb-3 flex-wrap">
            <v-btn-toggle v-model="ruleTab" density="compact" mandatory variant="outlined">
              <v-btn value="all" size="small">全部</v-btn>
              <v-btn value="completed" size="small">完结免检</v-btn>
              <v-btn value="manual" size="small">屏蔽全剧</v-btn>
              <v-btn value="marked" size="small">标记存在</v-btn>
              <v-btn value="other" size="small">其他忽略</v-btn>
            </v-btn-toggle>
            <v-spacer />
            <v-checkbox-btn :model-value="allFilteredRulesSelected"
              label="全选" density="compact" hide-details
              @update:model-value="toggleSelectAllRules" />
          </div>
          <div v-if="!filteredRules.length" class="text-medium-emphasis py-6 text-center">
            清单为空。</div>
          <v-list v-else density="compact">
            <v-list-item v-for="rule in filteredRules" :key="`${rule.type}:${rule.key}`"
              :title="rule.title || rule.tmdb_id"
              :subtitle="`${ruleLabel(rule)}${rule.created_at ? ` · ${rule.created_at}` : ''}`">
              <template #prepend>
                <v-checkbox-btn :model-value="selectedRules.includes(rule.key)"
                  density="compact" hide-details
                  @update:model-value="toggleRule(rule.key, $event)" />
              </template>
              <template #append>
                <v-btn v-if="rule.source === 'completed'" size="small" variant="text"
                  color="primary" title="恢复检查，以后不再自动免检"
                  @click="deleteRules([rule.key], true)">恢复</v-btn>
                <v-btn size="small" variant="text" color="error"
                  :title="rule.source === 'completed' ? '仅删记录，下次扫描可能重新免检' : '删除规则'"
                  @click="deleteRules([rule.key], false)">删除</v-btn>
              </template>
            </v-list-item>
          </v-list>
          <div class="text-caption text-medium-emphasis mt-2">
            完结免检「恢复」后不再自动免检；「删除」仅删记录，下次扫描可能重新免检。
            其他忽略删除后下次扫描恢复检查。</div>
        </v-card-text>
        <v-card-actions>
          <template v-if="selectedRules.length">
            <v-btn variant="tonal" color="primary"
              @click="deleteRules([...selectedRules], true)">恢复已选（{{ selectedRules.length }}）</v-btn>
            <v-btn variant="tonal" color="error"
              @click="deleteRules([...selectedRules], false)">删除已选</v-btn>
          </template>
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
                :subtitle="`${rec.created_at} · ${rec.source} · ${recordStatusLabel(rec)}${rec.start_episode > 1 ? ` · 从第 ${rec.start_episode} 集起订` : ''}`">
                <template #prepend>
                  <v-checkbox-btn :model-value="selectedRecords.includes(rec.subscribe_id)"
                    :disabled="rec.status === 'revoked'"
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
        <v-card-text>将撤销所选 {{ selectedRecords.length }} 个本插件创建的订阅。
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
import { computed, inject, onMounted, onUnmounted, ref, watch } from 'vue'
import { cardSelectionState, groupUnits, toggleCardSelection } from '../grouping.js'
import {
  allSiteIds, buildSearchKeyword, defaultSelectedSiteIds,
  openNativeSearch as openNativeSearchWithSdk,
} from '../nativeSearch.js'
import MgfSelect from './MgfSelect.vue'

const props = defineProps({
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: 'MediaGapFinder' },
  sourcePluginId: { type: String, default: '' },
  show_switch: { type: Boolean, default: true },
  hostSdk: { type: Object, default: null },
})
const injectedSdk = inject('moviepilot:sdk', null)
const emit = defineEmits(['action', 'switch', 'close'])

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
const libraryFilter = ref('')
const keyword = ref('')
const sortBy = ref('default')
const page = ref(1)
const pageSize = ref(24)
const selected = ref([])
const doneKeys = ref([])
const detailDialog = ref(false)
const detailUnit = ref(null)
const confirmUnit = ref(null)
const confirmMarkUnit = ref(null)
const markingKey = ref('')
const confirmBlockCard = ref(null)
const blocking = ref(false)
const ignoreDialog = ref(false)
const ignoreUnit = ref(null)
const ignoreType = ref('season')
const ignoreStart = ref(1)
const savingIgnore = ref(false)
const rulesDialog = ref(false)
const ruleSearch = ref('')
const ruleTab = ref('all')
const selectedRules = ref([])
const recordsDialog = ref(false)
const selectedRecords = ref([])
const confirmRevoke = ref(false)
const revoking = ref(false)
const actionDialog = ref(false)
const rescanningKey = ref('')
const searchingKey = ref('')
const searchSiteDialog = ref(false)
const searchUnit = ref(null)
const searchSites = ref([])
const selectedSiteIds = ref([])
const searchSitesLoading = ref(false)
const searchSitesError = ref('')
const searchKeyword = computed(() => buildSearchKeyword(searchUnit.value))
const subscribingKey = ref('')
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
const librarySelectOptions = computed(() => [
  { title: '全部媒体库', value: '' },
  ...libraryOptions.value.map(name => ({ title: name, value: name })),
])
const pageSizeOptions = [12, 24, 48, 96].map(n => ({ title: String(n), value: n }))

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
  return units
})

const filteredCards = computed(() => groupUnits(filteredUnits.value, sortBy.value))

const pageCount = computed(() => Math.max(1, Math.ceil(filteredCards.value.length / pageSize.value)))
const pagedCards = computed(() =>
  filteredCards.value.slice((page.value - 1) * pageSize.value, page.value * pageSize.value))

const batchTargets = computed(() => {
  if (retryKeys.value) {
    const keys = new Set(retryKeys.value)
    return (report.value?.units || []).filter(u => keys.has(u.key))
  }
  if (!selected.value.length) return filteredUnits.value
  const keys = new Set(selected.value)
  return (report.value?.units || []).filter(u => keys.has(u.key))
})

const filteredRules = computed(() => {
  const kw = (ruleSearch.value || '').trim().toLowerCase()
  return ignoreRules.value.filter(rule => {
    if (ruleTab.value === 'completed' && rule.source !== 'completed') return false
    if (ruleTab.value === 'marked' && rule.source !== 'marked_existing') return false
    if (ruleTab.value === 'manual' &&
        !(rule.type === 'show' && rule.source !== 'completed' &&
          rule.source !== 'marked_existing')) return false
    if (ruleTab.value === 'other' &&
        (rule.type === 'show' || rule.source === 'marked_existing')) return false
    return !kw || (rule.title || '').toLowerCase().includes(kw)
  })
})
const allFilteredRulesSelected = computed(() =>
  filteredRules.value.length > 0 &&
  filteredRules.value.every(r => selectedRules.value.includes(r.key)))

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
  const keys = pagedCards.value.flatMap(card => card.units.map(u => u.key))
  selected.value = [...new Set([...selected.value, ...keys])]
}
function cardState(card) {
  return cardSelectionState(card, selected.value)
}
function toggleCard(card, value) {
  selected.value = toggleCardSelection(card, selected.value, value)
}
function checkModeLabel(mode) {
  return { all: '全部缺失（含整季）', existing: '仅库中已有季',
    subscribed: '仅订阅中的季' }[mode] || mode
}
async function blockCard(card) {
  const unit = card?.units?.[0]
  if (!unit) return
  blocking.value = true
  try {
    const data = unwrap(await props.api.post(`plugin/${props.pluginId}/ignore`, {
      tmdb_id: unit.tmdb_id, title: unit.title,
      type: card.kind === 'tv' ? 'show' : 'collection',
      season: 0, start_episode: 0,
      collection_id: unit.collection_id || '',
      collection_name: unit.collection_name || '',
    })) || {}
    applyReportData(data)
    const keys = new Set(card.units.map(u => u.key))
    selected.value = selected.value.filter(k => !keys.has(k))
    confirmBlockCard.value = null
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  } finally {
    blocking.value = false
  }
}
function toggleRecord(id, value) {
  selectedRecords.value = value
    ? [...new Set([...selectedRecords.value, id])]
    : selectedRecords.value.filter(x => x !== id)
}
function selectAllRecords() {
  selectedRecords.value = subscribeRecords.value
    .filter(r => r.status !== 'revoked').map(r => r.subscribe_id)
}
function recordStatusLabel(rec) {
  if (rec.status === 'revoked') return `已撤销${rec.revoked_at ? ` ${rec.revoked_at}` : ''}`
  if (rec.status === 'created') return '已创建'
  return '历史记录（状态未知）'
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
  if (Array.isArray(data.ignore_rules)) ignoreRules.value = data.ignore_rules
  if (Array.isArray(data.subscribe_records)) subscribeRecords.value = data.subscribe_records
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
    if (!running.value) rescanningKey.value = ''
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

async function openRules() {
  rulesDialog.value = true
  try {
    const data = unwrap(await props.api.get(
      `plugin/${props.pluginId}/ignore_rules`)) || {}
    applyReportData(data)
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  }
}

async function openRecords() {
  recordsDialog.value = true
  await loadReport()
}

async function markExisting(unit) {
  // 前端只标记本季/单片；整剧/整系列级统一走卡片右上屏蔽图标。
  // 后端 scope=card 接口保留兼容，前端不再调用。
  markingKey.value = unit.key
  try {
    const data = unwrap(await props.api.post(
      `plugin/${props.pluginId}/mark_existing`,
      { unit_key: unit.key, scope: 'unit' })) || {}
    applyReportData(data)
    selected.value = selected.value.filter(k => k !== unit.key)
    confirmMarkUnit.value = null
  } catch (err) {
    showMessage(err?.message || String(err), 'error')
  } finally {
    markingKey.value = ''
  }
}

async function rescanCard(card) {
  const unit = card.units[0]
  if (!unit) return
  rescanningKey.value = card.key
  try {
    // 忙时后端串行排队逐个执行，不再拒绝/丢失；回执会说明队列位置
    unwrap(await props.api.post(`plugin/${props.pluginId}/rescan`,
      { unit_key: unit.key }))
    running.value = true
    await loadReport()
  } catch (err) {
    rescanningKey.value = ''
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
  const legacy = rule.source === 'legacy' ? '（历史规则）' : ''
  if (rule.source === 'marked_existing') {
    if (rule.type === 'show') return '标记存在（整剧永久）'
    if (rule.type === 'season') return `标记存在（第 ${rule.season} 季永久）`
    if (rule.type === 'collection') return '标记存在（整个系列永久）'
    return '标记存在（单片永久）'
  }
  if (rule.type === 'show' && rule.source === 'completed') return '完结免检（整剧永久忽略）' + legacy
  if (rule.type === 'show') return '屏蔽全剧（整剧永久忽略）' + legacy
  if (rule.type === 'season') return `忽略第 ${rule.season} 季（永久）${legacy}`
  if (rule.type === 'movie') return '忽略合集缺片单片（永久）' + legacy
  if (rule.type === 'collection') return '忽略整个合集（永久，含新续作）' + legacy
  return `第 ${rule.season} 季从第 ${rule.start_episode} 集开始查${legacy}`
}

function toggleRule(key, value) {
  selectedRules.value = value
    ? [...new Set([...selectedRules.value, key])]
    : selectedRules.value.filter(k => k !== key)
}
function toggleSelectAllRules(value) {
  const keys = filteredRules.value.map(r => r.key)
  selectedRules.value = value
    ? [...new Set([...selectedRules.value, ...keys])]
    : selectedRules.value.filter(k => !keys.includes(k))
}
async function deleteRules(keys, restoreCompleted) {
  try {
    const data = unwrap(await props.api.post(
      `plugin/${props.pluginId}/ignore_rules/delete`,
      { keys, restore_completed: !!restoreCompleted })) || {}
    applyReportData(data)
    selectedRules.value = selectedRules.value.filter(k => !keys.includes(k))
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

async function openSearchSiteDialog(unit) {
  if (!unit || searchingKey.value) return
  searchUnit.value = unit
  searchSites.value = []
  selectedSiteIds.value = []
  searchSitesError.value = ''
  searchSitesLoading.value = true
  searchSiteDialog.value = true
  try {
    const data = unwrap(await props.api.get(
      `plugin/${props.pluginId}/search_sites`)) || {}
    searchSites.value = Array.isArray(data.sites) ? data.sites : []
    // 每次打开默认勾选 MP 搜索站点（不记忆上次选择）
    selectedSiteIds.value = defaultSelectedSiteIds(searchSites.value)
  } catch (err) {
    searchSitesError.value = `读取站点列表失败：${err?.message || err}`
  } finally {
    searchSitesLoading.value = false
  }
}

function selectAllSites() {
  selectedSiteIds.value = allSiteIds(searchSites.value)
}

function resetDefaultSites() {
  selectedSiteIds.value = defaultSelectedSiteIds(searchSites.value)
}

async function confirmSearchSites() {
  const unit = searchUnit.value
  if (!unit || !selectedSiteIds.value.length || searchingKey.value) return
  const keyword = buildSearchKeyword(unit)
  const sites = [...selectedSiteIds.value]
  const sdk = props.hostSdk || injectedSdk
  searchingKey.value = unit.key
  try {
    // 挂载时先调宿主 search 跳转（带所选站点）、成功后才关插件页
    // （见 nativeSearch.js）；不可用/失败不关页，复制关键词降级提示。
    const result = await openNativeSearchWithSdk({
      sdk, keyword, sites, closePlugin: () => emit('close'),
    })
    if (result.status === 'opened') {
      searchSiteDialog.value = false
      return
    }
    const reason = result.status === 'failed'
      ? `跳转 MP 原生搜索失败（${result.error?.message || result.error}）`
      : '当前宿主不支持直接跳转'
    try {
      await navigator.clipboard.writeText(keyword)
      showMessage(`${reason}，关键词「${keyword}」已复制，` +
        '可用顶部搜索图标或 Ctrl+K 打开原生搜索粘贴', 'warning')
    } catch {
      showMessage(`${reason}，请用顶部搜索图标搜索「${keyword}」`, 'warning')
    }
  } finally {
    searchingKey.value = ''
  }
}

onMounted(loadReport)
onUnmounted(() => { if (pollTimer) clearInterval(pollTimer) })
</script>

<style scoped>
.mgf-page {
  padding: 16px; text-align: left; box-sizing: border-box;
  width: 100%; max-width: 100%; min-width: 0; overflow-x: clip;
  /* 宿主弹窗宽度与视口不一致时按容器宽响应（媒体查询保留兜底） */
  container-type: inline-size; container-name: mgfpage;
}
.mgf-page *, .mgf-page *::before, .mgf-page *::after { box-sizing: border-box; }
/* Header：56px 顶栏（对齐豆瓣中心/下载中心），关闭 X 与工具组同行 */
.mgf-header {
  display: flex; justify-content: space-between; align-items: center;
  flex-wrap: nowrap; gap: 8px; min-height: 56px;
  padding: 6px 8px 6px 16px; margin: -16px -16px 12px;
  border-bottom: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
.mgf-title-wrap { display: flex; align-items: center; gap: 10px; min-width: 0; flex: none; }
.mgf-main-title { font-size: 18px; font-weight: 600; line-height: 1.2; text-align: left; white-space: nowrap; }
.mgf-tools {
  display: flex; align-items: center; flex-wrap: nowrap; gap: 10px;
  margin-left: auto; justify-content: flex-end; flex: 1 1 auto; min-width: 0;
}
.mgf-tools > button { flex: none; }
.mgf-search { width: 100%; min-width: 0; }
.mgf-statcards {
  display: grid; grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px; margin-bottom: 10px;
}
.mgf-statcard {
  border: 1px solid rgba(var(--v-theme-on-surface), 0.07); border-radius: 12px;
  background: rgba(var(--v-theme-on-surface), 0.02); padding: 11px 14px; min-width: 0;
}
.mgf-stat-label { font-size: 11px; color: rgba(var(--v-theme-on-surface), 0.6); }
.mgf-stat-value {
  font-size: 25px; font-weight: 650; line-height: 1.2; margin-top: 5px;
  font-variant-numeric: tabular-nums; white-space: nowrap;
  overflow: hidden; text-overflow: ellipsis;
}
.mgf-stat-unit { font-size: 13px; color: rgba(var(--v-theme-on-surface), 0.55); }
.mgf-stat-time { font-size: 17px; padding-top: 6px; }
.mgf-stat-foot {
  font-size: 11px; color: rgba(var(--v-theme-on-surface), 0.5); margin-top: 5px;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.mgf-pager {
  display: grid; grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
  align-items: center; gap: 8px;
  min-height: 48px; padding-top: 12px; margin-top: 12px; flex-wrap: wrap;
  border-top: 1px solid rgba(var(--v-theme-on-surface), 0.09);
  font-size: 12px; color: rgba(var(--v-theme-on-surface), 0.55);
}
.mgf-pager-pages {
  flex: none; justify-self: center; max-width: 100%; overflow-x: auto;
  scrollbar-width: none;
}
.mgf-pager-range { justify-self: start; min-width: 0; }
/* 次级工具栏：统计徽标左、动作按钮右；手机动作区两列等宽 */
.mgf-toolbar {
  display: flex; align-items: center; flex-wrap: wrap; gap: 6px 10px; margin-bottom: 10px;
}
.mgf-toolbar-select { display: flex; align-items: center; gap: 2px; min-width: 0; }
.mgf-toolbar-actions {
  display: flex; align-items: center; flex-wrap: wrap; gap: 8px;
  margin-left: auto; justify-content: flex-end;
  flex: 1 1 auto; min-width: 0; max-width: 100%;
}
.mgf-toolbar-actions > button { max-width: 100%; }
/* 筛选区：静态标签在下拉上方，不用浮动标签压边框 */
.mgf-filters {
  display: grid; gap: 8px; margin-bottom: 8px; align-items: end;
  grid-template-columns: auto repeat(4, minmax(140px, 1fr));
}
.mgf-kind-toggle {
  flex: none; justify-self: start; padding: 3px; border-radius: 11px;
  max-width: 100%; overflow-x: auto; scrollbar-width: none;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.07);
  background: rgba(var(--v-theme-on-surface), 0.02); height: auto;
}
.mgf-kind-toggle :deep([class~="v-btn"]) {
  border: 0 !important; border-radius: 8px !important; height: 32px;
  font-size: 13px; letter-spacing: 0; text-transform: none;
}
.mgf-kind-toggle :deep([class~="v-btn--active"]) {
  background: rgba(var(--v-theme-on-surface), 0.06); font-weight: 600;
}
.mgf-filter-field { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.mgf-filter-label {
  font-size: 12px; line-height: 1.2; white-space: nowrap;
  color: rgba(var(--v-theme-on-surface), 0.6); text-align: left;
}
/* 选择框统一自绘下拉 MgfSelect（触发器+展开菜单跟插件风格一致、
   主题变量深浅色成立、菜单与触发器同宽不偏左不裁切），样式在组件内 */
/* 计数行 + 每页：内联「每页」文字 + 定宽下拉，无浮动标签不重叠不竖排 */
.mgf-page-size-wrap {
  display: flex; align-items: center; gap: 6px; flex: none;
  margin-left: auto; white-space: nowrap; justify-self: end;
}
.mgf-page-size-label { font-size: 12px; white-space: nowrap;
  color: rgba(var(--v-theme-on-surface), 0.6); }
.mgf-page-size-wrap .mgf-page-size { width: 78px; flex: none; --mgf-dd-height: 36px; }
/* 网格：宽屏一行两部，<1024 单列 */
.mgf-grid {
  display: grid; grid-template-columns: 1fr;
  gap: 14px; align-items: stretch;
}
@media (min-width: 1024px) {
  .mgf-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
/* 卡片统一高度：同行等高、单季不留大空白、多季在季列表区内部滚动 */
.mgf-card {
  display: flex; gap: 12px; padding: 12px; border-radius: 12px;
  background: rgba(var(--v-theme-on-surface), 0.02);
  border: 1px solid rgba(var(--v-theme-on-surface), 0.07);
  min-width: 0; height: 228px; overflow: hidden;
}
/* 海报标准尺寸 2:3 固定框（桌面 136x204/手机 128x192，与卡内高一致），
   cover 居中裁切填满——所有卡海报同宽同高，非标准比例源图裁切适配
   （用户 2026-12-23 定口径，覆盖此前 contain 整图）。特异性
   .mgf-card img.mgf-poster 高于宿主全局 img 规则。 */
.mgf-card img.mgf-poster {
  width: 136px; height: 204px; align-self: center;
  object-fit: cover; object-position: center; border-radius: 9px;
  flex: none; background: rgba(var(--v-theme-on-surface), 0.06);
}
.mgf-poster-empty {
  width: 136px; aspect-ratio: 2 / 3; align-self: center; flex: none;
  border-radius: 9px; background: rgba(var(--v-theme-on-surface), 0.06);
  display: flex; align-items: center; justify-content: center;
}
.mgf-card-body {
  flex: 1; min-width: 0; min-height: 0;
  display: flex; flex-direction: column;
  container-type: inline-size; container-name: mgfbody;
}
/* 卡头一行：标题左置，右上刷新/屏蔽/选中框同行垂直对齐 */
.mgf-card-head {
  display: grid; grid-template-columns: minmax(0, 1fr) auto;
  align-items: center; gap: 8px; flex: none;
}
.mgf-title {
  justify-self: start; min-width: 0; font-size: 16px; font-weight: 650;
  line-height: 1.25; text-align: left; word-break: break-word;
}
.mgf-card-icons {
  display: flex; align-items: center; gap: 6px; flex: none; justify-self: end;
}
.mgf-card-check { flex: 0 0 auto; margin: 0; }
.mgf-unit-info :deep([class~="v-checkbox-btn"]),
.mgf-site-row :deep([class~="v-checkbox-btn"]) { flex: 0 0 auto; }
.mgf-meta { font-size: 13px; margin: 4px 0 8px; text-align: left; flex: none; }
.mgf-count {
  color: rgb(var(--v-theme-error)); background: rgba(var(--v-theme-error), 0.1); border-radius: 6px;
  font-weight: 700; padding: 1px 6px; min-width: 24px;
  display: inline-block; text-align: center;
}
.mgf-units {
  flex: 1 1 auto; min-height: 0; overflow-y: auto;
  overscroll-behavior: contain; -webkit-overflow-scrolling: touch;
  padding-right: 4px; scrollbar-width: thin;
  scrollbar-color: rgba(var(--v-theme-on-surface), 0.35) transparent;
}
.mgf-unit { margin-bottom: 10px; }
.mgf-unit:last-child { margin-bottom: 2px; }
/* 季行左右分隔：信息组（勾选+Sxx+整季缺失/缺N集，合集为片名）明确靠左，
   按钮组（详情/搜索/订阅/标记存在/忽略图标）明确靠右；两组同行时组间
   column-gap 20px 保底、不贴成一串（按钮 padding/gap 收紧腾出间隔），
   放不下时按钮组整体换下一行统一右对齐，不逐个掉行、不裁切。
   起订集不在卡片显示，只在订阅确认弹窗说明。 */
.mgf-unit-head {
  display: flex; align-items: center; justify-content: space-between;
  flex-wrap: wrap; gap: 6px 20px; margin-bottom: 6px;
}
.mgf-unit-info {
  display: flex; align-items: center; flex-wrap: nowrap; gap: 4px;
  flex: 1 1 0; min-width: 0; justify-content: flex-start;
  margin-right: auto; text-align: left;
}
.mgf-unit-info > * { flex: none; }
.mgf-unit-actions {
  display: flex; flex-wrap: nowrap; gap: 4px; margin-left: auto;
  justify-content: flex-end; flex: none;
}
.mgf-unit-actions > button { padding-inline: 8px; min-width: 0; }
@container mgfbody (max-width: 430px) {
  .mgf-unit-actions { flex: 1 1 100%; margin-left: 0; }
}
.mgf-season-name { font-weight: 700; color: rgb(var(--v-theme-primary)); min-width: 34px; }
/* 合集片名可收缩省略（title 属性看全名），保证按钮组不被长标题挤贴/挤掉行 */
.mgf-unit-info > .mgf-unit-title { flex: 0 1 auto; }
.mgf-unit-title {
  min-width: 0; overflow: hidden; text-overflow: ellipsis;
  white-space: nowrap; text-align: left;
}
.mgf-unit-meta { margin-left: 40px; text-align: left; }
/* 缺集标签区：逐集显示，限高两行（chip 高 25px*2+gap 7px=57px，卡内可用高约 77px，三行会切半）
   区内滚动；overscroll contain 让滚轮/触摸先滚标签区、不带动季列表，
   细滚动条用主题色，深浅色成立。季列表 .mgf-units 本身也滚动，
   两层互不打架靠 contain 截断滚动链。 */
.mgf-chips {
  display: flex; flex-wrap: wrap; gap: 7px; margin: 4px 0 4px 40px;
  max-height: 57px; overflow-y: auto; overscroll-behavior: contain;
  -webkit-overflow-scrolling: touch; padding-right: 4px;
  scrollbar-width: thin;
  scrollbar-color: rgba(var(--v-theme-on-surface), 0.35) transparent;
}
.mgf-chips::-webkit-scrollbar { width: 5px; }
.mgf-chips::-webkit-scrollbar-thumb {
  background: rgba(var(--v-theme-on-surface), 0.35); border-radius: 3px;
}
.mgf-chips::-webkit-scrollbar-track { background: transparent; }
.mgf-chip {
  min-width: 42px; text-align: center; font-size: 13px; font-weight: 700;
  line-height: 1; padding: 5px 8px; border-radius: 8px;
  color: rgb(var(--v-theme-error));
  border: 1px solid rgba(var(--v-theme-error), 0.45);
}
.mgf-selected { outline: 2px solid rgb(var(--v-theme-primary)); outline-offset: -2px; }
/* 半屏：header 工具组整行换到第二行，组内不换行、X 跟按钮组同行靠右 */
@media (max-width: 960px) {
  .mgf-header { flex-wrap: wrap; }
  .mgf-tools { flex: 1 1 100%; }
}
@media (max-width: 860px) {
  .mgf-filters { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .mgf-kind-toggle { grid-column: 1 / -1; }
  .mgf-filter-library, .mgf-filter-search { grid-column: 1 / -1; }
  .mgf-statcards { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 640px) {
  /* 手机：工具栏动作每行两个等宽按钮，统计徽标整行靠左 */
  .mgf-toolbar-actions { margin-left: 0; width: 100%; justify-content: flex-start; }
  .mgf-pager-range { display: none; }
}
@media (max-width: 600px) {
  .mgf-page { padding: 10px; }
  .mgf-header { padding: 6px 4px 6px 12px; gap: 6px; margin: -10px -10px 12px; }
  .mgf-card { gap: 8px; padding: 12px; height: 216px; }
  /* 手机海报标准框 128x192 cover 裁切填满 */
  .mgf-card img.mgf-poster { width: 128px; height: 192px; }
  .mgf-poster-empty { width: 128px; }
  .mgf-main-title { font-size: 16px; }
  .mgf-tools { flex-wrap: wrap; gap: 4px; }
  .mgf-unit-meta, .mgf-chips { margin-left: 0; }
  /* 季行按钮收紧：一行放下详情/搜索/订阅/标记存在/忽略，不掉行 */
  .mgf-unit-actions { flex-wrap: nowrap; gap: 2px; max-width: 100%; }
  .mgf-unit-actions > button {
    padding-inline: 3px; min-width: 0; height: 24px; font-size: 12px;
  }
  .mgf-unit-head { gap: 4px 10px; margin-bottom: 4px; }
  /* 长标题最多两行、meta 单行省略，给季列表保底高度 */
  .mgf-title {
    font-size: 16px; display: -webkit-box; -webkit-line-clamp: 2;
    -webkit-box-orient: vertical; overflow: hidden;
  }
  .mgf-meta {
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    margin: 3px 0 6px;
  }
  .mgf-units { min-height: 84px; }
}

/* 容器查询版断点：宿主弹窗比视口窄时同样生效（与上方媒体查询同口径） */
@container mgfpage (min-width: 1024px) {
  .mgf-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container mgfpage (max-width: 1023px) {
  .mgf-grid { grid-template-columns: 1fr; }
}
@container mgfpage (max-width: 960px) {
  .mgf-header { flex-wrap: wrap; }
  .mgf-tools { flex: 1 1 100%; }
}
@container mgfpage (max-width: 860px) {
  .mgf-filters { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .mgf-kind-toggle { grid-column: 1 / -1; }
  .mgf-filter-library, .mgf-filter-search { grid-column: 1 / -1; }
  .mgf-statcards { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container mgfpage (max-width: 640px) {
  .mgf-toolbar-actions { margin-left: 0; width: auto; justify-content: flex-end; flex: 1 1 auto; }
  .mgf-pager-range { display: none; }
  .mgf-pager { grid-template-columns: minmax(0, 1fr) auto; }
}
@container mgfpage (max-width: 600px) {
  .mgf-card { gap: 8px; padding: 12px; height: 216px; }
  .mgf-card img.mgf-poster { width: 128px; height: 192px; }
  .mgf-poster-empty { width: 128px; }
  .mgf-main-title { font-size: 16px; }
  .mgf-tools { flex-wrap: wrap; gap: 4px; }
  .mgf-unit-meta, .mgf-chips { margin-left: 0; }
  .mgf-unit-actions { flex-wrap: nowrap; gap: 2px; max-width: 100%; }
  .mgf-unit-actions > button {
    padding-inline: 3px; min-width: 0; height: 24px; font-size: 12px;
  }
  .mgf-unit-head { gap: 4px 10px; margin-bottom: 4px; }
  .mgf-title {
    font-size: 16px; display: -webkit-box; -webkit-line-clamp: 2;
    -webkit-box-orient: vertical; overflow: hidden;
  }
  .mgf-meta {
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    margin: 3px 0 6px;
  }
  .mgf-units { min-height: 84px; }
}

/* 搜索站点选择弹窗：与列表页同风格（主题变量/圆角/tonal），列表内滚动 */
.mgf-site-card { border-radius: 12px; }
.mgf-site-tools {
  display: flex; align-items: center; flex-wrap: wrap; gap: 6px; margin-bottom: 10px;
}
.mgf-site-count { font-size: 13px; font-weight: 700; }
.mgf-site-list {
  display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px;
  max-height: 46vh; overflow-y: auto; padding-right: 4px; scrollbar-width: thin;
}
.mgf-site-row {
  display: flex; align-items: center; gap: 6px; min-width: 0; cursor: pointer;
  padding: 6px 10px 6px 4px; border-radius: 12px;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.14);
  background: rgba(var(--v-theme-on-surface), 0.04);
}
.mgf-site-selected {
  border-color: rgb(var(--v-theme-primary));
  background: rgba(var(--v-theme-primary), 0.10);
}
.mgf-site-name {
  flex: 1; min-width: 0; font-size: 14px; text-align: left;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
@media (max-width: 600px) {
  .mgf-site-list { grid-template-columns: minmax(0, 1fr); max-height: 52vh; }
}
</style>
