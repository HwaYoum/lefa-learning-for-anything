import { useCallback, useEffect, useState } from 'react'
import { BookOpen, Folder, House, Plus, Sparkles } from 'lucide-react'
import { api } from './api'
import type { Course, CourseItem, Lesson } from './api'
import { EmptyHome, Home } from './Home'
import { LessonViewer } from './LessonViewer'
import { RequestDialog } from './RequestDialog'

type Route = { courseId?: string; lessonId?: string }
type Load<T> = { data?: T; error?: string }
const requestOpenKey = 'lefa.dudu-open'

function readRoute(): Route {
  const search = new URLSearchParams(window.location.search)
  return { courseId: search.get('course') ?? undefined, lessonId: search.get('lesson') ?? undefined }
}

function useResource<T>(load: (signal: AbortSignal) => Promise<T>, active = true) {
  const [state, setState] = useState<Load<T>>({})
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setState({})
    if (active) {
      load(controller.signal).then(
        (data) => { if (!controller.signal.aborted) setState({ data }) },
        () => { if (!controller.signal.aborted) setState({ error: '정보를 불러오지 못했어요.' }) },
      )
    }
    return () => controller.abort()
  }, [active, attempt, load])
  return { ...state, retry: () => setAttempt((value) => value + 1), replace: (data: T) => setState({ data }) }
}

function Loading({ error, retry }: { error?: string; retry: () => void }) {
  return error ? (
    <div className="load-state" role="alert"><p>{error}</p><button className="secondary-button" onClick={retry}>다시 시도</button></div>
  ) : <p className="load-state" role="status">불러오는 중…</p>
}

function Sidebar({ courses, selected, lessonOpen, onProject, onRequest }: {
  courses: CourseItem[]
  selected?: string
  lessonOpen: boolean
  onProject: (courseId?: string) => void
  onRequest: () => void
}) {
  return (
    <aside className="sidebar">
      <button className="brand" onClick={() => onProject(selected)} aria-label="Lefa 학습 홈">
        <span className="brand-mark"><BookOpen aria-hidden="true" size={23} strokeWidth={2.3} /></span>Lefa
      </button>
      <button className="request-button" aria-haspopup="dialog" onClick={onRequest}><Sparkles size={19} aria-hidden="true" /> 두두에게 요청하기 <Plus size={16} aria-hidden="true" className="request-plus" /></button>
      <nav className="sidebar-nav" aria-label="학습 공간">
        <button className={!lessonOpen ? 'nav-home nav-home--active' : 'nav-home'} onClick={() => onProject(selected)}><House size={19} aria-hidden="true" /> 학습 홈</button>
        <h2>프로젝트</h2>
        {courses.map((course) => (
          <button key={course.course_id} className="project-button" aria-current={course.course_id === selected ? 'true' : undefined} onClick={() => onProject(course.course_id)}>
            <Folder aria-hidden="true" size={18} /><span>{course.title}</span>
          </button>
        ))}
      </nav>
    </aside>
  )
}

export function App() {
  const [route, setRoute] = useState(readRoute)
  const [dialogOpen, setDialogOpen] = useState(() => {
    try {
      return sessionStorage.getItem(requestOpenKey) === 'true'
    } catch {
      return false
    }
  })
  const courses = useResource(api.courses)
  const list = courses.data?.courses ?? []
  const selected = (list.some((course) => course.course_id === route.courseId) ? route.courseId : list[0]?.course_id)
  const lessonId = selected === route.courseId ? route.lessonId : undefined
  const loadCourse = useCallback((signal: AbortSignal) => api.course(selected!, signal), [selected])
  const loadLesson = useCallback((signal: AbortSignal) => api.lesson(selected!, lessonId!, signal), [selected, lessonId])
  const course = useResource<Course>(loadCourse, Boolean(selected))
  const lesson = useResource<Lesson>(loadLesson, Boolean(lessonId))
  const courseData = course.data?.course_id === selected ? course.data : undefined
  const lessonData = lesson.data?.lesson_id === lessonId ? lesson.data : undefined

  const navigate = useCallback((target: Route, replace = false) => {
    const updated = new URL(window.location.href)
    if (target.courseId) updated.searchParams.set('course', target.courseId)
    else updated.searchParams.delete('course')
    if (target.lessonId) updated.searchParams.set('lesson', target.lessonId)
    else updated.searchParams.delete('lesson')
    if (updated.href !== window.location.href) {
      window.history[replace ? 'replaceState' : 'pushState'](null, '', updated)
    }
    setRoute(target)
    window.scrollTo(0, 0)
  }, [])

  useEffect(() => {
    const restore = () => setRoute(readRoute())
    window.addEventListener('popstate', restore)
    return () => window.removeEventListener('popstate', restore)
  }, [])

  useEffect(() => {
    try {
      sessionStorage.setItem(requestOpenKey, String(dialogOpen))
    } catch {
      // The dialog is still usable when tab storage is unavailable.
    }
  }, [dialogOpen])

  function updateCourses() {
    void api.courses().then(courses.replace).catch(() => {})
    course.retry()
  }

  function showProject(id?: string) {
    navigate({ courseId: id })
  }

  function complete(updated: Course) {
    const current = readRoute()
    if (updated.course_id === (current.courseId ?? list[0]?.course_id)) {
      course.replace(updated)
      if (current.lessonId === lessonId) navigate({ courseId: updated.course_id }, true)
    }
  }

  return (
    <div className="app-layout">
      <a className="skip-link" href="#main-content">본문으로 이동</a>
      <Sidebar courses={list} selected={selected} lessonOpen={Boolean(lessonId)} onProject={showProject} onRequest={() => setDialogOpen(true)} />
      <main id="main-content" className={lessonId ? 'main-content main-content--lesson' : 'main-content'} tabIndex={-1}>
        {!courses.data ? <Loading error={courses.error} retry={courses.retry} /> :
          !selected ? <EmptyHome onRequest={() => setDialogOpen(true)} /> :
          !courseData ? <Loading error={course.error} retry={course.retry} /> :
          lessonId ? (
            <LessonViewer
              key={selected + ':' + lessonId} course={courseData} lesson={lessonData}
              onBack={() => showProject(selected)} onComplete={complete}
              loading={<Loading error={lesson.error} retry={lesson.retry} />}
            />
          ) : <Home course={courseData} key={courseData.course_id + ':' + courseData.version + ':' + courseData.completed.join('|')} onLesson={(id) => navigate({ courseId: selected, lessonId: id })} />}
      </main>
      <RequestDialog open={dialogOpen} courses={list} onClose={() => setDialogOpen(false)} onSaved={updateCourses} onShowCourse={(id) => { setDialogOpen(false); showProject(id) }} />
    </div>
  )
}
