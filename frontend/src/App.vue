<script setup lang="ts">
import { RouterLink, RouterView } from 'vue-router'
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
@media (max-width: 1100px) {
  .brand-sub {
    display: none;
  }
}
@media (max-width: 720px) {
  .app-header {
    padding: 0 12px;
    gap: 8px;
  }
  .brand-en {
    display: none;
  }
}
</style>
