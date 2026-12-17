/** 最小 SSE 解析器：以 fetch 流读取，支持任意 event 名称（未知事件可记录诊断而不崩溃）。 */

export interface RawSseEvent {
  id: string | null
  event: string | null
  data: string
}

export interface ParseSseResult {
  events: RawSseEvent[]
  rest: string
}

/**
 * 解析一个完整 SSE 文本缓冲区，返回事件与尚未完成的剩余部分。
 * 兼容 \r\n / \n，多行 data: 合并为 \n；忽略注释行（: keepalive）。
 */
export function parseSseBuffer(buffer: string): ParseSseResult {
  const normalized = buffer.replace(/\r\n/g, '\n')
  const blocks = normalized.split('\n\n')
  const rest = blocks.pop() ?? ''
  const events: RawSseEvent[] = []
  for (const block of blocks) {
    if (!block.trim()) continue
    let id: string | null = null
    let event: string | null = null
    const dataLines: string[] = []
    for (const line of block.split('\n')) {
      if (!line || line.startsWith(':')) continue
      const colon = line.indexOf(':')
      const field = colon === -1 ? line : line.slice(0, colon)
      let value = colon === -1 ? '' : line.slice(colon + 1)
      if (value.startsWith(' ')) value = value.slice(1)
      if (field === 'id') id = value
      else if (field === 'event') event = value
      else if (field === 'data') dataLines.push(value)
    }
    if (dataLines.length > 0) {
      events.push({ id, event, data: dataLines.join('\n') })
    }
  }
  return { events, rest }
}
