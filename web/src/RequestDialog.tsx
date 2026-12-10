import { useEffect, useRef, useState } from 'react'
import { ArrowRight, Check, ChevronRight, Folder, LoaderCircle, Send, Sparkles, X } from 'lucide-react'
import { api, ApiError } from './api'
import type { CourseItem, Pending, Run } from './api'
import { Dudu } from './Dudu'
import { LessonMeta } from './Home'
import { LessonMarkdown } from './LessonViewer'
import { currentMention, requestPhase, scheduleAnswer, selectMention } from './learning'

const storageKey = 'lefa.dudu-request'
const emptyDraft = { text: '', answer: '', day: '', time: '19:00' }

type Draft = typeof emptyDraft & { projectId?: string; runId?: string }

function readDraft(): Draft {
  try {
    const value = JSON.parse(localStorage.getItem(storageKey) ?? 'null') as Partial<Draft> | null
    if (!value) return emptyDraft
    return {
      text: typeof value.text === 'string' ? value.text : '',
      answer: typeof value.answer === 'string' ? value.answer : '',
      day: typeof value.day === 'string' ? value.day : '',
      time: typeof value.time === 'string' ? value.time : emptyDraft.time,
      projectId: typeof value.projectId === 'string' ? value.projectId : undefined,
      runId: typeof value.runId === 'string' ? value.runId : undefined,
    }
  } catch {
    return emptyDraft
  }
}

const stages = {
  clarify: '조금 더 알려 주세요',
  curriculum: '이 커리큘럼으로 진행할까요?',
  content: '이 학습 자료를 저장할까요?',
  revision: '이 변경 내용을 적용할까요?',
}

const outcomes: Record<string, string> = {
  saved: '프로젝트를 저장했어요.',
  rejected: '요청을 마쳤어요.',
  blocked: '요청을 진행할 수 없어요.',
  insufficient_evidence: '수업에 필요한 근거가 부족해요.',
  conflict: '요청 중에 프로젝트가 바뀌었어요.',
  expired: '이전에 진행한 요청을 찾을 수 없어요.',
}

function Preview({ pending }: { pending: Pending }) {
  const lessons = pending.lessons ?? pending.changes ?? []
  const goal = pending.goal
  return <>
    {pending.question && <p className="pending-question">{pending.question}</p>}
    {goal && <div className="pending-question">
      <strong>{goal.title}</strong>
      <p>{[goal.level, `${goal.days}일`, `${goal.lesson_count ?? lessons.length}회차`].filter(Boolean).join(' · ')}</p>
      {goal.topics.length > 0 && <p>{goal.topics.join(' · ')}</p>}
    </div>}
    {pending.explanation && <p className="pending-question">{pending.explanation}</p>}
    {lessons.length > 0 && <ol className="preview-list">
      {lessons.map((lesson) => (
        <li key={lesson.lesson_id}>
          {lesson.markdown ? (
            <details>
              <summary><ChevronRight aria-hidden="true" size={16} /> <span>{lesson.title}</span><LessonMeta lesson={lesson} /></summary>
              <LessonMarkdown markdown={lesson.markdown} />
            </details>
          ) : (
            <>
              <div className="preview-lesson-title"><strong>{lesson.title}</strong><LessonMeta lesson={lesson} /></div>
              {lesson.objective && <p>{lesson.objective}</p>}
              {lesson.summary && lesson.summary !== lesson.objective && <p>{lesson.summary}</p>}
            </>
          )}
        </li>
      ))}
    </ol>}
    {Boolean(pending.events?.length) && <section className="calendar-preview" aria-labelledby="calendar-preview-title">
      <h4 id="calendar-preview-title">Google Calendar에 등록할 일정</h4>
      <ul>
        {pending.events?.map((event) => <li key={event.key}>
          <strong>{event.summary}</strong>
          <span>
            <time dateTime={event.start}>{event.start.replace('T', ' ').slice(0, 16)}</time>
            {' – '}
            <time dateTime={event.end}>{event.end.replace('T', ' ').slice(0, 16)}</time>
            {' · '}{event.time_zone}
          </span>
        </li>)}
      </ul>
    </section>}
  </>
}

export function RequestDialog({ open, courses, onClose, onSaved, onShowCourse }: {
  open: boolean
  courses: CourseItem[]
  onClose: () => void
  onSaved: () => void
  onShowCourse: (id: string) => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const composer = useRef<HTMLTextAreaElement>(null)
  const pendingHeading = useRef<HTMLHeadingElement>(null)
  const savedRun = useRef<string | undefined>(undefined)
  const pollController = useRef<AbortController | undefined>(undefined)
  const [draft, setDraft] = useState(readDraft)
  const [run, setRun] = useState<Run>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [pollError, setPollError] = useState('')
  const [cursor, setCursor] = useState<number>()
  const [choice, setChoice] = useState(0)
  const pending = run?.pending
  const pendingId = pending?.id
  const phase = requestPhase(run)

  useEffect(() => {
    try {
      localStorage.setItem(storageKey, JSON.stringify(draft))
    } catch {
      // Private browsing may disable persistent storage.
    }
  }, [draft])

  useEffect(() => {
    const element = dialog.current
    if (!element) return
    if (open && !element.open) {
      element.showModal()
      composer.current?.focus()
    }
    if (!open && element.open) {
      element.close()
      setCursor(undefined)
      setError('')
      setPollError('')
    }
  }, [open])

  useEffect(() => {
    if (open && pendingId) pendingHeading.current?.focus()
  }, [open, pendingId])

  useEffect(() => {
    if (!open || !draft.runId || busy) return
    const id = draft.runId
    const controller = new AbortController()
    pollController.current = controller
    let timeout: number | undefined

    async function refresh() {
      try {
        const data = await api.run(id, controller.signal)
        if (controller.signal.aborted) return
        setRun(data)
        setPollError('')
        if (requestPhase(data) === 'working') timeout = window.setTimeout(refresh, 1200)
      } catch (failure) {
        if (controller.signal.aborted) return
        if (failure instanceof ApiError && failure.status === 404) {
          setRun({ run_id: id, status: 'expired', pending: null })
          setPollError('')
        } else {
          setPollError('요청 상태를 다시 확인하고 있어요.')
          timeout = window.setTimeout(refresh, 3000)
        }
      }
    }

    void refresh()
    return () => {
      controller.abort()
      window.clearTimeout(timeout)
    }
  }, [open, draft.runId, busy])

  useEffect(() => {
    if (run?.status === 'saved' && savedRun.current !== run.run_id) {
      savedRun.current = run.run_id
      onSaved()
    }
  }, [run, onSaved])

  const update = (changes: Partial<Draft>) => setDraft((previous) => ({ ...previous, ...changes }))
  const mention = cursor == null ? null : currentMention(draft.text, cursor)
  const project = courses.find((course) => course.course_id === draft.projectId)
  const matches = mention ? courses.filter(({ title }) => title.toLocaleLowerCase().includes(mention.query.trim().toLocaleLowerCase())) : []
  const activeChoice = Math.min(choice, matches.length - 1)

  useEffect(() => {
    if (activeChoice >= 0) {
      document.getElementById(`project-result-${activeChoice}`)?.scrollIntoView({ block: 'nearest' })
    }
  }, [activeChoice])

  function chooseProject(course: CourseItem) {
    if (!mention) return
    const index = mention.start
    update({ text: selectMention(draft.text, mention), projectId: course.course_id })
    setCursor(undefined)
    composer.current?.focus()
    requestAnimationFrame(() => composer.current?.setSelectionRange(index, index))
  }

  function startNew() {
    pollController.current?.abort()
    setRun(undefined)
    setDraft(emptyDraft)
    setPollError('')
    setError('')
    requestAnimationFrame(() => composer.current?.focus())
  }

  async function start() {
    const text = draft.text.trim()
    if (!text || busy) return
    setBusy(true)
    setError('')
    setCursor(undefined)
    try {
      const data = await api.startRun(text, draft.projectId)
      setRun(data)
      update({ runId: data.run_id })
    } catch (failure) {
      setError(failure instanceof ApiError ? failure.message : '요청을 시작하지 못했어요. 다시 시도해 주세요.')
    } finally {
      setBusy(false)
    }
  }

  async function respond(answer: Parameters<typeof api.respond>[2]) {
    if (!draft.runId || !pending || busy) return
    const id = draft.runId
    pollController.current?.abort()
    setBusy(true)
    setError('')
    try {
      setRun(await api.respond(id, pending.id, answer))
      update({ answer: '', day: '', time: emptyDraft.time })
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 409) {
        setRun(undefined)
      }
      setError(failure instanceof ApiError ? failure.message : '응답을 보내지 못했어요. 다시 시도해 주세요.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <dialog
      className="request-dialog" aria-labelledby="request-title" ref={dialog}
      onCancel={(event) => { event.preventDefault(); onClose() }}
      onClick={(event) => {
        if (event.target !== event.currentTarget) return
        const rect = event.currentTarget.getBoundingClientRect()
        if (event.clientX < rect.left || event.clientY < rect.top || event.clientX > rect.right || event.clientY > rect.bottom) onClose()
      }}
    >
      <header className="dialog-header">
        <div className="dialog-avatar"><Dudu compact /></div>
        <div><h2 id="request-title">두두에게 요청하기</h2><p>함께 배우고 싶은 것을 이야기해요.</p></div>
        <button className="icon-button dialog-close" type="button" onClick={onClose} aria-label="두두 요청 닫기"><X size={20} /></button>
      </header>
      <div className="dialog-body">
        {!draft.runId ? (
          <form onSubmit={(event) => { event.preventDefault(); void start() }}>
            <div className="request-composer">
              {draft.projectId && <div className="project-chip">
                <Folder size={16} /> @{project?.title ?? draft.projectId}
                <button type="button" aria-label="프로젝트 선택 해제" onClick={() => { update({ projectId: undefined }); composer.current?.focus() }}><X size={15} /></button>
              </div>}
              <textarea
                ref={composer} value={draft.text} rows={4} placeholder="예: 4주 동안 SQL을 배우고 싶어" aria-label="두두에게 보낼 요청"
                maxLength={4000} readOnly={busy}
                aria-autocomplete="list" aria-controls={mention && matches.length > 0 ? 'project-results' : undefined}
                aria-activedescendant={mention && activeChoice >= 0 ? `project-result-${activeChoice}` : undefined}
                onChange={(event) => { update({ text: event.target.value }); setCursor(event.target.selectionStart); setChoice(0) }}
                onSelect={(event) => setCursor(event.currentTarget.selectionStart)}
                onKeyDown={(event) => {
                  if (!mention || event.nativeEvent.isComposing || event.keyCode === 229) return
                  if (event.key === 'Escape') {
                    event.preventDefault()
                    setCursor(undefined)
                  } else if (matches.length > 0 && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
                    event.preventDefault()
                    setChoice((activeChoice + (event.key === 'ArrowDown' ? 1 : matches.length - 1)) % matches.length)
                  } else if (event.key === 'Enter' && activeChoice >= 0) {
                    event.preventDefault()
                    chooseProject(matches[activeChoice])
                  }
                }}
              />
              {mention && (
                <div className="project-suggestions">
                  {matches.length > 0 ? <ul id="project-results" role="listbox" aria-label="프로젝트 검색 결과">
                    {matches.map((course, index) => (
                      <li key={course.course_id} role="presentation">
                        <button type="button" tabIndex={-1} role="option" id={`project-result-${index}`} aria-selected={index === activeChoice}
                          onMouseDown={(event) => event.preventDefault()} onClick={() => chooseProject(course)}>
                          <Folder size={17} /> {course.title}
                        </button>
                      </li>
                    ))}
                  </ul> : <span role="status">일치하는 프로젝트가 없어요.</span>}
                </div>
              )}
            </div>
            <div className="dialog-actions">
              <span className="request-hint"><kbd>@</kbd> 기존 프로젝트 선택</span>
              <button className="primary-button" type="submit" disabled={busy || !draft.text.trim()}><Send size={16} /> {busy ? '보내는 중…' : '요청 보내기'}</button>
            </div>
          </form>
        ) : (
          <>
            <p className="submitted-request">{project && <strong>@{project.title} </strong>}{draft.text}</p>
            {phase === 'working' && <div className="run-working" role="status"><LoaderCircle className="spinner" size={22} /><strong>두두가 요청을 살펴보고 있어요.</strong></div>}
            {pending && phase === 'waiting' && <section className="run-pending">
              <h3 ref={pendingHeading} tabIndex={-1}>
                {pending.stage === 'schedule' ? (pending.date_only ? '권장 수강 시작일' : 'Google Calendar 일정') : stages[pending.stage]}
              </h3>
              <Preview pending={pending} />
              {pending.stage === 'clarify' ? (
                <form onSubmit={(event) => { event.preventDefault(); if (draft.answer.trim()) void respond(draft.answer.trim()) }}>
                  <textarea aria-label="두두의 질문에 답하기" rows={3} maxLength={1000} placeholder="답변을 입력해 주세요" value={draft.answer} onChange={(event) => update({ answer: event.target.value })} />
                  <div className="dialog-actions dialog-actions--end">
                    <button className="primary-button" disabled={busy || !draft.answer.trim()} type="submit"><Send size={16} /> 답변 보내기</button>
                  </div>
                </form>
              ) : pending.stage === 'schedule' ? (
                <form onSubmit={(event) => {
                  event.preventDefault()
                  void respond(scheduleAnswer(pending, draft.day, draft.time))
                }}>
                  <div className="schedule-fields">
                    <label>시작일<input type="date" required value={draft.day} onChange={(event) => update({ day: event.target.value })} /></label>
                    {!pending.date_only && <label>시작 시간{pending.time_zone && ` (${pending.time_zone})`}<input type="time" required value={draft.time} onChange={(event) => update({ time: event.target.value })} /></label>}
                  </div>
                  <div className="dialog-actions dialog-actions--end">
                    <button className="secondary-button" type="button" disabled={busy} onClick={() => void respond(false)}>요청 취소</button>
                    <button className="primary-button" type="submit" disabled={busy}><Check size={17} /> 일정 적용</button>
                  </div>
                </form>
              ) : (
                <div className="dialog-actions dialog-actions--end">
                  <button className="secondary-button" type="button" disabled={busy} onClick={() => void respond(false)}>거절</button>
                  <button className="primary-button" type="button" disabled={busy} onClick={() => void respond(true)}>
                    <Check size={17} /> {pending.events?.length ? '승인하고 Calendar에 등록' : '승인'}
                  </button>
                </div>
              )}
            </section>}
            {phase === 'finished' && run && <section className="run-finished" aria-live="polite">
              <h3>{outcomes[run.status] ?? '요청이 끝났어요.'}</h3>
              {run.explanation && <p>{run.explanation}</p>}
              <div className="dialog-actions dialog-actions--end">
                <button className="secondary-button" type="button" onClick={startNew}><Sparkles size={16} /> 새 요청</button>
                {run.status === 'saved' && run.course_id && <button className="primary-button" type="button" onClick={() => onShowCourse(run.course_id!)}>프로젝트 열기 <ArrowRight size={17} /></button>}
              </div>
            </section>}
          </>
        )}
        {error && <p className="form-error" role="alert">{error}</p>}
        {pollError && <p className="form-error" role="status">{pollError}</p>}
      </div>
    </dialog>
  )
}
