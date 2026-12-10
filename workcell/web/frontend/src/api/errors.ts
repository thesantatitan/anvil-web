import { ApiError, call, client, errorText, type Schemas } from './client'

type Mechanism = Schemas['PageCrash']['mechanism']
type Frame = Schemas['PageFrame']

// A frame of a V8 stack, Chrome's and Edge's: `    at Tile (http://box/assets/index.js:12:345)`, or without the
// function and its parentheses where it has none.
const V8_FRAME = /^\s*at (?:(.+?) \()?(.+?):(\d+):(\d+)\)?$/
// A frame of Firefox's and Safari's: `Tile@http://box/assets/index.js:12:345`, the function empty where it has none.
const GECKO_FRAME = /^(.*?)@(.+?):(\d+):(\d+)$/

// What the snippet sentry-cli stamps each script with leaves as the script runs: the stack it was run through, the
// script innermost, against the debug ID Sentry files the script's source map under. Nothing on a build that uploaded
// none.
type Stamped = { _sentryDebugIds?: Record<string, string> }

// What this page load has reported, by the type and message of the error at the root of each: an error thrown on every
// frame or every message is one report, and two React wrapped alike are two.
const reported = new Set<string>()
// How many causes deep an error is followed, past which a chain is a loop or longer than anyone reads.
const MAX_CHAIN = 8

/**
 * Reports an error the page caught in its own code, through the backend, which sends it on with its own: nothing with
 * telemetry off. A refusal or a failure of the API is not one: the page shows it, and the backend reports its own bugs.
 */
export function reportError(error: unknown, mechanism: Mechanism, componentStack: string | null = null): void {
  if (error instanceof ApiError) return
  const [, ...causes] = chainOf(error)
  const root = causes.at(-1) ?? error
  const key = `${typeOf(root)}: ${errorText(root)}`
  if (reported.has(key)) return
  reported.add(key)
  const ids = debugIds()
  const exceptionOf = (link: unknown) => ({
    type: typeOf(link),
    value: errorText(link),
    frames: (link instanceof Error && link.stack !== undefined ? framesOf(link.stack) : []).map((frame) => ({
      ...frame,
      debug_id: ids.get(frame.file) ?? null,
    })),
  })
  const body = {
    exception: exceptionOf(error),
    causes: causes.map(exceptionOf),
    mechanism,
    path: window.location.pathname,
    user_agent: navigator.userAgent,
    component_stack: componentStack,
  }
  // A backend that does not answer is no reason to tell the operator anything more than the error already has.
  call(client.POST('/api/v1/telemetry/errors', { body })).catch(() => undefined)
}

/** `error` and what it was made from, its `cause` and that one's on down, short of a loop and of `MAX_CHAIN`. */
export function chainOf(error: unknown): unknown[] {
  const chain = [error]
  for (let link = error; link instanceof Error && link.cause !== undefined; link = link.cause) {
    if (chain.length === MAX_CHAIN || chain.includes(link.cause)) break
    chain.push(link.cause)
  }
  return chain
}

/** What `error` is by name: its class's, or what JavaScript calls a value that is no error. */
function typeOf(error: unknown): string {
  return error instanceof Error ? error.name : typeof error
}

/** The frames of a JavaScript `stack`, outermost first, as V8, Firefox and Safari write them; a line that is none is
 * passed over. */
export function framesOf(stack: string): Frame[] {
  const frames: Frame[] = []
  for (const line of stack.split('\n')) {
    const [, name, file, lineNo, columnNo] = V8_FRAME.exec(line) ?? GECKO_FRAME.exec(line) ?? []
    if (file === undefined) continue
    frames.push({ function: name || '?', file, line: Number(lineNo), column: Number(columnNo) })
  }
  return frames.reverse()
}

/** The debug ID of each script the build stamped, by its URL. */
export function debugIds(): Map<string, string> {
  const ids = new Map<string, string>()
  for (const [stack, id] of Object.entries((globalThis as Stamped)._sentryDebugIds ?? {})) {
    const file = framesOf(stack).at(-1)?.file
    if (file !== undefined) ids.set(file, id)
  }
  return ids
}
