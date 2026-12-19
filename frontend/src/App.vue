<script setup lang="ts">
import { RouterLink, RouterView } from 'vue-router'
</script>

<template>
  <div class="app-shell">
    <header class="app-header">
      <RouterLink to="/workspace" class="brand" title="返回空间分析工作站">
        <div class="brand-mark" aria-hidden="true">
          <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.5">
            <path d="M3 6.5 9 4l6 2.5L21 4v13.5L15 20l-6-2.5L3 20V6.5Z" />
            <path d="M9 4v13.5M15 6.5V20M5.5 16l3.5-3 3 2.5 4-5" />
          </svg>
        </div>
        <div class="brand-text">
          <div class="brand-title">城域智脑 <span class="brand-en">CityDomain Brain</span></div>
          <div class="brand-sub">Spatial Intelligence Workstation · 城市空间决策</div>
        </div>
      </RouterLink>
      <div class="header-meta">
        <span class="meta-item"><i></i> 空间分析工作台</span>
        <span class="meta-version">V3.1 / 药店选址场景</span>
      </div>
    </header>
    <RouterView />
  </div>
</template>

<style scoped>
.app-shell { height: 100vh; display: flex; flex-direction: column; overflow: hidden; background: var(--bg); }
.app-header {
  height: 52px; flex: 0 0 52px; display: flex; align-items: center; justify-content: space-between;
  gap: 16px; padding: 0 18px; background: #262d29; color: #f4f1e8; border-bottom: 1px solid #191f1c; z-index: 20;
}
.brand { display: flex; align-items: center; gap: 10px; text-decoration: none; color: inherit; min-width: 0; }
.brand-mark {
  width: 30px; height: 30px; border: 1px solid #64746b; display: grid; place-items: center;
  color: #d7e5df; flex: 0 0 30px;
}
.brand-title { font-size: 14px; font-weight: 650; letter-spacing: 0.04em; color: #fbf8ee; white-space: nowrap; }
.brand-en { font-size: 10px; font-weight: 500; color: #aebbb3; margin-left: 6px; letter-spacing: 0.08em; text-transform: uppercase; }
.brand-sub { font-size: 10px; color: #a9b4ac; margin-top: 1px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; letter-spacing: 0.03em; }
.header-meta { display: flex; align-items: center; gap: 14px; font-size: 10.5px; color: #bdc7c0; white-space: nowrap; }
.meta-item { display: inline-flex; align-items: center; gap: 6px; letter-spacing: 0.04em; }
.meta-item i { width: 5px; height: 5px; border-radius: 50%; background: #72a99a; display: inline-block; }
.meta-version { color: #96a39b; border-left: 1px solid #48534d; padding-left: 14px; font-family: var(--font-mono); font-size: 9.5px; }
@media (max-width: 1100px) { .brand-sub { display: none; } .header-meta { display: none; } }
@media (max-width: 720px) { .app-header { padding: 0 12px; gap: 8px; } .brand-en { display: none; } }
</style>
