import { useCallback, useEffect, useState } from 'react'

import { call, client, type Schemas } from './client'
import { useEvents, type StreamEvent } from './stream'

/** Where each copy of the workcell's unit stands, as `GET /workcell/placement` gives it. */
export type Placement = Schemas['Placement']
export type PlacedMount = Schemas['PlacedMount']
/** A mount moved as the page moves it: every field of it stated. */
export type MountChange = Omit<PlacedMount, 'joint'>

/** The saved robot as it stands, a zip of its URDF and meshes, as `GET /workcell/export` hands it over. */
export const EXPORT_URL = '/api/v1/workcell/export'

/**
 * The placement as the page edits it: what was read, with a change shown at once and saved straight after; a refused
 * one is read back over. Read again whenever the settings change, from this page or another.
 */
export function usePlacement() {
  const [placement, setPlacement] = useState<Placement | undefined>(undefined)
  const [error, setError] = useState<unknown>(null)

  const reload = useCallback(() => {
    call(client.GET('/api/v1/workcell/placement')).then(
      (read) => {
        setPlacement(read as Placement)
        setError(null)
      },
      (refused: unknown) => setError(refused)
    )
  }, [])
  useEffect(reload, [reload])
  useEvents(
    useCallback(
      (event: StreamEvent) => {
        if (event.kind === 'settings') reload()
      },
      [reload]
    )
  )

  const save = useCallback(
    (change: Schemas['PlacementChange']) => {
      call(client.PATCH('/api/v1/workcell/placement', { body: change })).then(
        (saved) => {
          setPlacement(saved as Placement)
          setError(null)
        },
        (refused: unknown) => {
          setError(refused)
          reload()
        }
      )
    },
    [reload]
  )

  const move = useCallback(
    (moved: MountChange) => {
      setPlacement(
        (shown) =>
          shown && {
            ...shown,
            mounts: shown.mounts.map((mount) => (mount.prefix === moved.prefix ? { ...mount, ...moved } : mount)),
          }
      )
      save({ mounts: [moved], fingers: {} })
    },
    [save]
  )

  return { placement, error, move }
}
