import { createRouter, createWebHistory } from 'vue-router'
import WorkspaceView from './views/WorkspaceView.vue'

// v3 只有一个桌面工作台；旧 Web 独立页面已从路由移除。
const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'workspace', component: WorkspaceView },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})
router.afterEach(() => { document.title = '幕间' })
export default router
