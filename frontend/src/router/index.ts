import { createRouter, createWebHistory } from 'vue-router'

const WorkspaceView = () => import('@/views/WorkspaceView.vue')

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/workspace' },
    {
      path: '/workspace',
      name: 'workspace',
      component: WorkspaceView,
      meta: { title: '分析工作台' },
    },
    {
      path: '/tasks/:taskId',
      name: 'task',
      component: WorkspaceView,
      props: true,
      meta: { title: '任务结果' },
    },
    { path: '/:pathMatch(.*)*', redirect: '/workspace' },
  ],
  scrollBehavior: () => ({ top: 0 }),
})

router.afterEach((to) => {
  const title = typeof to.meta.title === 'string' ? to.meta.title : '工作台'
  document.title = `${title} · 城域智脑 CityDomain Brain`
})

export default router
