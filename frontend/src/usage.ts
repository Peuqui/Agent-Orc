// How worth noticing a usage is: an account limit from its own shares on (time for a pause); a
// context from a share on that it is filling up, and critical once its handover is due (shortly
// before Claude Code compacts it, see handover.py).
const QUOTA_WARN_PERCENT = 50
const QUOTA_CRITICAL_PERCENT = 70
const CONTEXT_WARN_PERCENT = 60

export type UsageLevel = 'normal' | 'warn' | 'critical'

export function quotaLevel(percent: number): UsageLevel {
  if (percent >= QUOTA_CRITICAL_PERCENT) return 'critical'
  return percent >= QUOTA_WARN_PERCENT ? 'warn' : 'normal'
}

export function contextLevel(percent: number, handoverDue: boolean): UsageLevel {
  if (handoverDue) return 'critical'
  return percent >= CONTEXT_WARN_PERCENT ? 'warn' : 'normal'
}

const SECONDS_PER_HOUR = 3600
const HOURS_PER_DAY = 24
// The length of each account window Claude reports; it tells only when a window ends.
const QUOTA_WINDOW_SECONDS: Record<string, number> = {
  five_hour: 5 * SECONDS_PER_HOUR,
  seven_day: 7 * HOURS_PER_DAY * SECONDS_PER_HOUR,
}

/** How much of an account window's time is over, 0 to 100; undefined for a window of unknown
 * length. `resetsAt` and `now` in Unix seconds. */
export function elapsedPercent(window: string, resetsAt: number, now: number): number | undefined {
  const length = QUOTA_WINDOW_SECONDS[window]
  if (!length) return undefined
  return Math.min(100, Math.max(0, (1 - (resetsAt - now) / length) * 100))
}

/** A usage split at the time that is over: what keeps pace with the window and what is ahead of
 * it, i.e. used up faster than the limit lasts. */
export function paceSplit(percent: number, elapsed: number): { within: number; ahead: number } {
  const used = Math.min(100, percent)
  const within = Math.min(used, elapsed)
  return { within, ahead: used - within }
}

/** Colour classes for a usage level: bar (background), text and ring (SVG stroke). */
export function usageTone(level: UsageLevel): { bar: string; text: string; ring: string } {
  if (level === 'critical') {
    return { bar: 'bg-accent-500', text: 'text-accent-400', ring: 'stroke-accent-500' }
  }
  // Warning in the amber of the "working" badge.
  if (level === 'warn') {
    return { bar: 'bg-highlight-500', text: 'text-highlight-400', ring: 'stroke-highlight-300' }
  }
  // The context ring is coloured from the start, like Claude Code's.
  return { bar: 'bg-dim', text: 'text-dim', ring: 'stroke-ok-400' }
}
