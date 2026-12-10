export type CourseItem = {
  course_id: string
  title: string
  version: number
}

export type LessonCard = {
  lesson_id: string
  title: string
  summary?: string | null
  week?: number | null
  position: number
  estimated_minutes?: number | null
  recommended_date?: string | null
}

export type Course = CourseItem & {
  duration_weeks?: number | null
  lessons: LessonCard[]
  completed: string[]
  next_lesson_id?: string | null
}

export type Source = {
  id: string
  video_id: string
  title: string
  start: number
  end: number
  url: string
  safety?: { verdict?: string; policy_version?: string } | null
}

export type Lesson = LessonCard & {
  markdown: string
  sources: Source[]
}

export type PreviewLesson = LessonCard & { objective?: string; markdown?: string }
type Goal = {
  title: string
  level: string
  days: number
  lesson_count?: number | null
  topics: string[]
}

type CalendarEvent = {
  key: string
  summary: string
  start: string
  end: string
  time_zone: string
}

export type Pending = {
  id: string
  stage: 'clarify' | 'curriculum' | 'content' | 'revision' | 'schedule'
  question?: string
  goal?: Goal
  lessons?: PreviewLesson[]
  changes?: PreviewLesson[]
  events?: CalendarEvent[]
  explanation?: string
  date_only?: boolean
  time_zone?: string
}

export type Run = {
  run_id: string
  status: string
  pending: Pending | null
  explanation?: string | null
  course_id?: string | null
  course_version?: number | null
}

export type ScheduleAnswer = { start_date: string; start_time?: string; time_zone?: string }
type RunAnswer = string | boolean | ScheduleAnswer

export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message)
  }
}

async function request<T>(path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const response = await fetch('/api' + path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { Accept: 'application/json', ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
  })
  if (!response.ok) {
    const payload = await response.json().catch(() => null)
    const message = typeof payload?.detail === 'string' ? payload.detail : '잠시 후 다시 시도해 주세요.'
    throw new ApiError(response.status, message)
  }
  return response.json() as Promise<T>
}

const coursePath = (id: string) => '/courses/' + encodeURIComponent(id)
const lessonPath = (courseId: string, lessonId: string) => coursePath(courseId) + '/lessons/' + encodeURIComponent(lessonId)
const runPath = (id: string) => '/runs/' + encodeURIComponent(id)

export const api = {
  courses: (signal?: AbortSignal) => request<{ courses: CourseItem[] }>('/courses', undefined, signal),
  course: (id: string, signal?: AbortSignal) => request<Course>(coursePath(id), undefined, signal),
  lesson: (courseId: string, lessonId: string, signal?: AbortSignal) =>
    request<Lesson>(lessonPath(courseId, lessonId), undefined, signal),
  complete: (courseId: string, lessonId: string) => request<Course>(lessonPath(courseId, lessonId) + '/complete', {}),
  startRun: (text: string, courseId?: string) => request<Run>('/runs', { request: text, course_id: courseId }),
  run: (id: string, signal?: AbortSignal) => request<Run>(runPath(id), undefined, signal),
  respond: (id: string, interruptId: string, answer: RunAnswer) =>
    request<Run>(runPath(id) + '/respond', { interrupt_id: interruptId, answer }),
}
