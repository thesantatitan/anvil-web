import * as DropdownMenu from '@radix-ui/react-dropdown-menu'
import { ArrowRight, Check, ChevronDown, GripVertical, Lightbulb, RotateCw } from 'lucide-react'
import { useEffect, useRef, useState, type PointerEvent } from 'react'

import { call, client, type Schemas } from '@/api/client'
import { robotName, type WorkcellWire } from '@/api/workcell'
import { ErrorNote } from '@/components/ErrorNote'
import { Button } from '@/components/ui/Button'
import { Spinner } from '@/components/ui/Spinner'
import { cn } from '@/lib/utils'
import { armLabel } from '@/pages/robot-info/data'

import { CanReading } from './CanReading'
import { missingMotors, type ArmLink, type PlacedBy } from './armLinks'
import { lifeStatus, type ArmLife } from './armsAlive'

type HardwareReport = Schemas['HardwareReport']
type Port = Schemas['SurveyedInterface']

/** What put an arm on its interface, on the line between the two; `null` for someone. */
const PLACED_BY: Record<PlacedBy, { label: string; title: string }> = {
  records: { label: 'from records', title: 'The motors on this interface are flashed as this arm' },
  only: { label: 'only one', title: 'The only interface with motors on it' },
  guess: { label: 'guess', title: 'Nothing on CAN tells these arms apart, so this is a guess to confirm' },
}
const PLACED_BY_YOU = { label: 'set by you', title: 'Set by you' }

// How far a press travels before it is a drag and not a tap, px.
const DRAG_START_PX = 6

/** An arm chip being dragged: where the pointer is, and the interface under it. */
interface Drag {
  arm: string
  x: number
  y: number
  over: string | null
}

/** Whether `link`'s arm is the one to offer first on `port`: the survey expects it could be there and nothing has
 * placed it on another port yet. The others are still there for someone to pick over it. */
function expected(link: ArmLink, port: string): boolean {
  const settled = link.link !== null && link.link !== port && link.placedBy !== 'guess'
  return !settled && (link.couldBeOn?.includes(port) ?? true)
}

/** Whether the survey says any arm of `links` could be on `port`: none could be on a leader's, under the Quest. */
function anyCouldBeOn(links: ArmLink[], port: string): boolean {
  return links.some((link) => link.couldBeOn?.includes(port) ?? true)
}

/** The interface whose row is under a point of the page. */
function portAt(x: number, y: number): string | null {
  return document.elementFromPoint(x, y)?.closest('[data-port]')?.getAttribute('data-port') ?? null
}

/** The arm a surveyed interface's motors make, as a customer knows it, e.g. `OpenYAM`; `null` where they make none. */
function madeOf(port: Port): string | null {
  const variant = port.identified?.candidates[0]?.variant
  const [family, version] = variant?.split('/v') ?? []
  return family && version ? robotName(family, Number(version)) : null
}

/** How the matching stands: done, or what it still wants of someone, the arms' check `lives` counted once it is in. */
function statusOf(
  wire: WorkcellWire,
  links: ArmLink[],
  ports: Port[],
  lives: ArmLife[] | null
): { done: boolean; text: string } {
  const names = (found: ArmLink[]) => found.map((link) => armLabel(wire, link.arm)).join(', ')
  if (links.some((link) => link.link !== null && link.placedBy === 'guess')) {
    return { done: false, text: 'Confirm which arm is which' }
  }
  const unplaced = links.filter((link) => link.link === null)
  if (unplaced.length > 0) return { done: false, text: `${names(unplaced)}: not on an interface` }
  const portOf = (link: ArmLink) => ports.find((port) => port.interface === link.link)
  const quiet = links.filter((link) => portOf(link)?.motors.length === 0)
  if (quiet.length > 0) return { done: false, text: `${names(quiet)}: no motors answering` }
  const short = links.filter((link) => {
    const life = lives?.find((found) => found.arm === link.arm)
    const arm = wire.robot.arms.find((one) => one.name === link.arm)
    return (life !== undefined && !lifeStatus(life).ok) || missingMotors(portOf(link)!, arm) > 0
  })
  if (short.length > 0) return { done: false, text: `${names(short)}: some motors not answering` }
  return { done: true, text: links.some((link) => link.placedBy === null) ? 'Matched by you' : 'Matched automatically' }
}

/**
 * Which arm is on which CAN interface, as one setup step in a box of its own: folded to a line where the survey matched
 * every arm, open where it wants someone and while an interface is lit. Open, every interface the machine has is a row: its name, the motors that
 * answered on it and the arm they make, wired to the arm it carries, which someone changes by dragging the arm to
 * another row or picking one from its menu, whichever arm was there swapping over. An interface can be lit up, its
 * motors enabled limp and green against the others' red, and the arm that glows picked on its row, or none of them
 * where more interfaces carry motors than the robot has arms, as with a pair's leaders under the Quest: the way to the
 * matching for someone who cannot tell the interfaces apart, not the matching itself. While the interfaces are read
 * again it stays as the last survey found it, greyed, the line by Scan again saying so.
 */
export function ArmMap({
  wire,
  links,
  hardware,
  lives,
  checking,
  reading,
  lit,
  onLit,
  onAssign,
  onRuleOut,
  onConfirm,
  onReread,
}: {
  wire: WorkcellWire
  links: ArmLink[]
  hardware: HardwareReport
  /** Each arm as its check heard it, `null` while there is none. */
  lives: ArmLife[] | null
  checking: boolean
  /** The interfaces are being read again, which may change every row. */
  reading: boolean
  lit: string | null
  onLit: (port: string | null) => void
  /** Puts `arm` on `port`, said by someone, inferring each arm it leaves one port for: returns the port to ask about
   * next, `null` for none. */
  onAssign: (arm: string, port: string) => string | null
  /** Says `port` carries none of the arms, said by someone: returns the port to ask about next, `null` for none. */
  onRuleOut: (port: string) => string | null
  /** Keeps every guessed arm where it is, said by someone. */
  onConfirm: () => void
  /** Reads the CAN interfaces again, for an arm plugged in or powered since. */
  onReread: () => void
}) {
  const ports = hardware.interfaces ?? []
  const status = statusOf(wire, links, ports, lives)
  // Someone's own folding, which outranks the step's: open while it wants them or asks about a lit interface, folded
  // once done.
  const [folded, setFolded] = useState<boolean | null>(null)
  const open = folded === null ? !status.done || lit !== null : !folded
  const [menu, setMenu] = useState<string | null>(null)
  const [drag, setDrag] = useState<Drag | null>(null)
  const press = useRef<{ arm: string; x: number; y: number; moved: boolean } | null>(null)
  const [error, setError] = useState<unknown>(null)
  // The calls that light and let go, one after another in the order asked, whatever the page shows meanwhile.
  const calls = useRef<Promise<unknown>>(Promise.resolve())
  const shown = useRef(lit)
  const anyLit = useRef(false)
  useEffect(() => {
    shown.current = lit
  }, [lit])

  /** Lights `port`, shown at once: the call takes a few milliseconds, and says so if it was refused. */
  function light(port: Port) {
    anyLit.current = true
    setError(null)
    onLit(port.interface)
    const motors = port.motors.map(({ slave, master }) => ({ slave, master }))
    calls.current = calls.current
      .then(() => call(client.PUT('/api/v1/hardware/enabled', { body: { interface: port.interface, motors } })))
      .catch((refused: unknown) => {
        setError(refused)
        if (shown.current === port.interface) onLit(null)
      })
  }
  function off() {
    onLit(null)
    calls.current = calls.current.then(() => call(client.DELETE('/api/v1/hardware/enabled'))).catch(setError)
  }

  /** Lights the interface to ask about next, or none once there is none. */
  function ask(next: string | null) {
    const port = ports.find((found) => found.interface === next)
    if (port) light(port)
    else off()
  }

  /** The glowing interface is `arm`'s: put there, and on to the next one still to say, if any. */
  function glowing(arm: string) {
    if (lit !== null) ask(onAssign(arm, lit))
  }

  /** The glowing interface is none of the arms': ruled out, and on to the next one still to say, if any. */
  function glowingIsNone() {
    if (lit !== null) ask(onRuleOut(lit))
  }

  // Leaving with an interface lit lets it go.
  useEffect(
    () => () => {
      if (anyLit.current) void call(client.DELETE('/api/v1/hardware/enabled')).catch(() => undefined)
    },
    []
  )

  /** An arm chip's pointer handlers: dragged onto a row it is put on that interface, tapped it does `onTap`. */
  function chip(arm: string, onTap?: () => void) {
    const end = () => {
      press.current = null
      setDrag(null)
    }
    return {
      onPointerDown: (event: PointerEvent<HTMLElement>) => {
        if (event.button !== 0) return
        // Keeps the menu from opening on the press, which may be the start of a drag.
        event.preventDefault()
        event.currentTarget.setPointerCapture(event.pointerId)
        press.current = { arm, x: event.clientX, y: event.clientY, moved: false }
      },
      onPointerMove: (event: PointerEvent<HTMLElement>) => {
        const pressed = press.current
        if (pressed === null) return
        const far = Math.hypot(event.clientX - pressed.x, event.clientY - pressed.y) > DRAG_START_PX
        if (!pressed.moved && !far) return
        pressed.moved = true
        setDrag({ arm, x: event.clientX, y: event.clientY, over: portAt(event.clientX, event.clientY) })
      },
      onPointerUp: (event: PointerEvent<HTMLElement>) => {
        const pressed = press.current
        end()
        if (pressed === null) return
        if (!pressed.moved) return onTap?.()
        const over = portAt(event.clientX, event.clientY)
        if (over !== null && over !== links.find((link) => link.arm === arm)?.link) onAssign(arm, over)
      },
      onPointerCancel: end,
    }
  }

  const unplaced = links.filter((link) => link.link === null)
  const anyMotors = ports.some((port) => port.motors.length > 0)
  const guessed = links.some((link) => link.link !== null && link.placedBy === 'guess')
  // Where every arm could be on only some of the ports, the drives tell the roles apart and leave only the sides.
  const armPorts = ports.filter((port) => port.motors.length > 0).length
  const sidesOnly = links.every((link) => link.couldBeOn !== null && link.couldBeOn.length < armPorts)

  return (
    <section
      className={cn(
        'flex flex-col rounded-md border bg-card transition-colors',
        status.done ? 'border-line' : 'border-warn-dot'
      )}
      data-testid="arm-map"
      data-done={status.done}
      data-reading={reading || undefined}
    >
      <button
        type="button"
        aria-expanded={open}
        className={cn(
          'flex min-h-14 cursor-pointer items-center gap-3 rounded-md px-4 py-2.5 text-left',
          reading && 'opacity-50'
        )}
        onClick={() => setFolded(open)}
      >
        <span
          key={String(status.done)}
          className={cn(
            'flex size-7 shrink-0 animate-pop items-center justify-center rounded-full text-sm font-bold text-white',
            status.done ? 'bg-ok' : 'bg-warn-dot text-ink'
          )}
        >
          {status.done ? <Check className="size-4" strokeWidth={3} /> : '!'}
        </span>
        <span className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span className="flex flex-wrap items-baseline gap-x-2.5">
            <span className="text-[15px] font-semibold">Arms on CAN interfaces</span>
            <span className={cn('text-sm font-medium', status.done ? 'text-ok-ink' : 'text-warn')}>{status.text}</span>
          </span>
          {!open && (
            <span className="flex flex-wrap gap-x-4 gap-y-0.5 text-[13px] text-muted">
              {ports.flatMap((port) => {
                const on = links.find((link) => link.link === port.interface)
                if (on === undefined) return []
                return (
                  <span key={port.interface} className="flex items-center gap-1.5">
                    <span className="font-mono">{port.interface}</span>
                    <ArrowRight className="size-3.5 text-faint" />
                    <span className="font-medium text-ink-2">{armLabel(wire, on.arm)}</span>
                  </span>
                )
              })}
            </span>
          )}
        </span>
        <span className="flex shrink-0 items-center gap-1 text-sm text-muted">
          {open ? 'Hide' : 'Change'}
          <ChevronDown className={cn('size-4 transition-transform', open && 'rotate-180')} />
        </span>
      </button>

      {open && (
        <div
          className={cn(
            'flex flex-col gap-3 border-t border-line px-4 pt-3.5 pb-4',
            reading && '[&>*:not([data-reading])]:opacity-50'
          )}
        >
          {guessed && (
            <div className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-sm bg-warn-bg px-3.5 py-2.5">
              <p className="min-w-0 flex-1 text-sm">
                Nothing on CAN tells {sidesOnly ? 'left from right' : 'these arms apart'}, so this match is a guess.
                Light one up to check, or confirm it.
              </p>
              <Button variant="dark" size="sm" disabled={lit !== null} onClick={onConfirm}>
                <Check className="size-4" />
                It&apos;s right
              </Button>
            </div>
          )}
          <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)] gap-x-30 px-0.5 text-xs font-semibold tracking-wide text-subtle uppercase">
            <span>CAN interface</span>
            <span>Arm</span>
          </div>
          <div className="flex flex-col gap-2">
            {ports.map((port) => {
              const on = links.find((link) => link.link === port.interface)
              const life = on && lives?.find((found) => found.arm === on.arm)
              return (
                <Row
                  key={port.interface}
                  wire={wire}
                  port={port}
                  links={links}
                  on={on}
                  life={life ?? null}
                  checking={checking}
                  lit={lit}
                  dragOver={drag !== null && drag.over === port.interface}
                  dragging={drag?.arm ?? null}
                  menuOpen={menu === port.interface}
                  onMenu={(isOpen) => setMenu(isOpen ? port.interface : null)}
                  chip={chip}
                  onLight={() => (lit === port.interface ? off() : light(port))}
                  onGlowing={glowing}
                  onGlowingIsNone={armPorts > links.length ? glowingIsNone : null}
                  onAssign={(arm) => onAssign(arm, port.interface)}
                />
              )
            })}
          </div>
          {unplaced.length > 0 && (
            <div className="flex flex-wrap items-center gap-2 text-sm text-warn">
              Not on an interface:
              {unplaced.map((link) => (
                <span
                  key={link.arm}
                  {...chip(link.arm)}
                  className={cn(
                    'flex h-9 cursor-grab touch-none items-center gap-1.5 rounded-sm border border-dashed border-warn bg-card pr-3 pl-1.5 font-semibold text-ink select-none',
                    drag?.arm === link.arm && 'opacity-30'
                  )}
                >
                  <GripVertical className="size-4 text-faint" />
                  {armLabel(wire, link.arm)}
                </span>
              ))}
              <span className="text-muted">Drag it onto its interface, or pick it on that row.</span>
            </div>
          )}
          <div data-reading className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
            {reading ? (
              <CanReading />
            ) : (
              <p className="flex min-w-0 items-center gap-1.5 text-[13px] text-muted">
                {anyMotors ? (
                  <>
                    <Lightbulb className="size-4 shrink-0" />
                    Not sure which is which? Light up an interface and see which arm&apos;s motors turn green.
                  </>
                ) : (
                  'No motors answer on any interface. Plug in and power the arms, then scan again.'
                )}
              </p>
            )}
            <Button
              variant="ghost"
              size="sm"
              className="-mr-2 h-9"
              disabled={lit !== null || reading}
              onClick={onReread}
            >
              <RotateCw className="size-4" />
              Scan again
            </Button>
          </div>
          <ErrorNote error={error} />
        </div>
      )}

      {drag && (
        <span
          className="pointer-events-none fixed z-50 flex h-10 -translate-x-1/2 -translate-y-1/2 rotate-2 items-center gap-1.5 rounded-sm bg-ink pr-3.5 pl-2 font-semibold text-white shadow-xl"
          style={{ left: drag.x, top: drag.y }}
        >
          <GripVertical className="size-4 text-white/50" />
          {armLabel(wire, drag.arm)}
        </span>
      )}
    </section>
  )
}

/** One interface and the arm on it: the port, the wire between them and what put it there, and the arm's slot. */
function Row({
  wire,
  port,
  links,
  on,
  life,
  checking,
  lit,
  dragOver,
  dragging,
  menuOpen,
  onMenu,
  chip,
  onLight,
  onGlowing,
  onGlowingIsNone,
  onAssign,
}: {
  wire: WorkcellWire
  port: Port
  links: ArmLink[]
  on: ArmLink | undefined
  life: ArmLife | null
  checking: boolean
  lit: string | null
  dragOver: boolean
  dragging: string | null
  menuOpen: boolean
  onMenu: (open: boolean) => void
  chip: (arm: string, onTap?: () => void) => object
  onLight: () => void
  onGlowing: (arm: string) => void
  /** Says the glowing arm is none of the workcell's; `null` where every interface with motors carries one of them. */
  onGlowingIsNone: (() => void) | null
  onAssign: (arm: string) => void
}) {
  const glows = lit === port.interface
  // A port none of this workcell's arms could be on, as a leader's is to the Quest's: faded, though still someone's to
  // light up or put an arm on.
  const undriven = !anyCouldBeOn(links, port.interface)
  const dimmed = lit !== null && !glows
  const answered = port.motors.length
  const placed = on === undefined ? null : on.placedBy === null ? PLACED_BY_YOU : PLACED_BY[on.placedBy]
  const guess = on?.placedBy === 'guess'
  const check = on && life && !checking && !glows ? lifeStatus(life) : null
  const made = madeOf(port)
  const missing = missingMotors(
    port,
    wire.robot.arms.find((arm) => arm.name === on?.arm)
  )
  const flashed = [port.identified?.side, port.identified?.role].filter(Boolean).join(' ')

  return (
    <div
      data-port={port.interface}
      className={cn(
        'grid grid-cols-[minmax(0,1fr)_7.5rem_minmax(0,1fr)] items-center transition-opacity',
        (dimmed || (undriven && !glows)) && 'opacity-40'
      )}
    >
      <div
        className={cn(
          '@container flex min-h-16 items-center gap-3 rounded-sm border py-2 pr-2 pl-3.5 transition-[background-color,border-color,box-shadow]',
          glows
            ? 'border-ok bg-ok-bg shadow-[0_0_0_4px_rgb(22_135_74/0.16)]'
            : answered > 0
              ? 'border-line-strong bg-surface'
              : 'border-dashed border-line-strong'
        )}
      >
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <div className="flex items-center gap-2.5">
            <span className={cn('font-mono text-[15px] font-semibold', answered === 0 && 'text-subtle')}>
              {port.interface}
            </span>
            <Motors port={port} missing={answered > 0 ? missing : 0} glows={glows} />
          </div>
          <span
            className={cn('truncate text-[13px]', answered > 0 ? 'text-muted' : 'text-subtle')}
            title={port.error ?? ''}
          >
            {answered > 0
              ? [
                  `${missing > 0 ? `${answered} of ${answered + missing}` : answered} motors`,
                  made,
                  flashed && `flashed ${flashed}`,
                  undriven && 'not driven',
                ]
                  .filter(Boolean)
                  .join(' · ')
              : (port.error ?? 'No motors answering')}
          </span>
        </div>
        {answered > 0 && (
          <button
            type="button"
            aria-pressed={glows}
            aria-label={glows ? `Turn off ${port.interface}` : `Light up ${port.interface}`}
            title={glows ? 'Turn off' : 'Light up its motors to see which arm this is'}
            onClick={onLight}
            className={cn(
              'relative flex h-11 min-w-11 shrink-0 cursor-pointer items-center justify-center gap-1.5 rounded-full border px-3 text-sm font-medium transition-colors',
              glows ? 'border-ok bg-ok text-white' : 'border-line-strong bg-card text-ink-2 hover:border-ink'
            )}
          >
            {glows && <span className="absolute inset-0 animate-ping rounded-full bg-ok opacity-25" />}
            <Lightbulb className="relative size-4.5" />
            <span className="relative @max-[18rem]:hidden">{glows ? 'Lit' : 'Light up'}</span>
          </button>
        )}
      </div>

      <div className="relative flex h-full items-center" title={placed?.title}>
        <span
          className={cn(
            'h-0.5 w-full',
            glows
              ? 'animate-wire-flow bg-[linear-gradient(90deg,var(--color-ok)_50%,transparent_50%)] bg-size-[12px_100%]'
              : on === undefined
                ? 'bg-[linear-gradient(90deg,var(--color-line-strong)_50%,transparent_50%)] bg-size-[8px_100%]'
                : guess
                  ? 'bg-[linear-gradient(90deg,var(--color-warn-dot)_50%,transparent_50%)] bg-size-[8px_100%]'
                  : 'bg-ink'
          )}
        />
        {placed && !glows && (
          <span
            className={cn(
              'absolute bottom-1/2 left-1/2 -translate-x-1/2 pb-1.5 text-[11px] font-medium whitespace-nowrap',
              guess ? 'text-warn' : 'text-subtle'
            )}
          >
            {placed.label}
          </span>
        )}
      </div>

      {glows ? (
        <div className="flex min-h-16 flex-col justify-center gap-1.5 rounded-sm border border-ok bg-ok-bg px-3 py-2">
          <span className="text-sm font-semibold text-ok-ink">Which arm turned green?</span>
          <div className="flex flex-wrap gap-1.5">
            {links.map((link) => {
              const likely = expected(link, port.interface)
              return (
                <Button
                  key={link.arm}
                  variant={likely ? 'dark' : 'quiet'}
                  size="sm"
                  className={cn('h-9', !likely && 'font-medium text-muted')}
                  title={
                    likely ? undefined : `The survey does not expect ${armLabel(wire, link.arm)} on ${port.interface}`
                  }
                  onClick={() => onGlowing(link.arm)}
                >
                  {armLabel(wire, link.arm)}
                </Button>
              )
            })}
            {onGlowingIsNone && (
              <Button
                variant="quiet"
                size="sm"
                className="h-9 font-medium text-muted"
                title="The arm that turned green is not one this robot drives"
                onClick={onGlowingIsNone}
              >
                None of these
              </Button>
            )}
          </div>
        </div>
      ) : (
        <div className="flex min-h-16 flex-col justify-center gap-1">
          <DropdownMenu.Root modal={false} open={menuOpen} onOpenChange={onMenu}>
            <DropdownMenu.Trigger asChild disabled={dimmed}>
              <button
                key={on?.arm ?? ''}
                type="button"
                aria-label={`Arm on ${port.interface}: ${on ? armLabel(wire, on.arm) : 'none'}`}
                {...(on ? chip(on.arm, () => onMenu(true)) : { onClick: () => onMenu(true) })}
                className={cn(
                  'flex h-11 w-full min-w-0 touch-none items-center gap-1.5 rounded-sm pr-3 pl-2 text-left select-none',
                  on
                    ? 'animate-pop cursor-grab bg-ink font-semibold text-white'
                    : 'cursor-pointer border border-dashed border-line-strong pl-3.5 text-subtle hover:border-ink',
                  on && dragging === on.arm && 'opacity-30',
                  dragOver && 'ring-2 ring-accent ring-offset-2'
                )}
              >
                {on && <GripVertical className="size-4 shrink-0 text-white/50" />}
                <span className="min-w-0 flex-1 truncate">{on ? armLabel(wire, on.arm) : 'No arm'}</span>
                {on && checking && <Spinner className="size-3.5 text-white/60" />}
                {check?.ok && <Check className="size-4 shrink-0 text-[#7ee2a8]" />}
                <ChevronDown className={cn('size-4 shrink-0', on ? 'text-white/60' : 'text-faint')} />
              </button>
            </DropdownMenu.Trigger>
            <DropdownMenu.Portal>
              <DropdownMenu.Content
                align="start"
                sideOffset={6}
                className="z-50 flex min-w-[var(--radix-dropdown-menu-trigger-width)] flex-col rounded-lg border border-line bg-card p-1.5 shadow-xl"
              >
                {links.map((link) => (
                  <DropdownMenu.Item
                    key={link.arm}
                    onSelect={() => onAssign(link.arm)}
                    className="flex h-11 cursor-pointer items-center gap-3 rounded-sm px-3 text-[15px] outline-none data-highlighted:bg-surface"
                  >
                    <span className={cn('flex-1', expected(link, port.interface) ? 'font-semibold' : 'text-muted')}>
                      {armLabel(wire, link.arm)}
                    </span>
                    <span className="font-mono text-xs text-subtle">
                      {link.arm === on?.arm ? '' : (link.link ?? 'not placed')}
                    </span>
                    <Check className={cn('size-4', link.arm !== on?.arm && 'invisible')} />
                  </DropdownMenu.Item>
                ))}
              </DropdownMenu.Content>
            </DropdownMenu.Portal>
          </DropdownMenu.Root>
          {check && !check.ok && (
            <span className="flex items-center gap-1.5 px-1 text-[13px] font-medium text-warn">
              <span className="size-1.5 shrink-0 rounded-full bg-warn" />
              {check.text}
            </span>
          )}
        </div>
      )}
    </div>
  )
}

/** An interface's motors as lamps, one each: green while lit as theirs are, and a hollow one for each the arm they
 * make has that did not answer. Each says what its motor reports of itself. */
function Motors({ port, missing, glows }: { port: Port; missing: number; glows: boolean }) {
  return (
    <span className="flex items-center gap-1">
      {port.motors.map((motor) => (
        <span
          key={motor.slave}
          title={[
            motor.record ?? `ID ${motor.slave}`,
            motor.status,
            motor.temp_mos_c === null ? null : `${motor.temp_mos_c} °C`,
          ]
            .filter(Boolean)
            .join(' · ')}
          className={cn(
            'size-2 rounded-full transition-colors',
            glows ? 'bg-ok shadow-[0_0_6px_var(--color-ok)]' : 'bg-ink-2'
          )}
        />
      ))}
      {Array.from({ length: missing }, (_, index) => (
        <span key={`missing-${index}`} title="Did not answer" className="size-2 rounded-full border border-warn" />
      ))}
    </span>
  )
}
