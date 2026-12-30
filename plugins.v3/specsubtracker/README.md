# 特效字幕记录（SpecSubTracker）

监听 MoviePilot `DownloadAdded` 事件：种子标题/副标题/标签任一含「特效」，
即按媒体身份（TMDB）+季集记录特效字幕映射，并累计观测计数与命中来源分布
（标题/副标题/标签、标签独有占比）。只记录不干预：不改名、不写 Emby、
不提交下载。

映射供其他插件跨插件读取：`get_data("records", plugin_id="SpecSubTracker")`，
记录格式 `{key, tmdb_id, kind, season, episodes, scope, hit_fields,
media_title, torrent_title, site_name, username, count, first_at, updated_at}`，
`episodes` 为空表示整季/整部范围。非特效下载不删除已有记录（记录表达
「曾下载特效版本」，多版本共存/下载失败时不误删已知特效）。
