# Emby元数据翻译（embymetatranslate）

豆瓣中文优先 + AI 兜底，翻译演员/角色/简介/分集简介（标题默认不翻），
译文写神医 cachepro override json + Emby People API 回写，不写 nfo。
与老 ETK 双跑对照：一期只做增量，不碰存量 override 全量。

## 定案对齐（2026-12-24 用户逐项拍板）

1. 写 override + People 回写，nfo 写出为二期可选项
2. 媒体库多选，默认不处理任何库（NSFW 由勾选决定）
3. AI 默认 MP 自带（LLMHelper，读 MP 的 LLM_* 配置），可单独配置 endpoint/模型/key（用户自填）
4. 整理完成自动（默认关，手动验证后开）+ 手动扫描带上限 + 每日 03:30 增量（近 7 天、上限 50）
5. 老 ETK 不动、双跑对照
6. 独立新插件，与现有 10 插件隔离

## ⚠️ 注意事项：需挂载神医元数据缓存根目录

插件把译文写入神医元数据缓存根目录（神医「构建」设置中「元数据源
缓存根目录」所指目录）的 override 层，需把该目录挂载到 MP 容器
`/emby-cachepro`：

```yaml
volumes:
  - <神医元数据缓存根目录对应的宿主机目录>:/emby-cachepro
```

插件侧目标路径可在设置页配置，默认 `/emby-cachepro`（改了挂载目标要同步改）。

- **未挂载时 override 写入不可用**，翻译不会落盘；插件设置页/状态页顶部
  有醒目提示，运行时自检（状态页与 `/status` API 的
  `cachepro_mounted`/`cachepro_writable`/`cachepro_message`）会明确报
  「未挂载」及挂载方法，不会静默失败。
- **加挂载需重建 MP 容器**（配置在 /config 卷与 PG 中，重建不丢配置，
  预计 MP 重启 1 次，部署前核整理通知聚合缓冲）。
- 神医构建档位：优先使用缓存 / 在线刮削并缓存 / 仅使用覆盖缓存
  （覆盖缓存总是优先于联网刮削）/ 关闭。作者本机现行「在线刮削并缓存」，
  此模式下 override 译文是否仍被消费、会不会被联网刮削覆盖，以真机
  小样本实证结论为准（见部署报告）；插件不替用户改神医档位。
- 作者本机源路径为 `Docker/embyserver/config/cachepro`（cachepro 为自定名），2026-12-24
  用户已批准给 MP 增加此挂载并与装插件合并同一次重建。

## 本地验证

- core 纯逻辑单测 16/16 通过（翻译判定、override 生成/原子写+备份、缓存、上限、重试冷却、演员上限、质量分、分集、类型归一、自建不覆盖、库过滤 fail-closed）
- 设置页用 MP 标准 Vuetify 网格（cols=12 / md 分栏，与 HRRedirect 同模式）；
  本地无 Playwright/Chromium，未做 mock 截图，真机硬刷新后需看手机端
- 未验证：豆瓣接口实际返回、MP LLMHelper 真机调用、People 回写端点、
  TransferComplete 事件字段、override 写后神医消费效果——均需挂载拍板后真机小样本验证

## 1.0.1（2026-12-24 真机入库实测修复）

- Bug1 电影误判 tv：MP MediaType 的 str() 是 `MediaType.MOVIE`、value 是
  「电影」，1.0.0 两种形态都命不中。改为归一判定覆盖枚举/value/name/中英文。
- Bug2 新入库无 override 永远失败：神医只写普通缓存不生成 override。
  改为不存在时插件自建——电影用 MP 内置 TMDB details（含 casts，与样本
  all.json 同构）；剧集按季集自建分集文件（tv credits + 分集 meta，
  主演 credits.cast 纳入翻译）。自建绝不覆盖已有文件，备份目录记
  `.created.json` 新建标记可回滚删除；译文未取得不落盘，避免英文
  override 冻结神医后续联网刮削。
- Bug3 整理完成自动触发未做库过滤：改为按 Emby 查条目所在库，只处理
  已选库，查不到归属 fail-closed 跳过并记日志。

## 1.0.2（2026-12-24 演员保留口径定案）

- 演员保留上限默认 50 个全翻（姓名+角色），51 名以后演员从 override 删除；
  导演/制片等 crew 全部删除（老 ETK 口径为上限 30、crew 全保留，本插件按
  用户定案）。删无头像时从后面补位到上限；剧集分集 cast+guest_stars 同口径。
- AI 翻译分批（15 条/批，漏译 5 条/批重试一轮并记日志）：此前 50 人
  姓名+角色单批喂 AI 只返回前 30，31-50 角色残留英文。

## 1.0.3（2026-12-24 People 改名 payload 修复）

- 根因：MP RequestUtils 默认头冲掉 `json=` 自动设置的 Content-Type，
  Emby 绑不到 DTO，POST /emby/Items/{Id} 报 400
  `Value cannot be null. (Parameter 'source')`（ItemUpdateService
  UpdateItem_Patch4 集合字段 ToList 空引用）。同一 payload 用 urllib 或
  显式带 `Content-Type: application/json` 均 204。
- 改名 payload 改白名单构造（core.build_person_payload）：保留
  Id/Type/ProviderIds 等，集合字段补空数组，LockedFields 加 Name 防
  后续刷新改回英文；失败逐人记状态与响应摘要，不中断整批。
- People 改名需管理员 Key（设置页可选填，留空用 MP 媒体服务器 Key）。

## 1.0.4（2026-12-24 调用优化包）

- 已处理跳过：成功处理记录指纹（override 文件内容哈希 + 关键配置签名 +
  People 英文名残留数 + 刷新状态，存插件数据、上限 2000 条删最旧）。
  扫描/重复触发指纹命中且残留清零整条跳过（零接口调用）；override 被
  外部改动或关键配置变化指纹失效重跑；手动 /process 默认强制重跑
  （force=false 时走指纹）。
- 无改动不刷新不查 People：changed=0 且非新建时不触发 FullRefresh；
  People 残留未清零时只补 People 回写、不重翻不刷新；上次刷新失败
  只补刷新。无指纹的已中文条目首次走一轮 People 确认残留并建指纹，
  之后零调用。
- 剧集去重：一次处理内 tv.details 与季分集列表各取 1 次、豆瓣按剧
  只查 1 次（整季 50 集自建 TMDB 100→2、豆瓣 50→1）。
- 事件合并：整理完成同条目 10 分钟窗口只开一个延迟任务，多集事件
  集数累积合并处理、库归属只查一次；窗口内新集数不误跳过。

## 1.0.5（2026-12-25 数据页）

- 数据页四部分：概览卡（已处理条目/累计更新词条/翻译缓存/缓存命中/
  People 累计改名/指纹跳过）、缓存统计（总量、AI/豆瓣来源分布、命中率
  =命中次数/(命中次数+缓存条数)、最近更新 20 条）、最近处理记录 20 条
  （history 上限 50 条滚动）、健康状态（挂载自检/已选库/自动触发/
  每日 Cron/重试冷却/最近一次结果）。
- 累计计数器（stats）自 1.0.5 上线后开始计，页面标注统计起始日期；
  缓存条数/命中总数/已处理数用现有数据真实值。计数在 process 统一
  收尾累加，scan/事件/手动不重复计。`/status` 同步扩展
  stats/cache/history/health 字段。

## 1.0.6（2026-12-25 ETK 八项对齐）

1. 项目间延迟可配（默认 0.5 秒，批量扫描/每日增量生效）+ AI 批次间隔
   可配（默认 1.5 秒）。
2. 豆瓣冷却可配（默认 1 秒）+ 类级锁串行，所有路径统一。
3. 角色前缀按 ETK：动画「配」/非动画「饰」（genres 判定，剧集带入）、
   空角色填「配音/演员」、通用角色不加、中文角色去空格；未译英文角色
   不加前缀防冻结重试。
4. 无头像按 ETK：无条件过滤全部无头像再截上限（覆盖 1.0.2 补位定案）；
   指纹版本 bump + 四开关进配置签名，旧条目自动失效重处理。
5. TMDB 继续直接调用 MP 内置 TmdbApi（pass）。
6. 豆瓣取数改复用 MP 内置豆瓣模块：chain.match_doubaninfo 按
   IMDb/片名+年份匹配条目 → movie/tv_credits 取演职员（latin_name
   匹配）；弃用 1.0.5 网页 suggest 接口（不带演职员、恒空静默失败）。
   失败/未匹配记日志可见。
7. 翻译模式快速（50 条/批无上下文）/顾问（30 条/批带片名+年份，
   默认对齐 ETK 现行），temperature 0，漏译 5 条/批重试；四条提示词
   配置字段默认值抄 ETK 内置原文，用户改后生效、清空回默认。
   MP 自带 LLMHelper 未证实支持 system 角色，system+user 拼单条；
   单独配置 endpoint 路径用真 system 消息。
8. 四对象开关：演员角色/简介/分集简介默认开、片名默认关（对齐 ETK
   现行）；片名翻译 TMDB 中文别名优先、AI 兜底（title 提示词）。
