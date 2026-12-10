import type { Course, Pending, Run, ScheduleAnswer, Source } from './api'

export function initialLessonIndex(course: Course) {
  const next = course.lessons.findIndex((lesson) => lesson.lesson_id === course.next_lesson_id)
  if (next >= 0) return next
  return Math.max(0, course.lessons.findIndex((lesson) => !course.completed.includes(lesson.lesson_id)))
}

type Mention = { start: number; end: number; query: string }

export function currentMention(text: string, cursor: number): Mention | null {
  const start = text.lastIndexOf('@', cursor - 1)
  if (start < 0 || start >= cursor || (start > 0 && !/\s/u.test(text[start - 1]))) return null
  const query = text.slice(start + 1, cursor)
  if (/[@\n]/u.test(query) || query.length > 60) return null
  return { start, end: cursor, query }
}

export function selectMention(text: string, mention: Pick<Mention, 'start' | 'end'>) {
  const before = text.slice(0, mention.start)
  const after = text.slice(mention.end)
  return before + (before.endsWith(' ') && after.startsWith(' ') ? after.slice(1) : after)
}

function youtubeDestination(rawUrl: string) {
  try {
    const url = new URL(rawUrl)
    if (url.protocol !== 'https:' || url.username || url.password || url.port) return
    const host = url.hostname
    if (host === 'youtu.be') return { url, id: url.pathname.slice(1) }
    if (['youtube.com', 'www.youtube.com', 'm.youtube.com'].includes(host) && url.pathname === '/watch') {
      return { url, id: url.searchParams.get('v') }
    }
  } catch {
    return
  }
}

export function approvedSources(sources: Source[]) {
  return sources.filter((source) => (
    source.safety?.verdict === 'ALLOW' && source.safety.policy_version &&
    /^[A-Za-z0-9_-]{11}$/.test(source.video_id) && youtubeDestination(source.url)?.id === source.video_id &&
    Number.isFinite(source.start) && Number.isFinite(source.end) && source.start >= 0 && source.end > source.start
  ))
}

export function sourceForLink(href: string, sources: Source[]) {
  if (href.startsWith('source:')) return sources.find(({ id }) => id === href.slice('source:'.length))
  const destination = youtubeDestination(href)
  if (!destination) return
  const time = destination.url.searchParams.get('t') ?? destination.url.searchParams.get('start')
  return sources.find((source) =>
    source.video_id === destination.id && (time === null || Number(time.replace(/s$/, '')) === Math.floor(source.start)),
  )
}

export function youtubeWatchUrl(source: Source) {
  const url = new URL('https://www.youtube.com/watch')
  url.searchParams.set('v', source.video_id)
  url.searchParams.set('t', String(Math.floor(source.start)))
  return url.href
}

export function formatTimestamp(seconds: number) {
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor(seconds / 60) % 60
  return [hours ? String(hours) : '', String(minutes).padStart(2, '0'), String(Math.floor(seconds) % 60).padStart(2, '0')]
    .filter(Boolean).join(':')
}

export function requestPhase(run?: Pick<Run, 'status' | 'pending'>) {
  if (!run || run.status === 'working') return 'working'
  return run.pending ? 'waiting' : 'finished'
}

export function scheduleAnswer(
  { date_only, time_zone }: Pick<Pending, 'date_only' | 'time_zone'>, date: string, time: string,
): ScheduleAnswer {
  return date_only ? { start_date: date } : { start_date: date, start_time: time, time_zone }
}
