import { useState } from 'react'
import { ArrowDownRight, ArrowRight, BookOpen, Check, ChevronLeft, ChevronRight, Clock3, Sparkles } from 'lucide-react'
import type { Course, LessonCard } from './api'
import { Dudu } from './Dudu'
import { initialLessonIndex } from './learning'

const greetings = {
  empty: ['무엇을 배워 보고 싶나요?', '두두에게 배우고 싶은 걸 이야기해 주세요. 함께 첫 걸음을 준비해요.'],
  first: ['오늘부터 함께 배워요!', '첫 회차를 열고 차근차근 시작해 봐요.'],
  resume: ['다시 만나서 반가워요!', '지난번에 멈춘 곳에서 한 걸음 더 나아가 볼까요?'],
  complete: ['과정을 모두 마쳤어요!', '지금까지 잘해 왔어요. 다시 보고 싶은 회차를 골라 복습해요.'],
}

export function LessonMeta({ lesson }: { lesson: LessonCard }) {
  return (
    <span className="lesson-meta">
      {lesson.week != null && <span>{lesson.week}주차</span>}
      <span>{lesson.position}회차</span>
      {lesson.estimated_minutes != null && <span><Clock3 size={14} /> 약 {lesson.estimated_minutes}분</span>}
      {lesson.recommended_date && <time dateTime={lesson.recommended_date}>{lesson.recommended_date}</time>}
    </span>
  )
}

function Greeting({ kind }: { kind: keyof typeof greetings }) {
  const [title, copy] = greetings[kind]
  return (
    <section className="greeting" aria-label="두두의 인사">
      <div className="greeting-copy">
        <span className="greeting-name"><Sparkles size={15} /> 두두</span>
        <h2>{title}</h2>
        <p>{copy}</p>
      </div>
      <div className="greeting-illustration" aria-hidden="true"><Dudu /><span className="greeting-star greeting-star--large">✦</span><span className="greeting-star greeting-star--small">✧</span></div>
    </section>
  )
}

export function EmptyHome({ onRequest }: { onRequest: () => void }) {
  return (
    <>
      <h1 className="page-title">학습 홈</h1>
      <Greeting kind="empty" />
      <section className="empty-home">
        <span className="empty-icon"><BookOpen aria-hidden="true" size={27} /></span>
        <h2>첫 프로젝트를 만들어 볼까요?</h2>
        <p>배우고 싶은 주제와 쓸 수 있는 시간을 두두에게 알려 주세요.</p>
        <button className="primary-button" aria-haspopup="dialog" onClick={onRequest}><Sparkles size={17} /> 두두에게 요청하기</button>
      </section>
    </>
  )
}

export function Home({ course, onLesson }: { course: Course; onLesson: (id: string) => void }) {
  const [index, setIndex] = useState(() => initialLessonIndex(course))
  const count = course.lessons.length
  const completed = new Set(course.completed)
  const completedCount = course.lessons.filter((lesson) => completed.has(lesson.lesson_id)).length
  const allDone = count > 0 && completedCount === count
  const nextId = allDone ? undefined : course.next_lesson_id ?? course.lessons.find((lesson) => !completed.has(lesson.lesson_id))?.lesson_id
  const move = (direction: number) => setIndex((current) => Math.max(0, Math.min(count - 1, current + direction)))

  return (
    <>
      <header className="course-heading">
        <div>
          <h1 className="page-title">{course.title}</h1>
          <p className="course-info">{[course.duration_weeks != null ? `${course.duration_weeks}주 과정` : '', `총 ${count}회차`].filter(Boolean).join(' · ')}</p>
        </div>
        {count > 0 && <div className="course-progress">
          <span>학습 진도 <strong>{completedCount}/{count}회차</strong></span>
          <progress value={completedCount} max={count} aria-label="학습 진도" />
        </div>}
      </header>
      <Greeting kind={allDone ? 'complete' : completedCount > 0 ? 'resume' : 'first'} />
      <section
        className="lessons-section" aria-label="회차 목록" aria-roledescription="캐러셀"
        onKeyDown={(event) => {
          if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
            event.preventDefault()
            move(event.key === 'ArrowLeft' ? -1 : 1)
          }
        }}
      >
        <div className="section-heading">
          <h2>학습 회차</h2>
          {count > 0 && <div className="carousel-controls">
            <span className="carousel-position" aria-live="polite">{index + 1} / {count}</span>
            <button className="icon-button" type="button" onClick={() => move(-1)} disabled={index === 0} aria-label="이전 회차 카드"><ChevronLeft size={20} /></button>
            <button className="icon-button" type="button" onClick={() => move(1)} disabled={index >= count - 1} aria-label="다음 회차 카드"><ChevronRight size={20} /></button>
          </div>}
        </div>
        {count === 0 ? <p className="muted">아직 준비된 회차가 없어요.</p> : (
          <div className="lesson-carousel">
            {course.lessons.slice(index, index + 3).map((lesson) => {
              const done = completed.has(lesson.lesson_id)
              const next = lesson.lesson_id === nextId
              return (
                <article className={next ? 'lesson-card lesson-card--next' : 'lesson-card'} key={lesson.lesson_id}>
                  <div className="lesson-card-top">
                    <span className="lesson-icon"><BookOpen size={21} aria-hidden="true" /></span>
                    <span className={next || done ? 'lesson-status lesson-status--active' : 'lesson-status'}>
                      {done && <Check size={14} />} {done ? '완료' : next ? '이어서 볼 회차' : '학습 전'}
                    </span>
                  </div>
                  <LessonMeta lesson={lesson} />
                  <h3>{lesson.title}</h3>
                  {lesson.summary && <p>{lesson.summary}</p>}
                  <button className={next ? 'lesson-link lesson-link--next' : 'lesson-link'} onClick={() => onLesson(lesson.lesson_id)} aria-label={`${lesson.title} ${done ? '복습하기' : '회차 열기'}`}>
                    {done ? '복습하기' : next ? '학습 시작' : '회차 열기'} {next ? <ArrowRight size={17} /> : <ArrowDownRight size={17} />}
                  </button>
                </article>
              )
            })}
          </div>
        )}
      </section>
    </>
  )
}
