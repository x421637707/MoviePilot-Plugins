// 跳转 MP 原生搜索的纯逻辑（与 Vue 解耦，可单测）。
//
// 顺序是关键（v1.2.4 按宿主 SDK 契约修正）：
// 插件前端 SDK v1 文档（MoviePilot-Frontend docs/plugin-frontend-sdk.md）
// 明确：扩展交互在组件卸载/账号切换后以 HOST_DISPOSED 结算、不再打开
// 延迟界面。所以必须在插件页仍挂载时先调 sdk.resources.search 完成
// 原生搜索页跳转，成功（opened）后再关插件页露出已跳转的搜索页；
// v1.2.2/v1.2.3 先关页后调 search，实测只关插件不跳转，正是被卸载
// 处置拦下。反过来 v1.2.1 只调 search 不关页，原生搜索页在插件覆盖层
// 之下，用户需手动关插件——故成功后关页这一步不能省。
//
// 站点参数（v1.2.6）：SDK 契约 resources.search({keyword?, media?, sites?})，
// sites 为 number[]（站点 id 数组）；宿主实现转路由 query sites='1,2'
// （usePluginExtensions.spec 实证）。搜索前弹窗默认勾选 MP 搜索站点
// （系统设置 IndexerSites，空=全部启用，与原生 SearchBarDialog 口径一致），
// 用户可自选/全选，确认后把所选 id 数组传给 SDK 真正生效。
//
// 返回状态：
//   { status: 'opened' }      已跳转原生搜索并关闭插件页
//   { status: 'unsupported' } SDK 不可用，未关页面，调用方复制关键词降级
//   { status: 'failed', error } search 失败，未关页面，调用方提示+复制降级

export function buildSearchKeyword(unit) {
  if (!unit) return ''
  return unit.kind === 'tv'
    ? `${unit.title} S${String(unit.season).padStart(2, '0')}`
    : unit.title
}

export function isNativeSearchSupported(sdk) {
  return !!(
    sdk &&
    typeof sdk.supports === 'function' &&
    sdk.supports('resources.search') &&
    sdk.resources &&
    typeof sdk.resources.search === 'function'
  )
}

// 站点 id 清洗：只保留正整数、去重、保序。空数组表示未指定站点。
export function normalizeSiteIds(sites) {
  const seen = new Set()
  const out = []
  for (const value of sites || []) {
    const id = Number(value)
    if (!Number.isInteger(id) || id <= 0 || seen.has(id)) continue
    seen.add(id)
    out.push(id)
  }
  return out
}

// 弹窗默认勾选：后端标记 is_search 的站点（MP 搜索站点口径）。
export function defaultSelectedSiteIds(sites) {
  return normalizeSiteIds(
    (sites || []).filter(site => site && site.is_search).map(site => site.id))
}

export function allSiteIds(sites) {
  return normalizeSiteIds((sites || []).map(site => site && site.id))
}

export async function openNativeSearch({ sdk, keyword, sites, closePlugin } = {}) {
  if (!isNativeSearchSupported(sdk)) {
    return { status: 'unsupported' }
  }
  const siteIds = normalizeSiteIds(sites)
  const options = siteIds.length ? { keyword, sites: siteIds } : { keyword }
  let result
  try {
    // 组件保持挂载调用：宿主完成原生搜索页跳转后返回 opened。
    result = await sdk.resources.search(options)
  } catch (error) {
    return { status: 'failed', error }
  }
  if (result && result.success === false) {
    const error = new Error(result.message || '跳转失败')
    if (result.code) error.code = result.code
    return { status: 'failed', error }
  }
  // 跳转已触发，再关插件覆盖层露出原生搜索页。
  if (typeof closePlugin === 'function') closePlugin()
  return { status: 'opened' }
}
