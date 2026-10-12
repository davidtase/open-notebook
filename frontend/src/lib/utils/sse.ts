/**
 * Read a Server-Sent Events body (`data: {json}` lines) and call `onEvent`
 * for each parsed event, in order.
 *
 * Network chunks can split a line (or its JSON) anywhere, so the incomplete
 * last line stays in the buffer until the next read. Lines whose JSON doesn't
 * parse are skipped (logged). Errors thrown by `onEvent` propagate, so a
 * caller can turn an `{"type":"error"}` event into an exception.
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type SseEvent = { type?: string; [key: string]: any }

export async function readSseEvents(
  body: ReadableStream<Uint8Array>,
  onEvent: (event: SseEvent) => void
): Promise<void> {
  const reader = body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''

  const handleLine = (line: string) => {
    if (!line.startsWith('data: ')) return
    const jsonStr = line.slice(6).trim()
    if (!jsonStr) return
    let event: SseEvent
    try {
      event = JSON.parse(jsonStr)
    } catch (e) {
      console.error('Error parsing SSE data:', e)
      return
    }
    onEvent(event)
  }

  while (true) {
    const { done, value } = await reader.read()
    if (done) break

    buffer += decoder.decode(value, { stream: true })
    const lines = buffer.split('\n')
    // Keep the last incomplete line in buffer
    buffer = lines.pop() || ''
    for (const line of lines) handleLine(line)
  }

  buffer += decoder.decode()
  if (buffer) handleLine(buffer)
}
