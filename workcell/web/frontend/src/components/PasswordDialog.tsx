import { type FormEvent, type ReactNode, useState } from 'react'

import { ApiError, errorText } from '@/api/client'

import { Button } from './ui/Button'
import { Dialog, DialogContent } from './ui/Dialog'

/**
 * Asks for the password of the user the web app runs as, for something it does as root through sudo: the backend hands
 * it to sudo and keeps it nowhere. Stays open, saying why, until `onSubmit` succeeds. `children` says what confirming
 * does. Where `asksPassword` is false it only confirms, handing `onSubmit` no password, and asks for one, with
 * `description`, once sudo refuses for want of it: a computer anvil-web setup set up runs as root what the page does
 * without one.
 */
export function PasswordDialog({
  open,
  title,
  description,
  children,
  asksPassword = true,
  confirm,
  confirming = confirm,
  onSubmit,
  onClose,
}: {
  open: boolean
  title: string
  description?: string
  children?: ReactNode
  asksPassword?: boolean
  confirm: string
  confirming?: string
  onSubmit: (password: string | null) => Promise<unknown>
  onClose: () => void
}) {
  const [entered, setEntered] = useState('')
  const [refusal, setRefusal] = useState<string | null>(null)
  const [pending, setPending] = useState(false)
  // Whether sudo refused for want of a password, which is then asked for.
  const [required, setRequired] = useState(false)
  const asks = asksPassword || required

  const close = () => {
    setEntered('')
    setRequired(false)
    setRefusal(null)
    setPending(false)
    onClose()
  }
  const submit = (event: FormEvent) => {
    event.preventDefault()
    setPending(true)
    onSubmit(asks ? entered : null).then(close, (refused: unknown) => {
      const code = refused instanceof ApiError ? refused.code : null
      if (code === 'password_required' && !asks) setRequired(true)
      else setRefusal(code === 'wrong_password' ? 'That is not the password.' : errorText(refused))
      setEntered('')
      setPending(false)
    })
  }

  return (
    <Dialog open={open} onOpenChange={(next) => !next && close()}>
      <DialogContent title={title} description={asks ? description : undefined}>
        <form onSubmit={submit} className="flex flex-col gap-3 text-[15px]">
          {children}
          {asks && (
            <label className="flex flex-col gap-1.5 text-sm font-semibold">
              Password
              <input
                type="password"
                autoComplete="current-password"
                autoFocus
                value={entered}
                onChange={(event) => {
                  setEntered(event.target.value)
                  setRefusal(null)
                }}
                className="rounded-sm border border-line-strong bg-card px-3.5 py-3 text-base font-normal outline-none focus:border-ink"
              />
            </label>
          )}
          {refusal !== null && <span className="text-sm font-medium text-bad-ink">{refusal}</span>}
          <div className="flex justify-end gap-2">
            <Button type="button" variant="quiet" onClick={close}>
              Cancel
            </Button>
            <Button type="submit" variant="dark" disabled={pending || (asks && entered === '')}>
              {pending ? confirming : confirm}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  )
}
