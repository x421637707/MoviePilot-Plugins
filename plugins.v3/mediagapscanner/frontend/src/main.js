import { createApp } from 'vue'
import { createVuetify } from 'vuetify'
import 'vuetify/styles'
import Page from './components/Page.vue'

const app = createApp(Page, { api: null, pluginId: 'MediaGapScanner' })
app.use(createVuetify())
app.mount('#app')
