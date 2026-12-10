/** What each readiness severity is called on the page. */
const SEVERITY_LABELS: Record<string, string> = { pass: 'Passed', warn: 'Warning', missing: 'Missing', fail: 'Failed' }

export function severityLabel(severity: string): string {
  return SEVERITY_LABELS[severity] ?? severity
}

/** Whether a finding shows as a problem rather than a warning: a part that did not answer, or one that is wrong. */
export function isProblem(severity: string): boolean {
  return severity === 'fail' || severity === 'missing'
}

// The most lines a summary of findings runs to; past it, the rest are counted.
const SUMMARY_LINES = 3

const AND = new Intl.ListFormat('en-US', { type: 'conjunction' })

type Gathered = { subject: string; detail: string; arm: string | null; joint: string | null }

/** What `findings` are about, said together: a lone motor by name, several of an arm's counted rather than listed. */
function nameTogether(findings: Gathered[]): string {
  const motorsOf = (arm: string) => findings.filter((finding) => finding.arm === arm && finding.joint !== null).length
  const counted = (finding: Gathered): finding is Gathered & { arm: string } =>
    finding.joint !== null && finding.arm !== null && motorsOf(finding.arm) > 1
  const named = findings.filter((finding) => !counted(finding)).map((finding) => finding.subject)
  const arms = [...new Set(findings.filter(counted).map((finding) => finding.arm))]
  if (arms.length === 0) return named.join(', ')
  const motors = `${findings.length - named.length} motors on the ${AND.format(arms)} arm${arms.length === 1 ? '' : 's'}`
  return [...named, motors].join(', ')
}

/**
 * `findings` as a few lines rather than one each: those that say the same thing gathered on one line, what they are
 * about said together, the largest groups first, and past a few lines how many more there are.
 */
export function summarize(findings: Gathered[]): string[] {
  const groups = new Map<string, Gathered[]>()
  for (const finding of findings) groups.set(finding.detail, [...(groups.get(finding.detail) ?? []), finding])
  const lines = [...groups]
    .sort(([, a], [, b]) => b.length - a.length)
    .map(([detail, gathered]) => `${nameTogether(gathered)}: ${detail}`)
  if (lines.length <= SUMMARY_LINES) return lines
  const rest = lines.length - (SUMMARY_LINES - 1)
  return [...lines.slice(0, SUMMARY_LINES - 1), `and ${rest} more`]
}
