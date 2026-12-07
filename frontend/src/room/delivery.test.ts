import { ApiError } from '@/api/client'
import { DeliveryAbandoned, deliver } from './delivery'

function sender(...outcomes: Array<'ok' | number>) {
  let calls = 0
  const send = async () => {
    const outcome = outcomes[Math.min(calls, outcomes.length - 1)]
    calls++
    if (outcome !== 'ok') throw new ApiError(outcome as number, `status ${outcome}`)
  }
  return { send, calls: () => calls }
}

describe('deliver', () => {
  it('sends once when the server takes the prompt', async () => {
    const attempt = sender('ok')
    const waits: number[] = []
    await deliver(attempt.send, { wait: async (ms) => void waits.push(ms) })
    expect(attempt.calls()).toBe(1)
    expect(waits).toEqual([])
  })

  it('tries again through lost connections and outages, waiting longer each time', async () => {
    const attempt = sender(0, 502, 503, 0, 'ok')
    const waits: number[] = []
    const retried: unknown[] = []
    await deliver(attempt.send, {
      wait: async (ms) => void waits.push(ms),
      onRetry: (error) => retried.push(error),
      initialDelay: 100,
      maxDelay: 500,
    })
    expect(attempt.calls()).toBe(5)
    expect(waits).toEqual([100, 200, 400, 500])
    expect(retried).toHaveLength(4)
  })

  it('stops at once on an error a retry cannot fix', async () => {
    const attempt = sender(0, 404)
    await expect(deliver(attempt.send, { wait: async () => undefined })).rejects.toMatchObject({ status: 404 })
    expect(attempt.calls()).toBe(2)
  })

  it('stops trying once the prompt is abandoned', async () => {
    const attempt = sender(0)
    let gone = false
    const delivery = deliver(attempt.send, {
      wait: async () => {
        gone = true
      },
      abandoned: () => gone,
    })
    await expect(delivery).rejects.toBeInstanceOf(DeliveryAbandoned)
    expect(attempt.calls()).toBe(1)
  })
})
