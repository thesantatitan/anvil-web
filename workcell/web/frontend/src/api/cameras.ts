import { pageHidden, ReconnectingSocket, socketUrl, type SocketFactory } from './socket'

/** A frame's header, as `anvil_web.camera_stream.message` writes it. */
export interface FrameHeader {
  camera: string
  t_ns: number
  sequence: number
  width_px: number
  height_px: number
}

export interface Frame {
  header: FrameHeader
  jpeg: Uint8Array<ArrayBuffer>
}

const HEADER_LENGTH_BYTES = 4

/** What a camera that links at USB 3 but came up at USB 2 means and what to do about it, said beside its name. */
export const USB2_FALLBACK_TEXT =
  'A camera at USB 2 offers only its slower modes: unplug it and plug it back in, firmly, and it most often comes ' +
  'back at USB 3.'
// A camera the backend could not send, not open yet or stopped, is asked for again this often while it is wanted.
const RETRY_CAMERA_MS = 2000

/** One binary message: a 4-byte big-endian header length, the JSON header, then the camera's JPEG. */
export function parseFrame(buffer: ArrayBuffer): Frame {
  const headerLength = new DataView(buffer).getUint32(0, false)
  const headerBytes = new Uint8Array(buffer, HEADER_LENGTH_BYTES, headerLength)
  const header = JSON.parse(new TextDecoder().decode(headerBytes)) as FrameHeader
  return { header, jpeg: new Uint8Array(buffer, HEADER_LENGTH_BYTES + headerLength) }
}

export interface CameraListener {
  frame: (frame: Frame) => void
  error: (error: string) => void
}

interface Want {
  camera: string
  rateHz: number
  listener: CameraListener
}

/** `WS /api/v1/cameras/stream`, shared by every camera view on the page. */
export class CameraStream extends ReconnectingSocket {
  private readonly wants = new Set<Want>()
  private cameraRetryTimer: ReturnType<typeof setTimeout> | null = null

  constructor(url: () => string = () => socketUrl('/api/v1/cameras/stream'), makeSocket?: SocketFactory) {
    super(url, makeSocket ?? ((socketAddress) => new WebSocket(socketAddress)))
  }

  subscribe(camera: string, rateHz: number, listener: CameraListener): () => void {
    const want = { camera, rateHz, listener }
    this.wants.add(want)
    this.resubscribe()
    return () => {
      this.wants.delete(want)
      this.resubscribe()
    }
  }

  protected subscription(): object | null {
    // A hidden page decodes no frames, and the backend reads none for it.
    if (this.wants.size === 0 || pageHidden()) return null
    const rates: Record<string, number> = {}
    for (const want of this.wants) rates[want.camera] = Math.max(rates[want.camera] ?? 0, want.rateHz)
    return rates
  }

  protected receive(data: string | ArrayBuffer): void {
    if (typeof data === 'string') {
      const note = JSON.parse(data) as { camera: string | null; error: string }
      for (const want of this.wants) {
        if (note.camera === null || note.camera === want.camera) want.listener.error(note.error)
      }
      this.retryLater()
      return
    }
    const frame = parseFrame(data)
    for (const want of this.wants) {
      if (want.camera === frame.header.camera) want.listener.frame(frame)
    }
    // Handled, so the backend may send more: it sends a page only a few frames ahead of what it has said it handled.
    this.send({ ack: 1 })
  }

  private retryLater(): void {
    if (this.cameraRetryTimer !== null) return
    this.cameraRetryTimer = setTimeout(() => {
      this.cameraRetryTimer = null
      this.resubscribe()
    }, RETRY_CAMERA_MS)
  }
}

export const cameraStream = new CameraStream()
