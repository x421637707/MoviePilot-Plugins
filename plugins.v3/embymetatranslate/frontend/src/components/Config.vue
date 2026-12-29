<template>
  <div class="emt">
    <div class="emt-toolbar">
      <span class="emt-title">Emby元数据翻译</span>
      <div class="emt-sp"></div>
      <div class="emt-actions emt-actions-solo">
        <span class="emt-switchwrap" :class="{ changed: isChanged('enabled') }"><span class="emt-switchlabel">启用插件</span>
          <button type="button" class="emt-sw" role="switch" aria-label="启用插件"
            :aria-checked="config.enabled" :class="{ on: config.enabled }"
            @click="config.enabled = !config.enabled"></button>
        </span>
      </div>
      <button type="button" class="emt-iconbtn pri" title="返回数据页" aria-label="返回数据页" @click="emit('switch')">
        <svg viewBox="0 0 24 24"><path d="M3,11H11V3H3M3,21H11V13H3M13,21H21V13H13M13,3V11H21V3"/></svg>
      </button>
      <button type="button" class="emt-iconbtn pri" title="关闭" aria-label="关闭" @click="emit('close')">
        <svg viewBox="0 0 24 24"><path d="M19,6.41L17.59,5L12,10.59L6.41,5L5,6.41L10.59,12L5,17.59L6.41,19L12,13.41L17.59,19L19,17.59L13.41,12L19,6.41z"/></svg>
      </button>
    </div>

    <div v-if="error" class="emt-msg err" role="alert">{{ error }}</div>

    <div class="emt-layout">
      <div class="emt-navwrap">
        <nav class="emt-nav" ref="navEl" aria-label="设置分区">
          <div class="gh">设置</div>
          <button type="button" v-for="s in sections" :key="s.key" class="ni"
            :data-section="s.key" :class="{ on: section === s.key }"
            :aria-current="section === s.key ? 'page' : undefined"
            :title="s.dotTitle || undefined" @click="section = s.key">
            {{ s.label }}<span v-if="s.dot" class="emt-dot" :class="s.dot" aria-hidden="true"></span>
          </button>
        </nav>
      </div>

      <div class="emt-main emt-config-main">
        <!-- 1 基本设置 -->
        <div v-if="section === 'basic'" class="emt-section">
          <div class="emt-sec-title">基本设置</div>
          <div class="emt-sec-sub">整理完成自动翻译，手动与每日增量兜底</div>
          <div class="emt-alert" :class="{ ok: cachepro.writable }">
            <b>注意事项：需挂载神医元数据缓存根目录。</b>{{ cachepro.message || '把神医元数据缓存根目录挂载到 MP 容器内下方路径。' }}
          </div>
          <div class="emt-swrow" :class="{ changed: isChanged('auto_trigger') }">
            <div>整理完成自动翻译<div class="hint">同条目 10 分钟内事件合并，指纹未变跳过</div></div>
            <button type="button" class="emt-sw" role="switch" aria-label="整理完成自动翻译"
              :aria-checked="config.auto_trigger" :class="{ on: config.auto_trigger }"
              @click="config.auto_trigger = !config.auto_trigger"></button>
          </div>
          <div class="emt-field num emt-indent" :class="{ dim: !config.auto_trigger, changed: isChanged('delay_seconds') }">
            <label for="emt-delay-seconds">整理后延迟（秒）</label>
            <input id="emt-delay-seconds" class="emt-inp" type="number" min="0"
              v-model="config.delay_seconds">
            <div class="hint">等 Emby 入库、核对库归属后再翻译，默认 120；清空保存回默认</div>
          </div>
          <div class="emt-swrow" :class="{ changed: isChanged('notify') }">
            <div>发送通知<div class="hint">仅手动 / 每日增量扫描完成后发汇总；整理完成自动翻译不发通知</div></div>
            <button type="button" class="emt-sw" role="switch" aria-label="发送通知"
              :aria-checked="config.notify" :class="{ on: config.notify }"
              @click="config.notify = !config.notify"></button>
          </div>
          <div class="emt-swrow" :class="{ changed: isChanged('refresh_after') }">
            <div>写后刷新 Emby 元数据<div class="hint">写 override 后触发 Emby 全量元数据刷新消费译文</div></div>
            <button type="button" class="emt-sw" role="switch" aria-label="写后刷新 Emby 元数据"
              :aria-checked="config.refresh_after" :class="{ on: config.refresh_after }"
              @click="config.refresh_after = !config.refresh_after"></button>
          </div>

          <div class="emt-subhead">连接与挂载<span v-if="anyChanged(['cachepro_path','emby_server'])" class="emt-markdot" title="此子区有未保存修改"></span></div>
          <div class="emt-formgrid">
            <div class="emt-field" :class="{ changed: isChanged('cachepro_path') }">
              <label for="emt-cachepro-path">神医元数据缓存根目录（容器内路径）</label>
              <input id="emt-cachepro-path" class="emt-inp" v-model="config.cachepro_path" placeholder="/emby-cachepro">
              <div class="hint">自检：{{ cachepro.writable ? '可写' : '不可写' }} · override 目录{{ cachepro.override_exists ? '存在' : '不存在' }}</div>
            </div>
            <div class="emt-field" :class="{ changed: isChanged('emby_server') }">
              <label for="emt-emby-server">Emby 服务名</label>
              <input id="emt-emby-server" class="emt-inp" v-model="config.emby_server" placeholder="留空取第一个 Emby 服务">
              <div class="hint">多服务时填写服务名区分</div>
            </div>
          </div>
          <div class="emt-subhead">定时与上限<span v-if="anyChanged(scheduleKeys)" class="emt-markdot" title="此子区有未保存修改"></span></div>
          <div class="emt-sec-sub" style="margin-bottom:10px">指纹跳过不占上限名额</div>
          <div class="emt-formgrid">
            <div class="emt-field" :class="{ changed: isChanged('daily_cron') }">
              <label for="emt-daily-cron">每日增量 Cron</label>
              <input id="emt-daily-cron" class="emt-inp emt-cron" v-model="config.daily_cron">
              <div class="hint">默认 30 3 * * *（03:30）；清空保存回默认</div>
            </div>
            <div class="emt-field num" :class="{ changed: isChanged('daily_cap') }">
              <label for="emt-daily-cap">每日增量上限</label>
              <input id="emt-daily-cap" class="emt-inp" type="number" min="0" v-model="config.daily_cap">
              <div class="hint">默认 50（现行配置以保存值为准）；清空保存回默认</div>
            </div>
            <div class="emt-field num" :class="{ changed: isChanged('daily_days') }">
              <label for="emt-daily-days">扫描回溯天数</label>
              <input id="emt-daily-days" class="emt-inp" type="number" min="1" v-model="config.daily_days">
              <div class="hint">手动扫描与每日增量共用：只扫最近 N 天入库条目，默认 7；清空保存回默认</div>
            </div>
            <div class="emt-field num" :class="{ changed: isChanged('manual_cap') }">
              <label for="emt-manual-cap">手动扫描上限</label>
              <input id="emt-manual-cap" class="emt-inp" type="number" min="0" v-model="config.manual_cap">
              <div class="hint">默认 20；清空保存回默认</div>
            </div>
          </div>

          <div class="emt-fold">
            <button type="button" class="emt-fold-head" :aria-expanded="advancedOpen"
              @click="advancedOpen = !advancedOpen">
              <span class="emt-fold-title">高级：节流延迟</span><span v-if="anyChanged(throttleKeys)" class="emt-markdot" title="此子区有未保存修改"></span>
              <span class="emt-sec-sub">一般不用改</span>
              <span class="emt-fold-arrow" :class="{ open: advancedOpen }" aria-hidden="true">›</span>
            </button>
            <div v-if="advancedOpen" class="emt-fold-body">
              <div class="emt-formgrid">
                <div v-for="f in throttleFields" :key="f.key" class="emt-field num" :class="{ changed: isChanged(f.key) }">
                  <label :for="'emt-' + f.key">{{ f.label }}</label>
                  <input :id="'emt-' + f.key" class="emt-inp" type="number" :step="f.step" min="0"
                    v-model="config[f.key]">
                  <div class="hint">{{ f.hint }}；清空保存回默认</div>
                </div>
              </div>
            </div>
          </div>
        </div>

        <!-- 2 媒体库 -->
        <div v-if="section === 'libraries'" class="emt-section">
          <div class="emt-sec-head">
            <div>
              <div class="emt-sec-title">处理媒体库</div>
              <div class="emt-sec-sub">整理完成自动 / 手动 / 定时都只处理勾选的库；不勾选不处理任何库</div>
            </div>
            <div class="emt-headbtns">
              <span class="emt-chip pri">已选 {{ config.libraries.length }} / {{ libraries.length }}</span>
              <button type="button" class="emt-tonal" :disabled="!libraries.length"
                @click="selectAllLibraries">全选</button>
              <button type="button" class="emt-tonal" :disabled="!config.libraries.length"
                @click="clearLibraries">清空</button>
            </div>
          </div>
          <div v-if="!libraries.length" class="emt-empty">
            {{ loading ? '加载媒体库…' : '未取到媒体库列表（检查 Emby 服务配置后刷新）' }}
          </div>
          <div v-else class="emt-libgrid">
            <button type="button" v-for="lib in libraries" :key="String(lib.value)" class="emt-lib"
              :class="{ on: isSelected(lib.value), changed: isLibraryChanged(lib.value) }" :aria-pressed="isSelected(lib.value)"
              @click="toggleLibrary(lib.value)">
              <span class="box" aria-hidden="true">{{ isSelected(lib.value) ? '✓' : '' }}</span>
              <span class="nm">{{ lib.title }}</span>
            </button>
          </div>
          <div v-if="unknownLibraries.length" class="emt-sec-sub" style="margin-top:10px">
            另有 {{ unknownLibraries.length }} 个已选库不在当前列表中，保存时保留不丢弃。
          </div>
          <div v-if="!config.libraries.length && libraries.length" class="emt-alert warnline">
            当前未选任何库：保存后插件不处理任何库（自动 / 手动 / 定时均跳过）。
          </div>
        </div>

        <!-- 3 翻译内容 -->
        <div v-if="section === 'content'" class="emt-section">
          <div class="emt-sec-title">翻译内容</div>
          <div class="emt-sec-sub">译什么、演职员保留多少、源头不全时怎么补</div>
          <div v-for="item in objectSwitches" :key="item.key" class="emt-swrow" :class="{ changed: isChanged(item.key) }">
            <div>{{ item.label }}<div class="hint">{{ item.hint }}</div></div>
            <button type="button" class="emt-sw" role="switch" :aria-label="item.label"
              :aria-checked="config[item.key]" :class="{ on: config[item.key] }"
              @click="config[item.key] = !config[item.key]"></button>
          </div>

          <div class="emt-subhead">演职员保留<span v-if="anyChanged(['max_actors','add_role_prefix','remove_no_avatar'])" class="emt-markdot" title="此子区有未保存修改"></span></div>
          <div class="emt-sec-sub" style="margin-bottom:4px">演员保留上限内全翻，其余演员与 crew 删除</div>
          <div class="emt-field num" :class="{ changed: isChanged('max_actors') }">
            <label for="emt-max-actors">每条目演员上限</label>
            <input id="emt-max-actors" class="emt-inp" type="number" min="1" v-model="config.max_actors">
            <div class="hint">默认 50；清空保存回默认</div>
          </div>
          <div class="emt-swrow" :class="{ changed: isChanged('add_role_prefix') }">
            <div>角色前缀（动画配 / 非动画饰）<div class="hint">角色名前加「配：」「饰：」前缀区分动画配音与真人出演</div></div>
            <button type="button" class="emt-sw" role="switch" aria-label="角色前缀"
              :aria-checked="config.add_role_prefix" :class="{ on: config.add_role_prefix }"
              @click="config.add_role_prefix = !config.add_role_prefix"></button>
          </div>
          <div class="emt-swrow" :class="{ changed: isChanged('remove_no_avatar') }">
            <div>删除无头像演员<div class="hint">先删无头像再截上限，不补位</div></div>
            <button type="button" class="emt-sw" role="switch" aria-label="删除无头像演员"
              :aria-checked="config.remove_no_avatar" :class="{ on: config.remove_no_avatar }"
              @click="config.remove_no_avatar = !config.remove_no_avatar"></button>
          </div>

          <div class="emt-subhead">源头补全<span v-if="anyChanged(['source_recheck_enabled','source_recheck_daily_cap'])" class="emt-markdot" title="此子区有未保存修改"></span></div>
          <div class="emt-swrow" :class="{ changed: isChanged('source_recheck_enabled') }">
            <div>源头补全复查<div class="hint">演职不完整条目排队复查，源头补齐后混合补全</div></div>
            <button type="button" class="emt-sw" role="switch" aria-label="源头补全复查"
              :aria-checked="config.source_recheck_enabled" :class="{ on: config.source_recheck_enabled }"
              @click="config.source_recheck_enabled = !config.source_recheck_enabled"></button>
          </div>
          <div class="emt-field num emt-indent" :class="{ dim: !config.source_recheck_enabled, changed: isChanged('source_recheck_daily_cap') }">
            <label for="emt-recheck-cap">每日补全上限</label>
            <input id="emt-recheck-cap" class="emt-inp" type="number" min="0"
              v-model="config.source_recheck_daily_cap">
            <div class="hint">默认 20；清空保存回默认</div>
          </div>
        </div>

        <!-- 4 AI 与豆瓣 -->
        <div v-if="section === 'ai'" class="emt-section">
          <div class="emt-sec-title">AI 与豆瓣</div>
          <div class="emt-sec-sub">豆瓣中文优先，AI 兜底</div>
          <div class="emt-swrow" :class="{ changed: isChanged('douban_enabled') }">
            <div>豆瓣中文优先<div class="hint">关闭后全部走 AI 翻译</div></div>
            <button type="button" class="emt-sw" role="switch" aria-label="豆瓣中文优先"
              :aria-checked="config.douban_enabled" :class="{ on: config.douban_enabled }"
              @click="config.douban_enabled = !config.douban_enabled"></button>
          </div>
          <div class="emt-formgrid" style="margin-top:10px">
            <div class="emt-field" :class="{ changed: isChanged('ai_mode') }">
              <label for="emt-ai-mode">AI 来源</label>
              <select id="emt-ai-mode" class="emt-inp" v-model="config.ai_mode">
                <option value="mp">MP 自带 AI</option>
                <option value="custom">单独配置</option>
              </select>
              <div class="hint">默认用 MP 自带 AI；单独配置时填 Endpoint / 模型 / Key</div>
            </div>
            <div class="emt-field" :class="{ changed: isChanged('ai_translate_mode') }">
              <label for="emt-ai-translate-mode">翻译模式</label>
              <select id="emt-ai-translate-mode" class="emt-inp" v-model="config.ai_translate_mode">
                <option value="quality">顾问模式（带片名年份，30 条/批）</option>
                <option value="fast">快速模式（无上下文，50 条/批）</option>
              </select>
              <div class="hint">顾问模式带片名与年份上下文；快速模式只发词条列表</div>
            </div>
          </div>
          <div v-if="config.ai_mode !== 'custom'" class="emt-oneline dimline">
            MP 自带 AI：使用 MP 系统 AI 配置，Endpoint / 模型 / AI Key 无需填写（AI Key {{ aiKeyStatus }}，当前不使用）。
          </div>
          <template v-else>
            <div class="emt-formgrid" style="margin-top:14px">
              <div class="emt-field" :class="{ changed: isChanged('ai_endpoint') }">
                <label for="emt-ai-endpoint">AI Endpoint</label>
                <input id="emt-ai-endpoint" class="emt-inp" v-model="config.ai_endpoint"
                  placeholder="OpenAI 兼容地址，如 https://api.example.com/v1">
                <div v-if="!String(config.ai_endpoint || '').trim()" class="hint warntext">未填写时 AI 兜底会被跳过</div>
              </div>
              <div class="emt-field" :class="{ changed: isChanged('ai_model') }">
                <label for="emt-ai-model">AI 模型</label>
                <input id="emt-ai-model" class="emt-inp" v-model="config.ai_model">
                <div v-if="!String(config.ai_model || '').trim()" class="hint warntext">未填写时 AI 兜底会被跳过</div>
              </div>
            </div>
            <div class="emt-field emt-cred" style="margin-top:14px" :class="{ changed: isChanged('ai_key') }">
              <div class="emt-cred-head">
                <label for="emt-secret-ai_key">AI Key（单独配置时）</label>
                <span class="emt-chip" :class="secretStatusCls('ai_key')">{{ secretStatus('ai_key') }}</span>
              </div>
              <div class="emt-cred-row">
                <input id="emt-secret-ai_key" class="emt-inp" type="password" autocomplete="off"
                  v-model="secrets.ai_key" :placeholder="secretPlaceholder('ai_key')">
                <button type="button" v-if="hasSecret('ai_key') && !cleared.ai_key" class="emt-tonal"
                  @click="cleared.ai_key = true; secrets.ai_key = ''">清除</button>
                <button type="button" v-if="cleared.ai_key" class="emt-tonal"
                  @click="cleared.ai_key = false">撤销清除</button>
              </div>
              <div class="hint">{{ cleared.ai_key ? '保存后将清空此项' : '随 AI 请求发送；留空保存不修改，填写新值覆盖，点清除才清空' }}</div>
            </div>
          </template>

          <div class="emt-subhead">凭据<span v-if="anyChanged(credKeys)" class="emt-markdot" title="此子区有未保存修改"></span></div>
          <div class="emt-sec-sub">
            已配置的凭据不回显明文；留空保存不修改，填写新值覆盖，点清除才清空。
          </div>
          <div class="emt-credlist">
            <div v-for="f in credFields" :key="f.key" class="emt-field emt-cred" :class="{ changed: isChanged(f.key) }">
              <div class="emt-cred-head">
                <label :for="'emt-secret-' + f.key">{{ f.label }}</label>
                <span class="emt-chip" :class="secretStatusCls(f.key)">{{ secretStatus(f.key) }}</span>
                <span v-if="f.unused" class="emt-chip warn">当前版本未使用</span>
              </div>
              <div class="emt-cred-row">
                <input :id="'emt-secret-' + f.key" class="emt-inp" type="password" autocomplete="off"
                  v-model="secrets[f.key]" :placeholder="secretPlaceholder(f.key)">
                <button type="button" v-if="hasSecret(f.key) && !cleared[f.key]" class="emt-tonal"
                  @click="cleared[f.key] = true; secrets[f.key] = ''">清除</button>
                <button type="button" v-if="cleared[f.key]" class="emt-tonal"
                  @click="cleared[f.key] = false">撤销清除</button>
              </div>
              <div class="hint">{{ cleared[f.key] ? '保存后将清空此项' : f.hint }}</div>
            </div>
          </div>

          <div class="emt-fold">
            <button type="button" class="emt-fold-head" :aria-expanded="promptsOpen"
              @click="promptsOpen = !promptsOpen">
              <span class="emt-fold-title">提示词</span><span v-if="anyChanged(promptKeys)" class="emt-markdot" title="提示词有未保存修改"></span>
              <span class="emt-chip" :class="{ pri: customizedPromptCount }">
                {{ customizedPromptCount ? `已自定义 ${customizedPromptCount}/4` : '未自定义 · 跟随内置' }}
              </span>
              <span class="emt-fold-arrow" :class="{ open: promptsOpen }" aria-hidden="true">›</span>
            </button>
            <div v-if="promptsOpen" class="emt-fold-body">
              <div class="emt-sec-sub" style="margin-bottom:10px">
                留空即跟随内置提示词，插件升级更新内置版时自动跟上；填了内容才算自定义并固定使用该文本。
              </div>
              <div class="emt-subtabs inline" role="tablist" aria-label="提示词种类">
                <button type="button" v-for="p in promptTabs" :key="p.key" class="emt-subtab" role="tab"
                  :aria-selected="promptTab === p.key"
                  :class="{ on: promptTab === p.key }" @click="promptTab = p.key">
                  {{ p.label }}<span v-if="isPromptCustomized(p.key) || isChanged(p.key)" class="emt-tabdot" :class="{ dirtydot: isChanged(p.key) }" :title="isChanged(p.key) ? '有未保存修改' : '已自定义'"></span>
                </button>
              </div>
              <div class="emt-field" style="margin-top:12px" :class="{ changed: isChanged(promptTab) }">
                <label :for="'emt-' + promptTab">{{ promptTabLabel }}提示词</label>
                <textarea :id="'emt-' + promptTab" class="emt-inp" v-model="config[promptTab]"
                  :placeholder="promptPlaceholder"></textarea>
                <div class="hint">{{ promptHint }}</div>
              </div>
              <div class="emt-fold-actions">
                <button type="button" class="emt-tonal" :disabled="!isPromptCustomized(promptTab)"
                  @click="clearPrompt">清空当前项（跟随内置）</button>
                <span class="emt-sec-sub">清空后保存生效，不再固定旧文本</span>
              </div>
            </div>
          </div>
        </div>

      </div>
    </div>

    <div v-if="emptyLibConfirm" class="emt-confirm" role="alertdialog" aria-label="未选择媒体库确认">
      <span>未选择任何媒体库，保存后插件不处理任何库。确认保存？</span>
      <div class="emt-headbtns">
        <button type="button" class="emt-tonal" @click="emptyLibConfirm = false; section = 'libraries'">返回选择</button>
        <button type="button" class="emt-primary" @click="doSave">确认保存</button>
      </div>
    </div>

    <div class="emt-footbar">
      <span v-if="dirty" class="emt-dirty">● {{ changedSectionLabels.join('、') }} 有未保存修改</span>
      <div class="emt-sp"></div>
      <button type="button" class="emt-tonal" :disabled="!dirty" @click="reset">取消</button>
      <button type="button" class="emt-primary" :disabled="saving" @click="save">
        {{ saving ? '保存中…' : '保存配置' }}
      </button>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import '../ui.css'

const props = defineProps({
  initialConfig: { type: Object, default: () => ({}) },
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: 'EmbyMetaTranslate' },
  sourcePluginId: { type: String, default: '' },
})
const emit = defineEmits(['save', 'close', 'switch'])

const DEFAULTS = {
  enabled: false, auto_trigger: false, notify: true, libraries: [],
  emby_server: '', cachepro_path: '/emby-cachepro',
  ai_mode: 'mp', ai_endpoint: '', ai_model: '',
  douban_enabled: true, max_actors: 50, add_role_prefix: true,
  remove_no_avatar: true, manual_cap: 20, daily_cap: 50, daily_days: 7,
  daily_cron: '30 3 * * *', delay_seconds: 120, refresh_after: true,
  item_delay_seconds: 0.5, ai_batch_delay_seconds: 1.5,
  douban_cooldown_seconds: 1, ai_translate_mode: 'quality',
  prompt_fast: '', prompt_quality: '', prompt_overview: '', prompt_title: '',
  translate_actors: true, translate_title: false, translate_overview: true,
  translate_episode_overview: true,
  source_recheck_enabled: true, source_recheck_daily_cap: 20,
}
const SECRET_KEYS = ['emby_admin_key', 'ai_key', 'douban_cookie']
// AI Key 随「单独配置」在 AI 区展开；其余凭据在 AI 与豆瓣「凭据」子区
const credFields = [
  { key: 'emby_admin_key', label: 'Emby 管理员 API Key（可选）',
    hint: '用途：演职人员改名回写 Emby 需管理员权限；留空用 MP 媒体服务器 Key' },
  { key: 'douban_cookie', label: '豆瓣 Cookie（可选）', unused: true,
    hint: '当前版本未使用：豆瓣取数走 MP 内置豆瓣模块，此项仅保留备用，填了也不会被读取' },
]
const objectSwitches = [
  { key: 'translate_actors', label: '翻译演员与角色',
    hint: '演员名与角色名译为中文，豆瓣中文优先、AI 兜底' },
  { key: 'translate_title', label: '翻译片名',
    hint: '默认关；TMDB 中文别名优先，无中文名时才用 AI 译片名' },
  { key: 'translate_overview', label: '翻译简介',
    hint: '电影 / 整剧简介译为中文' },
  { key: 'translate_episode_overview', label: '翻译分集简介',
    hint: '每一集的简介译为中文' },
]
const promptTabs = [
  { key: 'prompt_quality', label: '顾问模式', hint: '顾问模式提示词；留空跟随内置' },
  { key: 'prompt_fast', label: '快速模式', hint: '快速模式提示词；留空跟随内置' },
  { key: 'prompt_overview', label: '简介', hint: '占位符 {title} {overview}；留空跟随内置' },
  { key: 'prompt_title', label: '片名', hint: '占位符 {media_type} {title} {year}；留空跟随内置' },
]
const throttleFields = [
  { key: 'item_delay_seconds', label: '项目间延迟（秒）', step: '0.1', hint: '批量扫描每条目间隔，默认 0.5' },
  { key: 'ai_batch_delay_seconds', label: 'AI 批次间隔（秒）', step: '0.1', hint: '默认 1.5' },
  { key: 'douban_cooldown_seconds', label: '豆瓣冷却（秒）', step: '0.1', hint: '默认 1' },
]

const section = ref('basic')
const promptTab = ref('prompt_quality')
const promptsOpen = ref(false)
const advancedOpen = ref(false)
const emptyLibConfirm = ref(false)
const loading = ref(false)
const optionsLoaded = ref(false)
const saving = ref(false)
const error = ref('')
const libraries = ref([])
const cachepro = ref({})
const promptDefaults = ref({})
const navEl = ref(null)

function initialState() {
  const init = props.initialConfig || {}
  const state = { ...DEFAULTS }
  Object.keys(DEFAULTS).forEach(k => {
    if (init[k] !== undefined && init[k] !== null) state[k] = init[k]
  })
  state.libraries = [...(state.libraries || [])]
  return state
}
const config = reactive(initialState())
const secrets = reactive({ emby_admin_key: '', ai_key: '', douban_cookie: '' })
const cleared = reactive({ emby_admin_key: false, ai_key: false, douban_cookie: false })
// 已保存基线：取消回到这里（保存后更新），不再回打开时的 initialConfig
const savedState = ref(JSON.parse(JSON.stringify(config)))
const savedSecrets = reactive({
  emby_admin_key: !!String((props.initialConfig || {}).emby_admin_key || '').trim(),
  ai_key: !!String((props.initialConfig || {}).ai_key || '').trim(),
  douban_cookie: !!String((props.initialConfig || {}).douban_cookie || '').trim(),
})
const snapshot = ref(JSON.stringify(config))
// 上次保存的凭据值（仅内存、与 props 同源）：二次保存时不回退到打开时的旧值
const savedSecretValues = {
  emby_admin_key: (props.initialConfig || {}).emby_admin_key ?? '',
  ai_key: (props.initialConfig || {}).ai_key ?? '',
  douban_cookie: (props.initialConfig || {}).douban_cookie ?? '',
}

// 未保存定位：字段→分区映射（凭据留空不算改动、清除/填新值算；数字按数值比）
const FIELD_SECTION = {
  enabled: 'basic', auto_trigger: 'basic', delay_seconds: 'basic', notify: 'basic',
  refresh_after: 'basic', cachepro_path: 'basic', emby_server: 'basic',
  daily_cron: 'basic', daily_cap: 'basic', daily_days: 'basic', manual_cap: 'basic',
  item_delay_seconds: 'basic', ai_batch_delay_seconds: 'basic', douban_cooldown_seconds: 'basic',
  libraries: 'libraries',
  translate_actors: 'content', translate_title: 'content', translate_overview: 'content',
  translate_episode_overview: 'content', max_actors: 'content', add_role_prefix: 'content',
  remove_no_avatar: 'content', source_recheck_enabled: 'content',
  source_recheck_daily_cap: 'content',
  douban_enabled: 'ai', ai_mode: 'ai', ai_translate_mode: 'ai', ai_endpoint: 'ai',
  ai_model: 'ai', ai_key: 'ai', emby_admin_key: 'ai', douban_cookie: 'ai',
  prompt_quality: 'ai', prompt_fast: 'ai', prompt_overview: 'ai', prompt_title: 'ai',
}
const SECTION_LABELS = { basic: '基本设置', libraries: '媒体库', content: '翻译内容', ai: 'AI 与豆瓣' }
const scheduleKeys = ['daily_cron', 'daily_cap', 'daily_days', 'manual_cap',
  'item_delay_seconds', 'ai_batch_delay_seconds', 'douban_cooldown_seconds']
const throttleKeys = ['item_delay_seconds', 'ai_batch_delay_seconds', 'douban_cooldown_seconds']
const credKeys = ['emby_admin_key', 'douban_cookie']
const promptKeys = promptTabs.map(p => p.key)
function eqVal(a, b) {
  if (Array.isArray(a) || Array.isArray(b)) {
    // 多选按集合比：统一字符串类型+排序去重，勾选顺序不算改动
    // （取消再勾选会 append 到末尾，顺序敏感比较会让脏标记永不清）
    const norm = v => [...new Set((Array.isArray(v) ? v : []).map(x => String(x)))].sort()
    const na = norm(a), nb = norm(b)
    return na.length === nb.length && na.every((v, i) => v === nb[i])
  }
  const numeric = v => v !== '' && v !== null && v !== undefined &&
    typeof v !== 'boolean' && Number.isFinite(Number(v))
  if (numeric(a) && numeric(b) && (typeof a === 'number' || typeof b === 'number'))
    return Number(a) === Number(b)
  return a === b
}
const changedFields = computed(() => {
  const out = new Set()
  Object.keys(DEFAULTS).forEach(k => {
    if (!eqVal(config[k], savedState.value[k])) out.add(k)
  })
  SECRET_KEYS.forEach(k => { if (secrets[k] || cleared[k]) out.add(k) })
  return out
})
function isChanged(key) { return changedFields.value.has(key) }
function anyChanged(keys) { return keys.some(k => changedFields.value.has(k)) }
function isLibraryChanged(value) {
  const was = (savedState.value.libraries || []).some(v => String(v) === String(value))
  return was !== isSelected(value)
}
const changedSections = computed(() =>
  Object.keys(SECTION_LABELS).filter(sec =>
    [...changedFields.value].some(k => FIELD_SECTION[k] === sec)))
const changedSectionLabels = computed(() =>
  changedSections.value.map(sec => SECTION_LABELS[sec]))
const dirty = computed(() => changedFields.value.size > 0)

// 导航点：未保存（粉色）优先于需处理提醒（警告色）
function navDot(sec, warn, warnTitle) {
  if (changedSections.value.includes(sec))
    return { dot: 'dirty', dotTitle: warn ? `有未保存修改；${warnTitle}` : '有未保存修改' }
  return { dot: warn ? 'warn' : '', dotTitle: warn ? warnTitle : '' }
}
const sections = computed(() => [
  { key: 'basic', label: '基本设置',
    ...navDot('basic', optionsLoaded.value && !cachepro.value.writable, '神医缓存目录不可写') },
  { key: 'libraries', label: '媒体库',
    ...navDot('libraries', !config.libraries.length, '未选择媒体库，不处理任何库') },
  { key: 'content', label: '翻译内容', ...navDot('content', false, '') },
  { key: 'ai', label: 'AI 与豆瓣',
    ...navDot('ai', aiCustomIncomplete.value, '单独配置未填 Endpoint / 模型，AI 兜底会被跳过') },
])
const aiCustomIncomplete = computed(() =>
  config.ai_mode === 'custom' &&
  (!String(config.ai_endpoint || '').trim() || !String(config.ai_model || '').trim()))
const aiKeyStatus = computed(() => {
  if (cleared.ai_key) return '保存后将清空'
  if (secrets.ai_key) return '已填写新值（保存后生效）'
  return savedSecrets.ai_key ? '已配置' : '未配置（多数服务需要）'
})
const promptHint = computed(() =>
  promptTabs.find(p => p.key === promptTab.value)?.hint || '')
const promptTabLabel = computed(() =>
  promptTabs.find(p => p.key === promptTab.value)?.label || '')
const promptPlaceholder = computed(() =>
  '留空跟随内置提示词；填写后固定使用自定义文本')
function isPromptCustomized(key) {
  const text = String(config[key] || '').trim()
  if (!text) return false
  const def = promptDefaults.value[key]
  // 与内置原文逐字相同不算自定义（旧版「恢复默认」会把内置文本冻进配置）
  return def === undefined || text !== String(def).trim()
}
const customizedPromptCount = computed(() =>
  promptTabs.filter(p => isPromptCustomized(p.key)).length)
const unknownLibraries = computed(() => {
  const known = new Set(libraries.value.map(l => String(l.value)))
  return config.libraries.filter(v => libraries.value.length && !known.has(String(v)))
})

watch(section, async () => {
  await nextTick()
  // 横滚导航时把当前分区滚入视野（宽屏纵排时 inline 滚动无副作用）
  navEl.value?.querySelector('.ni.on')
    ?.scrollIntoView({ inline: 'center', block: 'nearest', behavior: 'smooth' })
})
watch(() => config.libraries, () => { emptyLibConfirm.value = false })

function hasSecret(key) {
  return savedSecrets[key]
}
function secretStatus(key) {
  if (cleared[key]) return '保存后清空'
  if (secrets[key]) return '已填写新值'
  return hasSecret(key) ? '已配置' : '未配置'
}
function secretStatusCls(key) {
  if (cleared[key]) return 'warn'
  if (secrets[key] || hasSecret(key)) return 'ok'
  return ''
}
function secretPlaceholder(key) {
  if (cleared[key]) return '保存后清空'
  return hasSecret(key) ? '已配置（留空不修改）' : '未配置'
}
function isSelected(value) {
  return config.libraries.some(v => String(v) === String(value))
}
function toggleLibrary(value) {
  if (isSelected(value)) {
    config.libraries = config.libraries.filter(v => String(v) !== String(value))
  } else {
    config.libraries = [...config.libraries, value]
  }
}
function selectAllLibraries() {
  const known = libraries.value.map(l => l.value)
  const extra = unknownLibraries.value
  config.libraries = [...known, ...extra]
}
function clearLibraries() {
  config.libraries = []
}
function clearPrompt() {
  config[promptTab.value] = ''
}
function unwrap(response) {
  if (response && typeof response === 'object' && 'success' in response && 'data' in response) {
    if (response.success === false) throw new Error(response.message || '请求失败')
    return response.data
  }
  return response
}
async function loadOptions() {
  if (!props.api || typeof props.api.get !== 'function') return
  loading.value = true
  try {
    const data = unwrap(await props.api.get(`plugin/${props.pluginId}/options`)) || {}
    libraries.value = data.libraries || []
    cachepro.value = data.cachepro || {}
    promptDefaults.value = data.prompt_defaults || {}
    optionsLoaded.value = true
  } catch (err) {
    error.value = `加载选项失败：${err?.message || err}`
  } finally {
    loading.value = false
  }
}
function reset() {
  Object.assign(config, JSON.parse(JSON.stringify(savedState.value)))
  SECRET_KEYS.forEach(k => { secrets[k] = ''; cleared[k] = false })
  emptyLibConfirm.value = false
  error.value = ''
}
function num(value, fallback, min = 0) {
  // 清空（''/null）回默认，不再被 Number('') 变成 0
  if (value === '' || value === null || value === undefined ||
      (typeof value === 'string' && !value.trim())) return fallback
  const n = Number(value)
  return Number.isFinite(n) ? Math.max(min, n) : fallback
}
function save() {
  const cron = String(config.daily_cron || '').trim()
  if (cron && cron.split(/\s+/).length !== 5) {
    error.value = '每日增量 Cron 需为五段（如 30 3 * * *）'
    section.value = 'basic'
    return
  }
  if (!config.libraries.length && !emptyLibConfirm.value) {
    emptyLibConfirm.value = true
    section.value = 'libraries'
    return
  }
  doSave()
}
function doSave() {
  emptyLibConfirm.value = false
  error.value = ''
  saving.value = true
  const init = props.initialConfig || {}
  const payload = { ...init }
  Object.keys(DEFAULTS).forEach(k => { payload[k] = config[k] })
  payload.libraries = [...config.libraries]
  payload.max_actors = Math.round(num(config.max_actors, 50, 1))
  payload.manual_cap = Math.round(num(config.manual_cap, 20))
  payload.daily_cap = Math.round(num(config.daily_cap, 50))
  payload.daily_days = Math.round(num(config.daily_days, 7, 1))
  payload.delay_seconds = Math.round(num(config.delay_seconds, 120))
  payload.source_recheck_daily_cap = Math.round(num(config.source_recheck_daily_cap, 20))
  payload.item_delay_seconds = num(config.item_delay_seconds, 0.5)
  payload.ai_batch_delay_seconds = num(config.ai_batch_delay_seconds, 1.5)
  payload.douban_cooldown_seconds = num(config.douban_cooldown_seconds, 1)
  payload.daily_cron = String(config.daily_cron || '').trim() || '30 3 * * *'
  SECRET_KEYS.forEach(k => {
    if (cleared[k]) payload[k] = ''
    else if (secrets[k]) payload[k] = secrets[k]
    else payload[k] = savedSecretValues[k] ?? ''
  })
  emit('save', payload)
  // 规范化回写表单并更新已保存基线：取消回到这次保存的值
  Object.keys(DEFAULTS).forEach(k => { config[k] = payload[k] })
  config.libraries = [...payload.libraries]
  savedState.value = JSON.parse(JSON.stringify(config))
  snapshot.value = JSON.stringify(config)
  SECRET_KEYS.forEach(k => {
    if (cleared[k]) { savedSecrets[k] = false; savedSecretValues[k] = '' }
    else if (secrets[k]) { savedSecrets[k] = true; savedSecretValues[k] = secrets[k] }
    secrets[k] = ''; cleared[k] = false
  })
  setTimeout(() => { saving.value = false }, 800)
}
onMounted(loadOptions)
</script>
