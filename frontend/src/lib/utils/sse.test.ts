import { describe, expect, it, vi } from 'vitest'
import { readSseEvents, SseEvent } from './sse'

function streamOf(chunks: (string | Uint8Array)[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder()
  return new ReadableStream({
    start(controller) {
      for (const c of chunks) controller.enqueue(typeof c === 'string' ? encoder.encode(c) : c)
      controller.close()
    },
  })
}

async function collect(chunks: (string | Uint8Array)[]): Promise<SseEvent[]> {
  const events: SseEvent[] = []
  await readSseEvents(streamOf(chunks), (e) => events.push(e))
  return events
}

describe('readSseEvents', () => {
  it('parses events split mid-line and mid-JSON, in order', async () => {
    const events = await collect([
      'data: {"type":"ai_message","con',
      'tent":"Hel"}\n\ndata: {"type":"ai_',
      'message","content":"lo"}\n',
      '\ndata: {"type":"complete"}\n\n',
    ])
    expect(events).toEqual([
      { type: 'ai_message', content: 'Hel' },
      { type: 'ai_message', content: 'lo' },
      { type: 'complete' },
    ])
  })

  it('handles a multi-byte character split across chunks', async () => {
    const bytes = new TextEncoder().encode('data: {"type":"ai_message","content":"é"}\n\n')
    const cut = bytes.indexOf(0xc3) + 1
    const events = await collect([bytes.slice(0, cut), bytes.slice(cut)])
    expect(events).toEqual([{ type: 'ai_message', content: 'é' }])
  })

  it('skips bad JSON and non-data lines', async () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {})
    const events = await collect([
      ': keep-alive\n',
      'data: {not json}\n\n',
      'data: {"type":"complete"}\n\n',
    ])
    expect(events).toEqual([{ type: 'complete' }])
    expect(spy).toHaveBeenCalled()
    spy.mockRestore()
  })

  it('parses a last event without trailing newline', async () => {
    expect(await collect(['data: {"type":"complete"}'])).toEqual([{ type: 'complete' }])
  })

  it('propagates errors thrown by the handler', async () => {
    await expect(
      readSseEvents(streamOf(['data: {"type":"error","message":"boom"}\n\n']), (e) => {
        if (e.type === 'error') throw new Error(e.message)
      })
    ).rejects.toThrow('boom')
  })
})
