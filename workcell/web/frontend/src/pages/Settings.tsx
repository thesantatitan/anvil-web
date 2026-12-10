import * as Tabs from '@radix-ui/react-tabs'
import {
  Activity,
  ArrowLeft,
  Bot,
  Box,
  Boxes,
  Camera,
  Crosshair,
  Database,
  Download,
  Flame,
  FlaskConical,
  Gamepad2,
  Grab,
  Hand,
  Keyboard as KeyboardIcon,
  ListChecks,
  Move3d,
  PanelLeftClose,
  PanelLeftOpen,
  ShieldAlert,
  SlidersHorizontal,
  type LucideIcon,
} from 'lucide-react'
import { useState } from 'react'
import { Link, useSearchParams } from 'react-router'

import { useExperimental, type ExperimentalFeature } from '@/api/experimental'
import { useRobot } from '@/api/robot'
import { savedWorkcell } from '@/api/workcell'
import { ErrorNote } from '@/components/ErrorNote'
import { RunNotes } from '@/components/RobotRun'
import { useHealth } from '@/health/context'
import { ExperimentalBadge } from '@/components/ui/ExperimentalBadge'
import { cn } from '@/lib/utils'

import { ControlHeader } from './control/ControlHeader'

import { useLoaded } from './robot-info/data'
import { Experimental } from './settings/Experimental'
import { BurnIn } from './settings/BurnIn'
import { Cameras } from './settings/Cameras'
import { Data } from './settings/Data'
import { DATA_PARTS } from './settings/dataParts'
import { Checks } from './settings/Checks'
import { Gloves } from './settings/Gloves'
import { ForceFeedback } from './settings/ForceFeedback'
import { Float } from './settings/Float'
import { HealthWindow } from './settings/HealthWindow'
import { Keyboard } from './settings/Keyboard'
import { ConfigureWorkcell } from './settings/ConfigureWorkcell'
import { Quest } from './settings/Quest'
import { Collisions } from './settings/Collisions'
import { Safety } from './settings/Safety'
import { Software } from './settings/Software'
import { Tuning } from './settings/Tuning'
import { View3d } from './settings/View3d'
import { Setup } from './settings/Setup'
import { Zeroing } from './settings/Zeroing'

interface Section {
  id: string
  label: string
  icon: LucideIcon
  /** Shown only with this experimental feature on, and marked with the beaker. */
  experimental?: ExperimentalFeature
}

// The sections, in groups, the first four in the order of the Command Center's tabs: how it is controlled, the robot,
// what looks at it and what it records; then what keeps it safe, what is run on it now and then, and the app itself;
// experimental features last.
const GROUPS: { label: string; sections: Section[] }[] = [
  {
    label: 'Control',
    sections: [
      { id: 'quest', label: 'Quest', icon: Gamepad2 },
      { id: 'leader-follower', label: 'Leader–Follower', icon: Hand },
      { id: 'keyboard', label: 'Keyboard & Mouse', icon: KeyboardIcon },
      { id: 'gloves', label: 'Gloves', icon: Grab, experimental: 'udcap_gloves' },
    ],
  },
  {
    label: 'Robot',
    sections: [
      { id: 'setup', label: 'Robot & control', icon: Bot },
      { id: 'workcell', label: 'Configure workcell', icon: Move3d },
      { id: 'tuning', label: 'Gains', icon: SlidersHorizontal },
    ],
  },
  {
    label: 'Cameras',
    sections: [{ id: 'cameras', label: 'Cameras', icon: Camera }],
  },
  {
    label: 'Data',
    sections: [{ id: 'data', label: 'Data', icon: Database }],
  },
  {
    label: 'Motion & safety',
    sections: [
      { id: 'safety', label: 'Safety', icon: ShieldAlert },
      { id: 'collisions', label: 'Collisions', icon: Boxes, experimental: 'collision_avoidance' },
    ],
  },
  {
    label: 'Maintenance',
    sections: [
      { id: 'checks', label: 'Hardware checks', icon: ListChecks },
      { id: 'zeroing', label: 'Zeroing', icon: Crosshair },
      { id: 'burn-in', label: 'Burn-in', icon: Flame },
    ],
  },
  {
    label: 'App',
    sections: [
      { id: 'view', label: '3D view', icon: Box },
      { id: 'health', label: 'Health window', icon: Activity },
      { id: 'software', label: 'Software', icon: Download },
    ],
  },
  {
    label: 'Experimental',
    sections: [{ id: 'experimental', label: 'Experimental', icon: FlaskConical }],
  },
]
const SECTIONS = GROUPS.flatMap((group) => group.sections)
const FIRST = SECTIONS[0]!.id

// Whether the section list is folded to its icons, kept for the next visit.
const COLLAPSED_KEY = 'anvil.settings.collapsed'

function readCollapsed(): boolean {
  try {
    return localStorage.getItem(COLLAPSED_KEY) === 'yes'
  } catch {
    return false
  }
}

function keepCollapsed(collapsed: boolean): void {
  try {
    if (collapsed) localStorage.setItem(COLLAPSED_KEY, 'yes')
    else localStorage.removeItem(COLLAPSED_KEY)
  } catch {
    // A browser that keeps nothing folds it for this visit only.
  }
}

/** Settings: under the Command Center's header, a section list down the side, foldable to icons, with the way back
 * at its top, and the section chosen beside it. */
export default function Settings() {
  const robot = useRobot()
  const { glance, reloadWorkcell } = useHealth()
  const saved = useLoaded(savedWorkcell)
  const [params, setParams] = useSearchParams()
  const [collapsed, setCollapsed] = useState(readCollapsed)
  const experimental = useExperimental()
  const shown = (sections: Section[]) =>
    sections.filter((candidate) => candidate.experimental === undefined || experimental[candidate.experimental])
  const asked = params.get('tab')
  // A part of Data asked for by name, as each was a section once, opens Data at it.
  const dataPart = DATA_PARTS.some((part) => part.id === asked) ? asked : null
  // Startup, a section once, is part of Safety.
  const wanted = dataPart !== null ? 'data' : asked === 'startup' ? 'safety' : asked
  const section = shown(SECTIONS).some((candidate) => candidate.id === wanted) ? wanted! : FIRST

  const fold = (next: boolean) => {
    setCollapsed(next)
    keepCollapsed(next)
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      {/* The Command Center's own header, so moving between the two changes nothing above the page. */}
      <ControlHeader withTiles={false} glance={glance} onWorkcellChanged={reloadWorkcell} />
      <Tabs.Root
        value={section}
        orientation="vertical"
        onValueChange={(next) => setParams(next === FIRST ? {} : { tab: next }, { replace: true })}
        className="flex min-h-0 flex-1"
      >
        <nav
          className={cn(
            'flex shrink-0 flex-col gap-4 overflow-y-auto border-r border-line bg-card py-4',
            collapsed ? 'w-16 items-center px-2' : 'w-56 px-3'
          )}
        >
          <Link
            to="/"
            title={collapsed ? 'Back to the Command Center' : undefined}
            aria-label="Back to the Command Center"
            className={cn(
              'flex h-10 shrink-0 items-center gap-2 rounded-sm text-sm font-medium text-ink-2 hover:bg-surface',
              collapsed ? 'w-11 justify-center' : 'px-3'
            )}
          >
            <ArrowLeft className="size-4.5" />
            {!collapsed && 'Command Center'}
          </Link>
          <Tabs.List aria-label="Settings" className="flex flex-col gap-4">
            {GROUPS.map((group) => (
              <div
                key={group.label}
                className={cn('flex flex-col gap-1', group.label === 'Experimental' && 'border-t border-line pt-3')}
              >
                {!collapsed && group.label !== 'Experimental' && (
                  <span className="px-3 text-xs font-semibold tracking-wide text-muted uppercase">{group.label}</span>
                )}
                {shown(group.sections).map(({ id, label, icon: Icon, experimental: feature }) => (
                  <Tabs.Trigger
                    key={id}
                    value={id}
                    title={collapsed ? `${label}${feature ? ' (experimental)' : ''}` : undefined}
                    aria-label={label}
                    className={cn(
                      'relative flex h-11 cursor-pointer items-center gap-3 rounded-sm text-[15px] font-medium whitespace-nowrap text-ink-2 hover:bg-surface',
                      'data-[state=active]:bg-ink data-[state=active]:font-semibold data-[state=active]:text-white',
                      collapsed ? 'w-11 justify-center' : 'px-3'
                    )}
                  >
                    <Icon className="size-4.5 shrink-0" />
                    {!collapsed && label}
                    {feature &&
                      (collapsed ? (
                        <span aria-hidden className="absolute top-1.5 right-1.5 size-2 rounded-full bg-warn" />
                      ) : (
                        <ExperimentalBadge className="ml-auto" />
                      ))}
                  </Tabs.Trigger>
                ))}
              </div>
            ))}
          </Tabs.List>
          <span className="flex-1" />
          <button
            type="button"
            onClick={() => fold(!collapsed)}
            aria-label={collapsed ? 'Show the section names' : 'Fold the sections to icons'}
            title={collapsed ? 'Show the section names' : 'Fold the sections to icons'}
            className={cn(
              'flex h-11 cursor-pointer items-center gap-3 rounded-sm text-sm text-muted hover:bg-surface',
              collapsed ? 'w-11 justify-center' : 'px-3'
            )}
          >
            {collapsed ? <PanelLeftOpen className="size-4.5" /> : <PanelLeftClose className="size-4.5" />}
            {!collapsed && 'Hide'}
          </button>
        </nav>
        <div className="flex min-w-0 flex-1 flex-col gap-4 overflow-y-auto px-6 pt-5 pb-4">
          <RunNotes />
          {SECTIONS.find((candidate) => candidate.id === section)?.experimental && (
            <p className="flex items-center gap-2 text-sm text-muted">
              <ExperimentalBadge />
              Part of an experimental feature: it may not work every time, and may change in an update.
            </p>
          )}
          <ErrorNote error={saved.error} />
          <Tabs.Content value="setup">
            <Setup robot={robot} saved={saved.value} onSaved={saved.reload} />
          </Tabs.Content>
          <Tabs.Content value="workcell">
            <ConfigureWorkcell />
          </Tabs.Content>
          <Tabs.Content value="data">
            <Data at={dataPart} />
          </Tabs.Content>
          <Tabs.Content value="tuning" className="flex flex-col gap-4">
            <Float />
            <Tuning robot={robot} saved={saved.value} onSaved={saved.reload} />
          </Tabs.Content>
          <Tabs.Content value="safety">
            <Safety robot={robot} saved={saved.value} />
          </Tabs.Content>
          <Tabs.Content value="collisions">
            <Collisions />
          </Tabs.Content>
          <Tabs.Content value="checks">
            <Checks robot={robot} saved={saved.value} />
          </Tabs.Content>
          <Tabs.Content value="zeroing">
            <Zeroing />
          </Tabs.Content>
          <Tabs.Content value="burn-in">
            <BurnIn />
          </Tabs.Content>
          <Tabs.Content value="quest">
            <Quest saved={saved.value} />
          </Tabs.Content>
          <Tabs.Content value="leader-follower">
            <ForceFeedback robot={robot} />
          </Tabs.Content>
          <Tabs.Content value="software">
            <Software />
          </Tabs.Content>
          <Tabs.Content value="keyboard">
            <Keyboard />
          </Tabs.Content>
          <Tabs.Content value="gloves">
            <Gloves robot={robot} />
          </Tabs.Content>
          <Tabs.Content value="cameras">
            <Cameras saved={saved.value} onSaved={saved.reload} />
          </Tabs.Content>
          <Tabs.Content value="health">
            <HealthWindow />
          </Tabs.Content>
          <Tabs.Content value="view">
            <View3d />
          </Tabs.Content>
          <Tabs.Content value="experimental">
            <Experimental />
          </Tabs.Content>
        </div>
      </Tabs.Root>
    </div>
  )
}
