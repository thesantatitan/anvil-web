/** A camera's own serial, selectable whole so it can be copied; nothing for one that has none. */
export function Serial({ serial }: { serial: string | null | undefined }) {
  if (serial == null) return null
  return <span className="font-mono text-[13px] whitespace-nowrap text-muted select-all">{serial}</span>
}
