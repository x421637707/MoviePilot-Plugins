// 一剧一卡 / 一系列一卡分组（纯函数，可单测）。
// 输入为筛选后的 unit 列表（unit_key 仍是勾选与批量订阅的粒度），
// 输出卡片列表：{key, kind, title, year, poster, libraries, units,
// totalMissing, wholeSeasons}。分页按卡片，批量总量仍按 units 算。

export function groupUnits(units, sortBy = 'default') {
  const groups = new Map()
  for (const unit of units || []) {
    const isTv = unit.kind === 'tv'
    const groupKey = isTv
      ? `tv:${unit.tmdb_id}`
      : `collection:${unit.collection_id || unit.key}`
    if (!groups.has(groupKey)) {
      groups.set(groupKey, {
        key: groupKey,
        kind: unit.kind,
        tmdb_id: unit.tmdb_id,
        collection_id: unit.collection_id || '',
        title: isTv ? unit.title : (unit.collection_name || unit.title),
        year: unit.year || '',
        poster: unit.poster || '',
        libraries: [...(unit.libraries || [])],
        units: [],
        totalMissing: 0,
        wholeSeasons: 0,
      })
    }
    const group = groups.get(groupKey)
    group.units.push(unit)
    if (!group.poster && unit.poster) group.poster = unit.poster
    if (isTv && unit.year && !group.year) group.year = unit.year
    for (const lib of unit.libraries || []) {
      if (!group.libraries.includes(lib)) group.libraries.push(lib)
    }
    group.totalMissing += (unit.missing || []).length
    if (unit.whole_season) group.wholeSeasons += 1
  }
  const cards = [...groups.values()]
  for (const card of cards) {
    card.units.sort((a, b) => a.kind === 'tv'
      ? (a.season || 0) - (b.season || 0)
      : String(a.year || '').localeCompare(String(b.year || '')) ||
        a.title.localeCompare(b.title, 'zh'))
  }
  if (sortBy === 'missing_desc') cards.sort((a, b) => b.totalMissing - a.totalMissing)
  else if (sortBy === 'missing_asc') cards.sort((a, b) => a.totalMissing - b.totalMissing)
  else if (sortBy === 'year_desc') {
    cards.sort((a, b) => String(b.year || '').localeCompare(String(a.year || '')))
  } else if (sortBy === 'title') cards.sort((a, b) => a.title.localeCompare(b.title, 'zh'))
  else {
    cards.sort((a, b) =>
      (a.kind === b.kind ? 0 : a.kind === 'tv' ? -1 : 1) ||
      a.title.localeCompare(b.title, 'zh'))
  }
  return cards
}

// 卡片勾选态：all 全选 / some 半选 / none 未选（按 unit_key 粒度）
export function cardSelectionState(card, selectedKeys) {
  const selected = new Set(selectedKeys || [])
  const keys = (card.units || []).map(u => u.key)
  const hit = keys.filter(k => selected.has(k)).length
  if (!hit) return 'none'
  return hit === keys.length ? 'all' : 'some'
}

export function toggleCardSelection(card, selectedKeys, value) {
  const keys = (card.units || []).map(u => u.key)
  if (value) return [...new Set([...(selectedKeys || []), ...keys])]
  const drop = new Set(keys)
  return (selectedKeys || []).filter(k => !drop.has(k))
}
