import { TriangleAlert } from 'lucide-react'
import { Component, createRef, type ErrorInfo, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

import { reportError } from '@/api/errors'
import { cn } from '@/lib/utils'

import { BACKGROUND } from './scene'

/**
 * A 3D view that, should it break while drawing, fills `className`, its box, as the view would, so a viewer is plainly
 * missing there and the rest of the page keeps working: a browser that cannot make a WebGL context, one with no GPU or
 * with it turned off, among them. What it caught is reported. While the browser has taken the view's WebGL context
 * back, as a phone does with a page in the background, it says so in the same box, and the view returns with the
 * context; that is no bug, and nothing is reported.
 */
export class SceneBoundary extends Component<
  { className: string; children: ReactNode },
  { error: unknown; lostIn: HTMLElement | null }
> {
  state = { error: null as unknown, lostIn: null as HTMLElement | null }
  private readonly box = createRef<HTMLDivElement>()
  // The box of the view whose canvas lost its context.
  private readonly lost = (event: Event) => this.setState({ lostIn: (event.target as HTMLElement).parentElement })
  private readonly restored = () => this.setState({ lostIn: null })

  static getDerivedStateFromError(error: unknown) {
    return { error }
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    reportError(error, 'react', info.componentStack ?? null)
  }

  // On the way down, as the canvas's context events do not bubble.
  componentDidMount() {
    this.box.current?.addEventListener('webglcontextlost', this.lost, true)
    this.box.current?.addEventListener('webglcontextrestored', this.restored, true)
  }

  componentWillUnmount() {
    this.box.current?.removeEventListener('webglcontextlost', this.lost, true)
    this.box.current?.removeEventListener('webglcontextrestored', this.restored, true)
  }

  render() {
    if (this.state.error !== null) {
      const message = this.state.error instanceof Error ? this.state.error.message : String(this.state.error)
      return (
        <Note
          className={this.props.className}
          title="The 3D view could not be drawn in this browser"
          detail={message}
        />
      )
    }
    // Over the view rather than in its place, which keeps the view its size: hidden, it would measure nothing, and a
    // drag still going would turn it by dividing by that.
    return (
      <>
        <div ref={this.box} className="contents">
          {this.props.children}
        </div>
        {this.state.lostIn !== null &&
          createPortal(
            <Note
              className="absolute inset-0 z-20"
              title="The browser took back the 3D view's drawing context"
              detail="It does so to a page in the background or short of memory; the view comes back once it gives the context back."
            />,
            this.state.lostIn
          )}
      </>
    )
  }
}

function Note({ className, title, detail }: { className: string; title: string; detail: string }) {
  return (
    <div
      role="alert"
      className={cn(className, 'flex flex-col items-center justify-center gap-1.5 p-4 text-center text-sm')}
      style={{ backgroundColor: `#${BACKGROUND.toString(16).padStart(6, '0')}` }}
    >
      <TriangleAlert className="size-5 text-bad" />
      <p className="font-medium">{title}</p>
      <p className="max-w-prose text-muted">{detail}</p>
    </div>
  )
}
