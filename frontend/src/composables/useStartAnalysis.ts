import { useRouter } from 'vue-router'

import { useAgentStore } from '@/stores/agent'

/** 用户确认后创建任务并进入 /tasks/:taskId；未确认前绝不创建长任务。 */
export function useStartAnalysis() {
  const router = useRouter()
  const agentStore = useAgentStore()

  async function start(): Promise<string | null> {
    const taskId = await agentStore.startAnalysis()
    if (taskId) await router.push({ name: 'task', params: { taskId } })
    return taskId
  }

  return { start }
}
