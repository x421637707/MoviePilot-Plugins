"""媒体库洗版助手的数据模型。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class ScanTriggerData(BaseModel):
    """触发扫描接口的业务数据。"""

    queued: bool = Field(description="是否已加入后台扫描队列")
    scan_id: str = Field(default="", description="本次体检任务标识，排队失败时为空")


class ScanJob(BaseModel):
    """一次体检任务的状态机：扫描进度、失败与取消都持久化。"""

    scan_id: str = Field(default="", description="体检任务标识，格式 YYYYMMDD-HHMMSS")
    state: str = Field(default="idle", description="任务状态：idle / scanning / done / failed / cancelled")
    current_library: str = Field(default="", description="当前正在体检的媒体库")
    processed: int = Field(default=0, description="已体检的文件数")
    total_estimate: int = Field(default=0, description="预估文件总数，未知时为 0")
    percent: int = Field(default=0, description="完成百分比，0-100")
    elapsed_seconds: float = Field(default=0.0, description="已耗时（秒）")
    error: str = Field(default="", description="失败或取消原因，中文")
    started_at: str = Field(default="", description="开始时间")
    finished_at: str = Field(default="", description="结束时间")
    cancel_requested: bool = Field(default=False, description="是否已请求取消")


class ConfigSnapshot(BaseModel):
    """产生一份体检报告时的配置快照，用于判断报告是否已过期。"""

    libraries: List[str] = Field(default_factory=list, description="体检范围的媒体库选择")
    library_rule_map: Dict[str, str] = Field(default_factory=dict, description="自定义规则映射表")
    specsub_keywords: str = Field(default="", description="特效字幕关键词")
    cron: str = Field(default="", description="定时体检表达式")
    server_name: str = Field(default="", description="使用的媒体服务器")


class LibraryOption(BaseModel):
    """媒体库下拉选项。"""

    id: str = Field(description="媒体库 ID")
    name: str = Field(description="媒体库名称")
    collection_type: str = Field(default="", description="集合类型，movies 表示电影库")


class SpecSummary(BaseModel):
    """媒体文件的精简规格。"""

    resolution: str = Field(default="", description="分辨率标记")
    source: str = Field(default="", description="片源类型")
    video: str = Field(default="", description="视频编码与位深")
    dynamic_range: str = Field(default="", description="动态范围，如 DoVi / HDR10")
    audio: str = Field(default="", description="音频编码与声道")
    cnsub: bool = Field(default=False, description="是否含中文字幕")
    chs: bool = Field(default=False, description="是否含简体字幕")
    cht: bool = Field(default=False, description="是否含繁体字幕")
    specsub: bool = Field(default=False, description="是否含特效字幕")
    specsub_titles: List[str] = Field(default_factory=list, description="命中的特效字幕标题")
    cnsub_source: str = Field(default="", description="中字结论来源：stream 字幕流 / audio 音轨豁免 / library 国产库兜底 / none")
    audio_languages: List[str] = Field(default_factory=list, description="音频流语言标记")
    size_gb: float = Field(default=0.0, description="文件体积（GB）")


class WashItem(BaseModel):
    """单个媒体文件的体检结果。"""

    id: str = Field(description="媒体服务器条目 ID")
    title: str = Field(description="媒体标题")
    year: str = Field(default="", description="年份")
    library: str = Field(default="", description="所属媒体库")
    level: int = Field(default=0, description="命中档位分数，最高档等于 max_level，0 表示未命中")
    max_level: int = Field(default=0, description="规则组最高档位")
    tier: int = Field(default=0, description="命中层序号，1 为最优档")
    status: str = Field(default="", description="判定状态：matched / unmatched / unsupported / error")
    reason: str = Field(default="", description="判定说明")
    file_name: str = Field(default="", description="文件名")
    tmdb_id: str = Field(default="", description="TMDB 标识，用于按 ID 搜索洗版资源")
    media_type: str = Field(default="movie", description="媒体类型：movie 或 tv")
    season: int = Field(default=0, description="季号，剧集条目使用")
    episode: int = Field(default=0, description="集号，剧集条目使用")
    series_name: str = Field(default="", description="剧名，剧集条目使用，取自媒体服务器 SeriesName")
    series_id: str = Field(default="", description="剧集在媒体服务器的条目 ID，取自 SeriesId，用于按季聚合")
    rule_group: str = Field(default="", description="本条目实际使用的过滤规则组")
    season_wash: bool = Field(default=False, description="是否因同季整季洗版而纳入")
    wash_reason: str = Field(default="", description="纳入洗版的原因，整季洗版时说明同季情况")
    candidate_status: str = Field(default="none", description="候选状态：none / searching / ready / submitted")
    submitted: bool = Field(default=False, description="是否已提交过洗版下载")
    spec: SpecSummary = Field(default_factory=SpecSummary, description="规格摘要")


class WashSeason(BaseModel):
    """一季剧集的聚合体检结果：报告主视图按季一行，集级明细保留在 episodes 里。"""

    key: str = Field(description="季的稳定键，格式 season:库名|剧集标识|Sxx，剧集标识优先用媒体服务器剧集 ID")
    library: str = Field(default="", description="所属媒体库")
    tmdb_id: str = Field(default="", description="TMDB 标识，用于按 ID 搜索洗版资源")
    title: str = Field(default="", description="剧名")
    year: str = Field(default="", description="年份")
    season: int = Field(default=0, description="季号")
    episode_total: int = Field(default=0, description="本季已体检的总集数")
    washable_episodes: List[int] = Field(default_factory=list, description="待洗版的集号列表，整季洗版时为本季全部集号")
    missing_episodes: List[int] = Field(default_factory=list, description="缺集的集号列表，仅对已完整扫描的库计算")
    below_top_count: int = Field(default=0, description="低于最高档的集数")
    no_specsub_count: int = Field(default=0, description="无特效字幕的集数")
    current_level: int = Field(default=0, description="本季现有最高档位分数，即季内各集 level 的最大值")
    target_level: int = Field(default=0, description="目标档位分数，即规则组最高档位")
    rule_group: str = Field(default="", description="本季使用的过滤规则组")
    wash_reason: str = Field(default="", description="纳入洗版的原因，例如本季几集低于最高档、几集无特效字幕")
    candidate_status: str = Field(default="none", description="候选状态：none / searching / ready / submitted")
    submitted_count: int = Field(default=0, description="已提交的集数")
    episodes: List[WashItem] = Field(default_factory=list, description="本季集级明细，按集号排序")


class WashReport(BaseModel):
    """一次体检的完整结果。"""

    scanned_at: str = Field(default="", description="扫描完成时间")
    duration_seconds: float = Field(default=0.0, description="扫描耗时")
    libraries: List[str] = Field(default_factory=list, description="参与扫描的媒体库")
    rule_group: str = Field(default="", description="使用的过滤规则组，多个规则组时为空，见 rule_groups")
    rule_groups: List[str] = Field(default_factory=list, description="本次体检实际用到的全部过滤规则组")
    max_level: int = Field(default=0, description="规则组最高档位，多个规则组时取各组最大值")
    max_levels: Dict[str, int] = Field(default_factory=dict, description="每个规则组的最高档位")
    item_types: str = Field(default="Movie,Series", description="已废弃：扫描的条目类型，保留读兼容")
    submit_mode: str = Field(default="confirm", description="已废弃：提交模式，统一为确认提交，保留读兼容")
    total: int = Field(default=0, description="扫描条目数（集级口径）")
    specsub_count: int = Field(default=0, description="含特效字幕的条目数（集级口径）")
    below_top: int = Field(default=0, description="低于最高档位的条目数（集级口径）")
    no_specsub: int = Field(default=0, description="已判定且不含特效字幕的条目数（集级口径）")
    unknown: int = Field(default=0, description="无法判定的条目数（集级口径）")
    season_wash_count: int = Field(default=0, description="已废弃：整季洗版额外纳入的条目数，保留读兼容")
    washable_count: int = Field(default=0, description="可洗版的部/季数")
    truncated: bool = Field(default=False, description="是否因 5000 条上限被截断，部分媒体库未完成")
    washable_episodes: int = Field(default=0, description="待洗版的总集数")
    errors: List[str] = Field(default_factory=list, description="扫描过程中的错误与跳过说明")
    items: List[WashItem] = Field(default_factory=list, description="按档位从低到高排序的条目（集级明细）")
    seasons: List[WashSeason] = Field(default_factory=list, description="按季聚合的剧集视图，电影不在其中")
    config_snapshot: ConfigSnapshot = Field(default_factory=ConfigSnapshot, description="产生本报告时的配置快照")


class ReportView(BaseModel):
    """报告查询接口的业务数据。"""

    running: bool = Field(default=False, description="是否正在扫描")
    progress: str = Field(default="", description="当前扫描进度")
    report: Optional[WashReport] = Field(default=None, description="最近一次体检结果")
    scan_job: Optional[ScanJob] = Field(default=None, description="体检任务状态")
    config_stale: bool = Field(default=False, description="配置已变更，上次体检结果可能已过期")


class ConfigView(BaseModel):
    """配置查询接口的业务数据。"""

    config: Dict[str, Any] = Field(default_factory=dict, description="当前插件配置")
    libraries: List[LibraryOption] = Field(default_factory=list, description="媒体库列表")
    servers: List[str] = Field(default_factory=list, description="MoviePilot 已连接的媒体服务器")
    rule_groups: List[str] = Field(default_factory=list, description="可用过滤规则组")
    rule_rows: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="自定义映射的页面行，每行含 key、label、library、sub、auto",
    )
    downloaders: List[str] = Field(default_factory=list, description="宿主已配置的下载器名称")
    directories: List[str] = Field(default_factory=list, description="宿主已配置的整理目录名称")
    cron_error: str = Field(default="", description="定时体检表达式无效时的原因")
    server_apikey_set: bool = Field(default=False, description="手动连接的 API Key 是否已设置")
    error: str = Field(default="", description="读取服务器或规则时的错误信息")


class LibraryPreviewRequest(BaseModel):
    """配置页媒体库预览请求：按当前表单值即时读取，不写入插件配置。"""

    server_name: str = Field(default="", description="已连接的媒体服务器名称，留空表示手动连接")
    mediaserver: str = Field(default="emby", description="手动连接时的服务器类型")
    server_host: str = Field(default="", description="手动连接时的服务器地址")
    server_apikey: str = Field(default="", description="手动连接时的 API Key")
    server_username: str = Field(default="", description="取库用户名")


class LibraryListView(BaseModel):
    """媒体库预览接口的业务数据。"""

    libraries: List[LibraryOption] = Field(default_factory=list, description="媒体库列表")
    error: str = Field(default="", description="读取媒体库失败时的错误信息")


class CandidateRequest(BaseModel):
    """候选搜索请求：item_ids 接受电影条目 ID 或季键（season:库名|剧集标识|Sxx）。"""

    item_ids: List[str] = Field(default_factory=list, description="需要搜索候选的展示单元键")


class CandidateEntry(BaseModel):
    """单个洗版候选资源。"""

    id: str = Field(description="候选标识，提交时原样传回")
    site_name: str = Field(default="", description="站点名称")
    title: str = Field(default="", description="种子标题")
    description: str = Field(default="", description="种子副标题")
    size_gb: float = Field(default=0.0, description="种子体积（GB）")
    seeders: int = Field(default=0, description="做种人数")
    level: int = Field(default=0, description="按体检规则组算出的档位分数")
    max_level: int = Field(default=0, description="规则组最高档位")
    tier: int = Field(default=0, description="命中层序号，1 为最优档")
    status: str = Field(default="", description="判定状态：matched / unmatched / unsupported / error")
    resolution: str = Field(default="", description="分辨率标记")
    source: str = Field(default="", description="片源类型")
    dynamic_range: str = Field(default="", description="动态范围")
    specsub: bool = Field(default=False, description="是否含特效字幕")
    cnsub: bool = Field(default=False, description="是否含中文字幕")
    free: bool = Field(default=False, description="是否免费下载")
    upgrade: bool = Field(default=False, description="档位是否高于当前文件")


class CandidateGroup(BaseModel):
    """一个展示单元（电影或一季）对应的候选列表。"""

    item_id: str = Field(default="", description="展示单元键：电影为体检条目 ID，剧集为季键")
    kind: str = Field(default="movie", description="展示单元类型：movie 电影 / season 剧集季")
    title: str = Field(default="", description="媒体标题，剧集为剧名 Sxx")
    season: int = Field(default=0, description="季号，剧集单元使用")
    episodes: List[int] = Field(default_factory=list, description="本单元待洗版的集号，电影为空")
    current_level: int = Field(default=0, description="当前文件档位分数")
    max_level: int = Field(default=0, description="规则组最高档位")
    error: str = Field(default="", description="搜索失败原因")
    candidates: List[CandidateEntry] = Field(default_factory=list, description="候选资源，按档位与做种数排序")


class CandidateListView(BaseModel):
    """候选搜索接口的业务数据。"""

    groups: List[CandidateGroup] = Field(default_factory=list, description="按展示单元分组的候选")


class SubmitRequest(BaseModel):
    """单个候选提交请求。"""

    item_id: str = Field(default="", description="展示单元键：电影为体检条目 ID，剧集为季键")
    candidate_id: str = Field(default="", description="候选标识")
    episodes: List[int] = Field(default_factory=list, description="本次提交的集号，剧集季使用，留空表示该季全部待洗集号")
    confirmed: bool = Field(default=False, description="用户是否已在确认弹窗中明确确认")


class SubmitResult(BaseModel):
    """单个候选提交结果。"""

    item_id: str = Field(default="", description="展示单元键")
    title: str = Field(default="", description="候选种子标题")
    submitted: bool = Field(default=False, description="是否已提交给下载器")
    download_hash: str = Field(default="", description="下载任务哈希")
    message: str = Field(default="", description="结果说明")


class BatchSubmitRequest(BaseModel):
    """批量提交请求：每个展示单元只允许一个候选。"""

    candidates: List[SubmitRequest] = Field(default_factory=list, description="待提交的候选")
    confirmed: bool = Field(default=False, description="用户是否已在确认弹窗中明确确认")


class BatchSubmitResult(BaseModel):
    """批量提交结果。"""

    submitted: int = Field(default=0, description="提交成功的数量")
    failed: int = Field(default=0, description="提交失败的数量")
    results: List[SubmitResult] = Field(default_factory=list, description="逐条提交结果")
