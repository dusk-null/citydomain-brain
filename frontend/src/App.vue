<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { RouterLink, RouterView } from 'vue-router'

type HealthState = 'checking' | 'online' | 'offline'

const health = ref<HealthState>('checking')
const healthDetail = ref('')

async function checkHealth() {
  try {
    const response = await fetch('/health', { cache: 'no-store' })
    if (!response.ok) throw new Error('unhealthy')
    const body = await response.json()
    health.value = body?.data?.status === 'ok' ? 'online' : 'offline'
    healthDetail.value = `v${body?.data?.version ?? ''} · Python ${body?.data?.pythonVersion ?? ''}`
  } catch {
    health.value = 'offline'
    healthDetail.value = ''
  }
}

onMounted(() => {
  void checkHealth()
})
</script>

<template>
  <div class="app-shell">
    <header class="app-header">
      <RouterLink to="/workspace" class="brand" title="返回工作台">
        <div class="brand-mark" aria-hidden="true">
          <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8">
            <path d="M3 6.5 9 4l6 2.5L21 4v13.5L15 20l-6-2.5L3 20V6.5Z" />
            <path d="M9 4v13.5M15 6.5V20" />
          </svg>
        </div>
        <div class="brand-text">
          <div class="brand-title">
            城域智脑 <span class="brand-en">CityDomain Brain</span>
          </div>
          <div class="brand-sub">城市空间智能决策平台 · 药店选址与服务覆盖分析</div>
        </div>
      </RouterLink>
      <div class="header-meta">
        <span class="pill pill-scene">示范场景 · 药店 PHARMACY</span>
        <span class="pill pill-warn" title="MVP 采用进程内任务存储与内存 Checkpointer：只能单 Worker 运行，进程重启后任务状态丢失">
          MVP · 单 Worker · 内存存储
        </span>
        <span class="health-chip" :class="`is-${health}`" :title="healthDetail || '后端健康检查 /health'">
          <i class="health-dot"></i>
          {{ health === 'online' ? '后端在线' : health === 'offline' ? '后端离线' : '检测中' }}
        </span>
      </div>
    </header>
    <RouterView />
  </div>
</template>

<style scoped>
.app-shell {
  height: 100vh;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.app-header {
  height: 58px;
  flex: 0 0 58px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 0 20px;
  background: #ffffff;
  border-bottom: 1px solid var(--border);
  z-index: 20;
}
.brand {
  display: flex;
  align-items: center;
  gap: 11px;
  text-decoration: none;
  color: inherit;
  min-width: 0;
}
.brand-mark {
  width: 36px;
  height: 36px;
  border-radius: 10px;
  display: grid;
  place-items: center;
  color: #ffffff;
  background: linear-gradient(135deg, #2563eb, #0f766e);
  box-shadow: 0 6px 14px -8px rgba(37, 99, 235, 0.8);
  flex: 0 0 36px;
}
.brand-text {
  min-width: 0;
}
.brand-title {
  font-size: 17px;
  font-weight: 700;
  letter-spacing: 0.02em;
  color: #0f172a;
  white-space: nowrap;
}
.brand-en {
  font-size: 12px;
  font-weight: 600;
  color: #64748b;
  margin-left: 4px;
  letter-spacing: 0.01em;
}
.brand-sub {
  font-size: 11.5px;
  color: #64748b;
  margin-top: 1px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.header-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}
.pill {
  display: inline-flex;
  align-items: center;
  height: 26px;
  padding: 0 10px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
  white-space: nowrap;
  border: 1px solid transparent;
}
.pill-scene {
  background: var(--primary-soft);
  color: #1d4ed8;
  border-color: #bfdbfe;
}
.pill-warn {
  background: #fffbeb;
  color: #92400e;
  border-color: #fde68a;
}
.health-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 26px;
  padding: 0 10px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
  background: #f8fafc;
  color: #475569;
  border: 1px solid var(--border);
  white-space: nowrap;
}
.health-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #94a3b8;
}
.health-chip.is-online {
  color: #166534;
  background: #f0fdf4;
  border-color: #bbf7d0;
}
.health-chip.is-online .health-dot {
  background: #22c55e;
  box-shadow: 0 0 0 3px rgba(34, 197, 94, 0.16);
}
.health-chip.is-offline {
  color: #991b1b;
  background: #fef2f2;
  border-color: #fecaca;
}
.health-chip.is-offline .health-dot {
  background: #ef4444;
}
@media (max-width: 1100px) {
  .pill-scene {
    display: none;
  }
  .brand-sub {
    display: none;
  }
}
@media (max-width: 720px) {
  .app-header {
    padding: 0 12px;
    gap: 8px;
  }
  .pill-warn {
    display: none;
  }
  .brand-en {
    display: none;
  }
}
</style>
