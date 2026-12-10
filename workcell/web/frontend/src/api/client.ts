import createClient from 'openapi-fetch'

import type { components, paths } from './schema'

export type Schemas = components['schemas']
export type Finding = Schemas['Finding']
export type RobotStatus = Schemas['RobotStatus']
export type Phase = Schemas['Phase']

/** What a refusal or failure is, to branch on: the backend's `ErrorCode`, or the page's own for an answer that never came
 * in time, or came without the API's error body. */
export type ErrorCode = Schemas['ErrorCode'] | 'timeout' | 'http'

/** The API's error body, `ErrorBody` in the backend's models, with the page's own codes beside the backend's. */
type ErrorBody = Omit<Schemas['ErrorBody'], 'code'> & { code: ErrorCode }

/** A refusal or failure, with the backend's own words: what the page shows when a call does not go through. */
export class ApiError extends Error {
  readonly status: number
  readonly code: ErrorCode
  readonly findings: Finding[]

  constructor(status: number, body: ErrorBody) {
    super(body.message)
    this.name = 'ApiError'
    this.status = status
    this.code = body.code
    this.findings = body.findings ?? []
  }
}

/**
 * Runs `attempt`, which has the backend do something as root with no password, as a computer anvil-web setup set up
 * does it; where sudo wants one, `ask` opens the dialog that takes it instead.
 */
export async function orAskPassword(attempt: () => Promise<unknown>, ask: () => void): Promise<void> {
  try {
    await attempt()
  } catch (refused) {
    if (!(refused instanceof ApiError && refused.code === 'password_required')) throw refused
    ask()
  }
}

// How long any call may take before the page stops waiting: past the slowest the backend answers in, a probe of every
// bus or a long episode read back, so one that takes longer is stuck rather than slow, and a spinner never spins on.
const REQUEST_TIMEOUT_S = 60

/** The typed client: `client.GET('/api/v1/robot')`, paths and bodies checked against the backend's OpenAPI. */
export const client = createClient<paths>({
  fetch: (request: Request) =>
    fetch(request, { signal: AbortSignal.any([request.signal, AbortSignal.timeout(REQUEST_TIMEOUT_S * 1000)]) }),
})

function isErrorBody(value: unknown): value is ErrorBody {
  return typeof value === 'object' && value !== null && 'code' in value && 'message' in value
}

/** What a call answered, or an `ApiError` saying why not: `const robot = await call(client.GET('/api/v1/robot'))`. */
export async function call<T>(request: Promise<{ data?: T; error?: unknown; response: Response }>): Promise<T> {
  let result
  try {
    result = await request
  } catch (error) {
    if (error instanceof DOMException && error.name === 'TimeoutError') {
      throw new ApiError(0, {
        code: 'timeout',
        message: `the backend did not answer within ${REQUEST_TIMEOUT_S} s; it may still be doing what was asked, so look before asking again`,
      })
    }
    throw new ApiError(0, {
      code: 'unreachable',
      message: `the backend did not answer (${error instanceof Error ? error.message : String(error)}); is anvil-web running?`,
    })
  }
  const { data, error, response } = result
  if (response.ok) {
    return data as T
  }
  if (isErrorBody(error)) {
    throw new ApiError(response.status, error)
  }
  throw new ApiError(response.status, { code: 'http', message: `${response.status} ${response.statusText}` })
}

/** A call's error as text to show, whatever was thrown. */
export function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}
