/** 动态加载高德地图 JS API 2.0。
 *
 * 安全配置：高德 JS API 2.0 要求在加载脚本前设置 window._AMapSecurityConfig.securityJsCode。
 * 仅使用浏览器端公开的 JS API Key（VITE_AMAP_JS_KEY）与安全密钥；不接触任何服务端 Key。
 * 不把 Key/安全密钥写入日志或错误信息。
 */

declare global {
  interface Window {
    AMap?: any
    _AMapSecurityConfig?: { securityJsCode?: string }
  }
}

let loadPromise: Promise<any> | null = null
let requestedKey = ''

export function loadAmapJsApi(key: string, securityCode: string): Promise<any> {
  const trimmedKey = (key || '').trim()
  if (!trimmedKey) return Promise.reject(new Error('未配置 VITE_AMAP_JS_KEY（高德 Web端 JS API Key）'))
  if (window.AMap?.Map) return Promise.resolve(window.AMap)
  if (loadPromise && requestedKey === trimmedKey) return loadPromise
  requestedKey = trimmedKey
  const trimmedSecurity = (securityCode || '').trim()
  loadPromise = new Promise((resolve, reject) => {
    // 必须在脚本加载前设置；使用高德官方推荐的明文模式（安全密钥随前端下发）
    window._AMapSecurityConfig = trimmedSecurity ? { securityJsCode: trimmedSecurity } : {}
    let settled = false
    const timer = window.setTimeout(() => {
      if (settled) return
      settled = true
      loadPromise = null
      reject(new Error('高德 JS API 加载超时（请检查网络连通性）'))
    }, 20000)
    const script = document.createElement('script')
    script.async = true
    script.src = `https://webapi.amap.com/maps?v=2.0&key=${encodeURIComponent(trimmedKey)}`
    script.onload = () => {
      if (settled) return
      settled = true
      window.clearTimeout(timer)
      if (window.AMap?.Map) {
        resolve(window.AMap)
      } else {
        loadPromise = null
        reject(new Error('高德 JS API 脚本已加载，但未找到 AMap.Map（请检查 Key 类型是否为 Web端 JS API）'))
      }
    }
    script.onerror = () => {
      if (settled) return
      settled = true
      window.clearTimeout(timer)
      loadPromise = null
      reject(new Error('高德 JS API 脚本加载失败（请检查网络、Key 类型或域名白名单）'))
    }
    document.head.appendChild(script)
  })
  return loadPromise
}

export function errorMessage(error: unknown): string {
  if (error instanceof Error) return error.message
  return String(error)
}
