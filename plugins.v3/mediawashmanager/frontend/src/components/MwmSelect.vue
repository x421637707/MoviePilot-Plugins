<template>
  <div ref="rootEl" class="mwm-dropdown" :class="{ 'mwm-dropdown-open': open }">
    <button type="button" class="mwm-dropdown-trigger"
      :aria-label="ariaLabel" aria-haspopup="listbox" :aria-expanded="open" :disabled="disabled"
      @click="toggle" @keydown="onTriggerKeydown">
      <span class="mwm-dropdown-value" :title="selectedTitle">{{ selectedTitle }}</span>
      <v-icon size="18" class="mwm-dropdown-chevron">mdi-chevron-down</v-icon>
    </button>
    <div v-if="open" class="mwm-dropdown-menu" role="listbox" :aria-label="ariaLabel"
      @keydown="onMenuKeydown">
      <button v-for="(opt, idx) in options" :key="String(opt.value)" type="button"
        class="mwm-dropdown-option"
        :class="{
          'mwm-dropdown-option-selected': opt.value === modelValue,
          'mwm-dropdown-option-active': idx === activeIndex,
        }"
        role="option" :aria-selected="opt.value === modelValue" :title="opt.title"
        @click="choose(opt)" @mouseenter="activeIndex = idx">
        <span class="mwm-dropdown-option-text">{{ opt.title }}</span>
        <v-icon v-if="opt.value === modelValue" size="16"
          class="mwm-dropdown-check">mdi-check</v-icon>
      </button>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'

// 自绘下拉：不用 v-select（浮动标签 + Vuetify field 内部对齐变量是此前
// 选中文字偏左的根因，浮层 portal 在插件容器内还可能错位/右缘裁切），
// 也不用原生 select（展开菜单是浏览器原生黑框+灰高亮，与插件风格不适配）。
// 菜单 absolute 定位在触发器正下方、与触发器同宽（left/right 0），
// 不偏左、靠右的下拉也不会溢出右缘；颜色全走 Vuetify 主题变量，深浅色都成立。
const props = defineProps({
  modelValue: { type: [String, Number], default: '' },
  options: { type: Array, default: () => [] },
  ariaLabel: { type: String, default: '' },
  disabled: { type: Boolean, default: false },
})
const emit = defineEmits(['update:modelValue'])

const rootEl = ref(null)
const open = ref(false)
const activeIndex = ref(-1)

const selectedTitle = computed(() => {
  const found = props.options.find(opt => opt.value === props.modelValue)
  return found ? found.title : ''
})

function openMenu() {
  open.value = true
  activeIndex.value = props.options.findIndex(opt => opt.value === props.modelValue)
}
function closeMenu() {
  open.value = false
  activeIndex.value = -1
}
function toggle() {
  if (open.value) closeMenu()
  else openMenu()
}
function choose(opt) {
  emit('update:modelValue', opt.value)
  closeMenu()
  rootEl.value?.querySelector('.mwm-dropdown-trigger')?.focus()
}
function moveActive(delta) {
  if (!props.options.length) return
  if (!open.value) {
    openMenu()
    return
  }
  const next = activeIndex.value < 0
    ? (delta > 0 ? 0 : props.options.length - 1)
    : (activeIndex.value + delta + props.options.length) % props.options.length
  activeIndex.value = next
}
function onTriggerKeydown(event) {
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    moveActive(event.key === 'ArrowDown' ? 1 : -1)
  } else if (event.key === 'Enter' || event.key === ' ') {
    if (open.value && activeIndex.value >= 0) {
      event.preventDefault()
      choose(props.options[activeIndex.value])
    }
    // 未展开时 Enter/空格走按钮原生 click 打开
  } else if (event.key === 'Escape' && open.value) {
    event.preventDefault()
    closeMenu()
  }
}
function onMenuKeydown(event) {
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    moveActive(event.key === 'ArrowDown' ? 1 : -1)
  } else if (event.key === 'Escape') {
    event.preventDefault()
    closeMenu()
    rootEl.value?.querySelector('.mwm-dropdown-trigger')?.focus()
  }
}
function onDocumentPointerDown(event) {
  if (open.value && rootEl.value && !rootEl.value.contains(event.target)) {
    closeMenu()
  }
}
onMounted(() => document.addEventListener('pointerdown', onDocumentPointerDown))
onUnmounted(() => document.removeEventListener('pointerdown', onDocumentPointerDown))
</script>

<style scoped>
.mwm-dropdown {
  position: relative; width: 100%; min-width: 0;
  --mwm-dd-height: 40px;
}
.mwm-dropdown-open { z-index: 30; }
.mwm-dropdown-trigger {
  display: flex; align-items: center; gap: 6px;
  width: 100%; min-width: 0; height: var(--mwm-dd-height);
  box-sizing: border-box; padding: 0 8px 0 12px; margin: 0;
  font: inherit; font-size: 14px; line-height: 1.2; text-align: left;
  color: rgba(var(--v-theme-on-surface), 0.92);
  background: rgba(var(--v-theme-on-surface), 0.04);
  border: 1px solid rgba(var(--v-theme-on-surface), 0.38);
  border-radius: 12px; cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}
.mwm-dropdown-trigger:hover {
  border-color: rgba(var(--v-theme-on-surface), 0.6);
  background: rgba(var(--v-theme-on-surface), 0.07);
}
.mwm-dropdown-open .mwm-dropdown-trigger {
  border-color: rgb(var(--v-theme-primary));
  background: rgba(var(--v-theme-primary), 0.08);
}
.mwm-dropdown-trigger:focus-visible {
  outline: 2px solid rgb(var(--v-theme-primary)); outline-offset: -1px;
}
.mwm-dropdown-value {
  flex: 1 1 auto; min-width: 0; overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; text-align: left;
}
.mwm-dropdown-chevron {
  flex: none; opacity: 0.65;
  transition: transform 0.15s ease;
}
.mwm-dropdown-open .mwm-dropdown-chevron { transform: rotate(180deg); }
.mwm-dropdown-menu {
  position: absolute; top: calc(100% + 6px); left: 0; right: 0;
  z-index: 30; box-sizing: border-box;
  max-height: 264px; overflow-y: auto; padding: 6px;
  background: rgb(var(--v-theme-surface));
  border: 1px solid rgba(var(--v-theme-on-surface), 0.14);
  border-radius: 14px;
  box-shadow: 0 12px 32px rgba(0, 0, 0, 0.28);
  scrollbar-width: thin;
}
.mwm-dropdown-option {
  display: flex; align-items: center; gap: 6px;
  width: 100%; min-width: 0; box-sizing: border-box;
  padding: 8px 10px; margin: 0; border: 0; border-radius: 9px;
  font: inherit; font-size: 14px; line-height: 1.3; text-align: left;
  color: rgba(var(--v-theme-on-surface), 0.92);
  background: transparent; cursor: pointer;
}
.mwm-dropdown-option:hover,
.mwm-dropdown-option-active {
  background: rgba(var(--v-theme-on-surface), 0.07);
}
.mwm-dropdown-option-selected {
  background: rgba(var(--v-theme-primary), 0.16);
  color: rgb(var(--v-theme-primary));
  font-weight: 600;
}
.mwm-dropdown-option-selected:hover,
.mwm-dropdown-option-selected.mwm-dropdown-option-active {
  background: rgba(var(--v-theme-primary), 0.22);
}
.mwm-dropdown-option:focus-visible {
  outline: 2px solid rgb(var(--v-theme-primary)); outline-offset: -2px;
}
.mwm-dropdown-option-text {
  flex: 1 1 auto; min-width: 0; overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; text-align: left;
}
.mwm-dropdown-check { flex: none; }
.mwm-dropdown-trigger:disabled { opacity: 0.5; cursor: default; }
</style>
