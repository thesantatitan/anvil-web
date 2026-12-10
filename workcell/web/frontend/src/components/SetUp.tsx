import { Check, Wrench } from 'lucide-react'
import { useState } from 'react'

import { call, client } from '@/api/client'
import { cn } from '@/lib/utils'
import { useLoaded } from '@/pages/robot-info/data'

import { PasswordDialog } from './PasswordDialog'
import { Button } from './ui/Button'

const loadSetup = () => call(client.GET('/api/v1/system/setup'))

// Anvil's guide to the headset's own side: a Meta developer account, developer mode, and allowing USB debugging.
const QUEST_GUIDE = 'https://docs.anvil.bot/user-guides/setting-up-your-quest'

const WHAT = {
  quest: {
    label: 'Set up Quest',
    done: 'The robot’s computer is set up for a Quest',
    title: 'Set up the robot’s computer for a Quest',
    does: 'Installs adb, Android’s tool for talking to the headset over USB, and on Linux a rule that lets it open the headset without root.',
  },
  ffmpeg: {
    label: 'Set up compression',
    done: 'The robot’s computer is set up to compress episodes',
    title: 'Set up the robot’s computer to compress episodes',
    does: 'Installs ffmpeg, which re-encodes an episode’s cameras as video.',
  },
} as const

/**
 * A button that sets this computer up for one thing the stack needs from it: adb and the headset's USB rule for a
 * Quest, or ffmpeg for compression. Its dialog says what it installs and asks for the password where that runs as root;
 * `anvil-robotics setup-quest` and `setup-ffmpeg` do the same from a terminal. Once it is set up, a line says so in its
 * place, which is kept unseen while the first answer comes, so nothing around it moves.
 */
export function SetUp({ what }: { what: 'quest' | 'ffmpeg' }) {
  const setup = useLoaded(loadSetup)
  const [open, setOpen] = useState(false)
  const status = setup.value
  const { label, done, title, does } = WHAT[what]
  if (status === undefined || status[what])
    return (
      <span
        role="status"
        className={cn('flex h-11 items-center gap-1.5 text-sm text-ok-ink', status === undefined && 'invisible')}
      >
        <Check className="size-4 shrink-0" />
        {done}
      </span>
    )

  const install = (password: string | null) =>
    call(
      client.POST('/api/v1/system/setup/{what}', {
        params: { path: { what } },
        body: { password },
      })
    ).then(setup.reload)

  return (
    <>
      <Button variant="quiet" size="sm" onClick={() => setOpen(true)}>
        <Wrench className="size-4" />
        {label}
      </Button>
      <PasswordDialog
        open={open}
        title={title}
        asksPassword={status.needs_password}
        confirm="Install"
        confirming="Installing…"
        onSubmit={install}
        onClose={() => setOpen(false)}
      >
        {what === 'quest' && (
          <p>
            First the headset itself:{' '}
            <a href={QUEST_GUIDE} target="_blank" rel="noreferrer" className="font-medium underline">
              setting up your Quest
            </a>{' '}
            walks through developer mode and allowing USB debugging.
          </p>
        )}
        <p>
          Then the robot&apos;s computer. {does}
          {status.needs_password
            ? ' That runs as root, so it takes your password, which is handed to sudo and kept nowhere.'
            : ''}
        </p>
      </PasswordDialog>
    </>
  )
}
