import { createApp } from 'vue'
import App from './App.vue'
import router from './router'
import { initV3Theme } from './v3'
import '@fontsource-variable/noto-sans-sc'
import './styles.css'

initV3Theme()
createApp(App).use(router).mount('#app')
