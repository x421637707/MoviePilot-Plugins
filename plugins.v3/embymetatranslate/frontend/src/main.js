import { createApp } from 'vue'
import { createVuetify } from 'vuetify'
import 'vuetify/styles'
import Page from './components/Page.vue'

const app = createApp(Page, { api: null, pluginId: 'EmbyMetaTranslate' })
app.use(createVuetify())
app.mount('#app')
