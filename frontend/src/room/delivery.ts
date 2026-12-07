/** Sending one prompt until the server takes it, through lost connections and short outages. */
import { isTransientError } from '@/api/client'

export interface DeliveryOptions {
  /** Waits before the next try; the room ends the wait early when the device is back online. */
  wait(milliseconds: number): Promise<void>
  /** Told before each wait, with the error that caused it. */
  onRetry?(error: unknown): void
  /** True once nobody needs the prompt any more (the user left the story): stop trying. */
  abandoned?(): boolean
  initialDelay?: number
  maxDelay?: number
}

export class DeliveryAbandoned extends Error {
  constructor() {
    super('The prompt is no longer needed.')
    this.name = 'DeliveryAbandoned'
  }
}

/**
 * Call `send` until it succeeds. An error a retry may fix (no network, a timeout, a server that is
 * down) is retried with a growing wait and no limit; any other error is thrown at once. `send`
 * must be safe to repeat: the prompt carries the same id on every try.
 */
export async function deliver(send: () => Promise<void>, options: DeliveryOptions): Promise<void> {
  const initialDelay = options.initialDelay ?? 1_000
  const maxDelay = options.maxDelay ?? 15_000
  for (let attempt = 0; ; attempt++) {
    if (options.abandoned?.()) throw new DeliveryAbandoned()
    try {
      await send()
      return
    } catch (error) {
      if (!isTransientError(error)) throw error
      if (options.abandoned?.()) throw new DeliveryAbandoned()
      options.onRetry?.(error)
      await options.wait(Math.min(maxDelay, initialDelay * 2 ** attempt))
    }
  }
}
