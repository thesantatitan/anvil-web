import { useCallback, type ReactNode } from 'react'

import { call, client, type Schemas } from '@/api/client'
import { useEvents, type StreamEvent } from '@/api/stream'
import { ErrorNote } from '@/components/ErrorNote'
import { SetUp } from '@/components/SetUp'
import { Button } from '@/components/ui/Button'
import { Card, CardLabel } from '@/components/ui/Card'
import { Select } from '@/components/ui/Select'
import { Switch } from '@/components/ui/Switch'
import { useAction } from '@/lib/useAction'

import { useLoaded } from '../robot-info/data'
import { NumberField } from './NumberField'

type Preset = Schemas['X264Preset']
type Settings = Schemas['CompressSettings']

const loadPreferences = () => call(client.GET('/api/v1/preferences'))
const loadCompression = () => call(client.GET('/api/v1/compression'))

// x264's presets, fastest first, as the menu lists them.
const PRESETS: Record<Preset, string> = {
  ultrafast: 'Ultrafast',
  superfast: 'Superfast',
  veryfast: 'Very fast',
  faster: 'Faster',
  fast: 'Fast',
  medium: 'Medium',
  slow: 'Slow',
  slower: 'Slower',
  veryslow: 'Very slow',
  placebo: 'Placebo',
}
const PRESET_OPTIONS = Object.entries(PRESETS).map(([value, label]) => ({ value: value as Preset, label }))

/**
 * Whether every finished episode is compressed while the robot is idle, or only one someone presses Compress on, and
 * the settings either is encoded at: quality, keyframe interval and encoder speed.
 */
export function Compression() {
  const preferences = useLoaded(loadPreferences)
  const compression = useLoaded(loadCompression)
  const action = useAction()
  const auto = preferences.value?.auto_compress ?? false
  const { reload: reloadPreferences } = preferences
  const { reload: reloadCompression } = compression
  // Changed from another page or tab, the settings read here are read again.
  useEvents(
    useCallback(
      (event: StreamEvent) => {
        if (event.kind === 'settings') reloadCompression()
      },
      [reloadCompression]
    )
  )
  const setAuto = useCallback(
    (next: boolean) =>
      action.run('auto', async () => {
        await call(client.PATCH('/api/v1/preferences', { body: { auto_compress: next } }))
        reloadPreferences()
      }),
    [action, reloadPreferences]
  )
  const patch = (body: { [Field in keyof Settings]?: Settings[Field] | null }) =>
    void action.run('compression', async () => {
      await call(client.PATCH('/api/v1/compression', { body }))
      reloadCompression()
    })
  const settings = compression.value?.settings
  const defaults = compression.value?.defaults
  const disabled = settings === undefined || action.pending !== null
  const changed = (field: keyof Settings) =>
    settings !== undefined && defaults !== undefined && settings[field] !== defaults[field]

  return (
    <div className="flex flex-col gap-4">
      <Card className="gap-3">
        <div className="flex items-start justify-between gap-6">
          <div className="flex flex-col gap-1">
            <CardLabel>Auto-compress</CardLabel>
            <span className="text-[17px] font-semibold">
              {auto
                ? 'On: every finished episode is compressed by itself'
                : 'Off: an episode is compressed only when you press Compress on it'}
            </span>
            <p className="max-w-150 text-sm leading-5 text-muted">
              Compressing saves an episode&rsquo;s camera frames as H.264 video, a small part of their size. It is for
              good: the picture loses a little detail, and the original frames are not kept. On, each finished episode
              is compressed while the robot is idle, oldest first. Off, nothing is compressed until you press Compress
              on an episode, under Data or Inspect.
            </p>
            <div className="mt-1">
              <SetUp what="ffmpeg" />
            </div>
          </div>
          <Switch
            checked={auto}
            disabled={preferences.value === undefined || action.pending !== null}
            onCheckedChange={(next) => void setAuto(next)}
            aria-label="Auto-compress"
          />
        </div>
      </Card>
      <Card className="gap-4">
        <div className="flex items-start justify-between gap-6">
          <div className="flex flex-col gap-1">
            <CardLabel>Encoding</CardLabel>
            <span className="text-[17px] font-semibold">How each camera&rsquo;s video is encoded</span>
            <p className="max-w-150 text-sm leading-5 text-muted">
              Every compression from here on uses these, a Compress and auto-compress alike; one under way finishes as
              it started.
            </p>
          </div>
          <Button
            size="sm"
            disabled={disabled || !(changed('crf') || changed('preset') || changed('keyframe_interval_s'))}
            onClick={() => patch({ crf: null, preset: null, keyframe_interval_s: null })}
          >
            Reset
          </Button>
        </div>
        <Setting
          label="Quality"
          about={`x264's constant rate factor, 0 to 51. Lower keeps more detail in a larger file: around 18 is hard to tell from the original, and each 6 up about halves the size.${byDefault(defaults?.crf)}`}
        >
          <NumberField
            label="Quality, constant rate factor"
            className="w-24"
            value={settings?.crf}
            changed={changed('crf')}
            disabled={disabled}
            onCommit={(crf) => patch({ crf })}
          />
        </Setting>
        <Setting
          label="Keyframe every"
          about={`A viewer jumps to a keyframe, so a shorter interval scrubs an episode faster in Inspect or Foxglove, and a longer one keeps the file smaller.${byDefault(defaults && `${defaults.keyframe_interval_s} s`)}`}
        >
          <label className="flex items-center gap-2 text-sm text-muted">
            <NumberField
              label="Keyframe interval, seconds"
              className="w-24"
              value={settings?.keyframe_interval_s}
              changed={changed('keyframe_interval_s')}
              disabled={disabled}
              onCommit={(keyframe_interval_s) => patch({ keyframe_interval_s })}
            />
            s
          </label>
        </Setting>
        <Setting
          label="Encoder speed"
          about={`x264's preset. A slower one makes a smaller file at the same quality, but takes longer on the robot's computer while it is idle.${byDefault(defaults && PRESETS[defaults.preset])}`}
        >
          {settings === undefined ? (
            <div className="h-9 w-40" />
          ) : (
            <Select
              label="Encoder speed"
              size="sm"
              className="w-40"
              value={settings.preset}
              options={PRESET_OPTIONS}
              disabled={disabled}
              onChange={(preset) => patch({ preset })}
            />
          )}
        </Setting>
      </Card>
      <ErrorNote error={preferences.error ?? compression.error ?? action.error} />
    </div>
  )
}

/** The sentence naming a setting's default, once the defaults are read. */
const byDefault = (value: number | string | undefined) => (value === undefined ? '' : ` Default ${value}.`)

/** One setting of the encoding: what it is, what it does, and `children`, the field that sets it. */
function Setting({ label, about, children }: { label: string; about: string; children: ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-6 border-t border-line pt-4">
      <div className="flex flex-col gap-1">
        <span className="text-[15px] font-semibold">{label}</span>
        <p className="max-w-150 text-sm leading-5 text-muted">{about}</p>
      </div>
      <div className="shrink-0">{children}</div>
    </div>
  )
}
