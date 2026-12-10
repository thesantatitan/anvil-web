import { useCallback, useEffect, useSyncExternalStore } from 'react'

import type { RobotStatus, Schemas } from './client'
import { pageHidden, ReconnectingSocket, socketUrl, type SocketFactory } from './socket'

/** The `state` topic's data, as `anvil_web.stream.state` builds it; OpenAPI does not describe the stream. */
export interface StateData {
  q: number[]
  qd: number[]
  tau: number[]
  status_names: string[]
  status_faults: boolean[]
  temp_mos_c: number[]
  temp_rotor_c: number[]
  /** The winding temperature each actuator's drive cuts out at, °C; `null` where it did not say. */
  temp_rotor_cutoff_c: (number | null)[]
  /** The jaw opening, meters, each gripper's measured angle comes to, by actuator; `null` for any other actuator. */
  grip_m: (number | null)[]
  q_commanded: number[]
  /** The actuators a guard or a joint limit clamped on the loop's last tick: none while no controller is active. */
  clamped: number[]
  /** The actuators a guard or a joint limit clamped on any tick since the active controller was activated. */
  clamped_since_activation: number[]
  active: string | null
  /** How far the active controller's gains have ramped to its tuning, 0 to 1; `null` while none is active. */
  gain_ramp: number | null
  achieved_hz: number
  late_us: number
  /**
   * Where each joint of an external gripper stands, by the `external` its `UrdfJoint` numbers it with: as the hw
   * interface measured it, as the sim does, else as the customer's code last reported it; `null` for neither.
   */
  external_q: (number | null)[]
  /** Whether each of `external_q` is the hw interface's measurement rather than the code's report. */
  external_measured: boolean[]
  /** How long ago the customer's code last reported each joint, seconds; `null` for one never reported. */
  external_reported_age_s: (number | null)[]
  /** What each joint was last commanded to; `null` for one never commanded. */
  external_q_commanded: (number | null)[]
  /** Who last commanded each joint: `code`, or the name of the controller whose grip did; `null` for never. */
  external_commanded_by: (string | null)[]
  /** How long ago each joint was last commanded, seconds; `null` for one never commanded. */
  external_commanded_age_s: (number | null)[]
  /** The frames the loop has sent each actuator's drive since the robot came up; all zeros in the sim. */
  frames_sent: number[]
  /** The replies that came back to them. */
  frames_answered: number[]
  /** Of those sent, the ones the kernel refused for a full transmit queue: commands that never left the computer. */
  frames_refused: number[]
}

/** What each rated topic carries, per `GET /api/v1/stream/topics`. */
export interface TopicData {
  state: StateData
  robot: RobotStatus
  driver: Record<string, unknown> | null
  recording: Schemas['RecordingStatus']
  cameras: Schemas['CameraStatus'][]
  shares: Schemas['GoodShares']
}

export type Topic = keyof TopicData

/** One message of a topic: its data and the hw stamp, `null` while the robot is down. */
export interface Latest<T extends Topic> {
  data: TopicData[T]
  t_ns: number | null
}

export type EventKind =
  | 'phase'
  | 'fault'
  | 'driver'
  | 'settings'
  | 'recording'
  | 'lerobot'
  | 'refused'
  | 'headset'
  | 'button'

/** One event, as it happens; `t_ns` is the backend host's CLOCK_MONOTONIC, `at` its wall clock (ISO 8601). */
export interface StreamEvent {
  kind: EventKind
  message: string
  t_ns: number
  at: string
  /** What a `button` event names: the `action` pressed, `held` and, when refused, why. */
  fields: Record<string, string>
}

interface Want {
  topic: Topic
  rateHz: number
}

/** One listener of a topic, told at most at its own rate: when it was last told, and the telling still to come. */
interface Listening extends Want {
  listener: () => void
  toldMs: number
  timer: ReturnType<typeof setTimeout> | null
}

// How often an open socket is asked to answer, and how long it has to: a backend that is frozen, or a link that has
// dropped without closing, sends nothing, as an idle robot does, so silence alone says nothing.
const HEARTBEAT_MS = 3000
const ANSWER_WITHIN_MS = 8000
// How early a listener may be told against its own rate, as a share of its period: the backend's pace jitters, and a
// listener asking for the rate the topic is sent at should hear every message.
const EARLY_SHARE = 0.25

/** The subscription a set of wants comes to: each topic at the fastest anyone asks for it, `null` for none at all. */
export function subscription(wants: Iterable<Want>, events: boolean): Record<string, number | boolean> | null {
  const rates: Record<string, number | boolean> = {}
  for (const want of wants) {
    rates[want.topic] = Math.max(Number(rates[want.topic] ?? 0), want.rateHz)
  }
  if (Object.keys(rates).length === 0 && !events) return null
  return { ...rates, events }
}

/** `WS /api/v1/stream`, shared by every component on the page. */
export class Stream extends ReconnectingSocket {
  private readonly wants = new Set<Listening>()
  private readonly latest = new Map<Topic, Latest<Topic>>()
  private readonly eventListeners = new Set<(event: StreamEvent) => void>()
  private readonly flushes = new Map<number, () => void>()
  private lastFlush = 0
  private heartbeat: ReturnType<typeof setInterval> | null = null
  // When the heartbeat waiting for its answer was sent, `null` while none is.
  private unansweredSinceMs: number | null = null

  constructor(url: () => string = () => socketUrl('/api/v1/stream'), makeSocket?: SocketFactory) {
    super(url, makeSocket ?? ((socketAddress) => new WebSocket(socketAddress)))
    this.onConnectedChange(() => {
      if (this.connected) {
        this.heartbeat ??= setInterval(() => this.beat(), HEARTBEAT_MS)
        return
      }
      if (this.heartbeat !== null) clearInterval(this.heartbeat)
      this.heartbeat = null
      this.unansweredSinceMs = null
      // A socket gone answers no flush; what it would have sent is not coming either.
      for (const done of this.flushes.values()) done()
      this.flushes.clear()
      // Nor is anything it said current any more: each topic reads as unknown until a socket says it again.
      this.latest.clear()
      for (const want of this.wants) this.tell(want)
    })
  }

  /** Asks the backend to answer, and drops a socket that has not answered the last ask in time. */
  private beat(): void {
    const nowMs = performance.now()
    if (this.unansweredSinceMs !== null) {
      if (nowMs - this.unansweredSinceMs > ANSWER_WITHIN_MS) this.drop()
      return
    }
    this.unansweredSinceMs = nowMs
    void this.flush().then(() => {
      this.unansweredSinceMs = null
    })
  }

  /**
   * Resolves once the backend has sent every topic this page subscribes to as things stand now: what an action waits
   * on before it is done, so the page never shows what came before it. At once while there is no socket.
   */
  flush(): Promise<void> {
    const id = ++this.lastFlush
    return new Promise((done) => {
      if (!this.send({ flush: id })) {
        done()
        return
      }
      this.flushes.set(id, done)
    })
  }

  /**
   * Asks for `topic` at `rateHz` and calls `listener` as messages come, at most at `rateHz` however fast another
   * listener has the topic sent, and once more after the last, until the returned function is called.
   */
  subscribe(topic: Topic, rateHz: number, listener: () => void): () => void {
    const want: Listening = { topic, rateHz, listener, toldMs: -Infinity, timer: null }
    this.wants.add(want)
    this.resubscribe()
    return () => {
      if (want.timer !== null) clearTimeout(want.timer)
      this.wants.delete(want)
      this.resubscribe()
    }
  }

  latestOf<T extends Topic>(topic: T): Latest<T> | undefined {
    return this.latest.get(topic) as Latest<T> | undefined
  }

  onEvent(listener: (event: StreamEvent) => void): () => void {
    this.eventListeners.add(listener)
    this.resubscribe()
    return () => {
      this.eventListeners.delete(listener)
      this.resubscribe()
    }
  }

  protected subscription(): object | null {
    // A hidden page keeps its events, which it logs, and drops the topics, which it only draws.
    return subscription(pageHidden() ? [] : this.wants, this.eventListeners.size > 0)
  }

  protected receive(data: string | ArrayBuffer): void {
    if (typeof data !== 'string') return
    const message = JSON.parse(data) as { topic: Topic | 'events' | 'flushed'; t_ns: number | null; data: unknown }
    if (message.topic === 'flushed') {
      // Every topic is in: a listener waiting out its rate hears it now, before the action is done.
      for (const want of this.wants) if (want.timer !== null) this.tell(want)
      this.flushes.get(message.data as number)?.()
      this.flushes.delete(message.data as number)
      return
    }
    if (message.topic === 'events') {
      for (const listener of this.eventListeners) listener(message.data as StreamEvent)
      return
    }
    this.latest.set(message.topic, { data: message.data as TopicData[Topic], t_ns: message.t_ns })
    for (const want of this.wants) {
      if (want.topic !== message.topic || want.timer !== null) continue
      const periodMs = 1000 / want.rateHz
      const waitMs = want.toldMs + periodMs - performance.now()
      if (waitMs <= EARLY_SHARE * periodMs) this.tell(want)
      else want.timer = setTimeout(() => this.tell(want), waitMs)
    }
  }

  /** Tells `want` its topic has news; what it reads then is the newest. */
  private tell(want: Listening): void {
    if (want.timer !== null) clearTimeout(want.timer)
    want.timer = null
    want.toldMs = performance.now()
    want.listener()
  }
}

export const stream = new Stream()

/** The newest message of `topic`, asked for at `rateHz`; `undefined` until the first one arrives. */
export function useTopic<T extends Topic>(topic: T, rateHz: number): Latest<T> | undefined {
  const subscribe = useCallback((listener: () => void) => stream.subscribe(topic, rateHz, listener), [topic, rateHz])
  return useSyncExternalStore(subscribe, () => stream.latestOf(topic))
}

/** Calls `listener` with every event while the component is mounted. */
export function useEvents(listener: (event: StreamEvent) => void): void {
  useEffect(() => stream.onEvent(listener), [listener])
}

const subscribeConnected = (listener: () => void) => stream.onConnectedChange(listener)

/** Whether the stream's socket is open: the page's view of whether the backend is there. */
export function useConnected(): boolean {
  return useSyncExternalStore(subscribeConnected, () => stream.connected)
}

/**
 * Calls `again` each time the stream connects after being disconnected: whatever was read while it was away may have
 * changed unheard, by a backend restarted or another page.
 */
export function useOnReconnect(again: () => void): void {
  useEffect(() => {
    let wasConnected = stream.connected
    return stream.onConnectedChange(() => {
      if (stream.connected && !wasConnected) again()
      wasConnected = stream.connected
    })
  }, [again])
}
