import { afterEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/http'
import { downloadTaskReport } from '@/api/tasks'

function stubFetch(response: Partial<Response> & { jsonBody?: unknown }) {
  const fetchMock = vi.fn().mockResolvedValue({
    ok: response.ok ?? true,
    status: response.status ?? 200,
    headers: response.headers ?? new Headers(),
    blob: response.blob ?? (async () => new Blob(['report'])),
    json: response.json ?? (async () => response.jsonBody),
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('downloadTaskReport', () => {
  it('请求导出接口并解析 Content-Disposition 文件名', async () => {
    const headers = new Headers({ 'Content-Disposition': 'attachment; filename="task_1-report.pdf"' })
    const fetchMock = stubFetch({ ok: true, status: 200, headers })
    const result = await downloadTaskReport('task_1', 'pdf')
    expect(fetchMock).toHaveBeenCalledWith('/api/v1/tasks/task_1/export?format=pdf', expect.any(Object))
    expect(result.filename).toBe('task_1-report.pdf')
    expect(result.format).toBe('pdf')
    expect(result.blob).toBeInstanceOf(Blob)
  })

  it('缺少 Content-Disposition 时使用默认文件名', async () => {
    stubFetch({ ok: true, status: 200, headers: new Headers() })
    const result = await downloadTaskReport('task_2', 'docx')
    expect(result.filename).toBe('task_2-report.docx')
  })

  it('后端返回错误 envelope 时抛出 ApiError', async () => {
    stubFetch({
      ok: false,
      status: 422,
      jsonBody: {
        success: false,
        code: 'EXPORT_FORMAT_INVALID',
        message: '不支持的导出格式',
        details: { supported: ['md'] },
        requestId: 'req_1',
      },
    })
    await expect(downloadTaskReport('task_3', 'pdf')).rejects.toMatchObject({
      name: 'ApiError',
      code: 'EXPORT_FORMAT_INVALID',
      status: 422,
      message: '不支持的导出格式',
    } satisfies Partial<ApiError>)
  })

  it('网络错误时抛出 NETWORK_ERROR', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')))
    await expect(downloadTaskReport('task_4', 'md')).rejects.toMatchObject({ code: 'NETWORK_ERROR' })
  })
})
