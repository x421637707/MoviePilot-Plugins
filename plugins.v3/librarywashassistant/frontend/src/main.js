/**
 * 本地开发入口：仅在 npm run dev / preview 时使用。
 * 插件实际运行由 MoviePilot 宿主加载联邦产物，不会走这个入口。
 */
import { createApp } from 'vue'
import { createVuetify } from 'vuetify'
import 'vuetify/styles'
import Page from './components/Page.vue'

const app = createApp(Page, {
  api: null,
  pluginId: 'LibraryWashAssistant',
})

app.use(createVuetify())
app.mount('#app')
