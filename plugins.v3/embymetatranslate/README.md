# Emby元数据翻译（embymetatranslate）一期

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
- 作者本机源路径为 `Docker/embyserver/config/emby-cachepro`，2026-12-24
  用户已批准给 MP 增加此挂载并与装插件合并同一次重建。

## 本地验证

- core 纯逻辑单测 9/9 通过（翻译判定、override 生成/原子写+备份、缓存、上限、重试冷却、演员上限、质量分、分集）
- 设置页用 MP 标准 Vuetify 网格（cols=12 / md 分栏，与 HRRedirect 同模式）；
  本地无 Playwright/Chromium，未做 mock 截图，真机硬刷新后需看手机端
- 未验证：豆瓣接口实际返回、MP LLMHelper 真机调用、People 回写端点、
  TransferComplete 事件字段、override 写后神医消费效果——均需挂载拍板后真机小样本验证
