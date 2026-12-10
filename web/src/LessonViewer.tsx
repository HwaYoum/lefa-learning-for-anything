import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { ArrowLeft, ArrowUpRight, Check, CirclePlay, Film } from 'lucide-react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { api } from './api'
import type { Course, Lesson, Source } from './api'
import { LessonMeta } from './Home'
import { approvedSources, formatTimestamp, sourceForLink, youtubeWatchUrl } from './learning'

type YouTubePlayer = { destroy: () => void }
type YouTubeApi = {
  Player: new (iframe: HTMLIFrameElement, options: {
    events: { onReady: () => void; onError: () => void }
  }) => YouTubePlayer
}

declare global {
  interface Window {
    YT?: YouTubeApi
    onYouTubeIframeAPIReady?: () => void
  }
}

let youtubeApi: Promise<YouTubeApi> | undefined

function loadYouTubeApi() {
  if (window.YT?.Player) return Promise.resolve(window.YT)
  youtubeApi ??= new Promise<YouTubeApi>((resolve, reject) => {
    const script = document.createElement('script')
    const previous = window.onYouTubeIframeAPIReady
    const failed = () => {
      window.onYouTubeIframeAPIReady = previous
      window.clearTimeout(timeout)
      script.remove()
      youtubeApi = undefined
      reject(new Error('YouTube player unavailable'))
    }
    const timeout = window.setTimeout(failed, 8_000)
    window.onYouTubeIframeAPIReady = () => {
      window.onYouTubeIframeAPIReady = previous
      window.clearTimeout(timeout)
      previous?.()
      if (window.YT?.Player) resolve(window.YT)
      else failed()
    }
    script.src = 'https://www.youtube.com/iframe_api'
    script.addEventListener('error', failed, { once: true })
    document.head.append(script)
  })
  return youtubeApi
}

function VideoPlayer({ source, play, selection }: { source: Source; play: boolean; selection: number }) {
  const target = useRef<HTMLDivElement>(null)
  const [unavailable, setUnavailable] = useState(false)

  useEffect(() => {
    const host = target.current
    if (!host) return
    setUnavailable(false)
    let active = true
    let player: YouTubePlayer | undefined
    const iframe = document.createElement('iframe')
    const fail = () => { if (active) setUnavailable(true) }
    const timeout = window.setTimeout(fail, 10_000)
    const embed = new URL('https://www.youtube-nocookie.com/embed/' + source.video_id)
    embed.search = new URLSearchParams({
      enablejsapi: '1',
      origin: window.location.origin,
      start: String(Math.floor(source.start)),
      end: String(Math.ceil(source.end)),
      autoplay: play ? '1' : '0',
      playsinline: '1',
    }).toString()
    iframe.title = source.title
    iframe.allow = 'autoplay; encrypted-media; picture-in-picture; fullscreen'
    iframe.allowFullscreen = true
    iframe.referrerPolicy = 'strict-origin-when-cross-origin'
    iframe.addEventListener('error', fail, { once: true })
    iframe.src = embed.href
    host.replaceChildren(iframe)
    void loadYouTubeApi().then((youtube) => {
      if (!active) return
      player = new youtube.Player(iframe, { events: {
        onReady: () => { window.clearTimeout(timeout); if (active) setUnavailable(false) },
        onError: () => { window.clearTimeout(timeout); fail() },
      } })
    }).catch(fail)

    return () => {
      active = false
      window.clearTimeout(timeout)
      player?.destroy()
      host.replaceChildren()
    }
  }, [source.video_id, source.start, source.end, source.title, play, selection])

  return (
    <>
      <div className="video-frame">
        <div ref={target} className="video-host" hidden={unavailable} />
        {unavailable && <div className="video-placeholder" role="status">
          <Film size={30} />
          <strong>여기에서 영상을 재생할 수 없어요.</strong>
          <span>아래 링크에서 원본 영상을 열 수 있어요.</span>
        </div>}
      </div>
      <div className="video-caption">
        <span>{source.title}</span>
        <a href={youtubeWatchUrl(source)} target="_blank" rel="noreferrer">YouTube에서 보기 <ArrowUpRight size={15} /></a>
      </div>
    </>
  )
}

export function LessonMarkdown({ markdown, sources = [], onSeek }: {
  markdown: string
  sources?: Source[]
  onSeek?: (id: string) => void
}) {
  return (
    <div className="markdown">
      <Markdown
        skipHtml
        remarkPlugins={[remarkGfm]}
        urlTransform={(url, key) => key === 'href' && onSeek && sourceForLink(url, sources) ? url : ''}
        components={{
          h1: ({ children }) => <h3>{children}</h3>,
          h2: ({ children }) => <h3>{children}</h3>,
          a: ({ href, children }) => {
            const source = href ? sourceForLink(href, sources) : undefined
            return source && onSeek ? (
              <button className="inline-timestamp" type="button" onClick={() => onSeek(source.id)}>{children}</button>
            ) : <>{children}</>
          },
          img: ({ alt }) => <>{alt}</>,
        }}
      >{markdown}</Markdown>
    </div>
  )
}

function LessonContent({ lesson }: { lesson: Lesson }) {
  const sources = approvedSources(lesson.sources)
  const [selection, setSelection] = useState<{ id: string; count: number }>()
  const active = sources.find(({ id }) => id === selection?.id) ?? sources[0]
  const choose = (id: string) => setSelection((previous) => ({ id, count: (previous?.count ?? 0) + 1 }))

  return (
    <div className="classroom">
      <section className="classroom-video" aria-labelledby="video-title">
        <h2 id="video-title"><CirclePlay size={19} /> 수업 영상</h2>
        {active ? (
          <VideoPlayer source={active} play={Boolean(selection)} selection={selection?.count ?? 0} />
        ) : (
          <div className="video-frame">
            <div className="video-placeholder"><Film size={30} /><strong>연결된 수업 영상이 없어요.</strong><span>학습 자료를 읽으면서 수업을 이어가요.</span></div>
          </div>
        )}
      </section>
      <article className="classroom-notes" aria-labelledby="notes-title">
        <h2 id="notes-title">학습 자료</h2>
        {sources.length > 0 && <div className="timestamp-list" aria-label="영상 구간">
          {sources.map((source) => (
            <button
              key={source.id} type="button" className="timestamp-button" aria-pressed={active?.id === source.id}
              aria-label={`${source.title}, ${formatTimestamp(source.start)} 영상 구간 재생`}
              onClick={() => choose(source.id)}
            ><CirclePlay size={16} /><span>{formatTimestamp(source.start)}</span><span>{source.title}</span></button>
          ))}
        </div>}
        {lesson.markdown ? <LessonMarkdown markdown={lesson.markdown} sources={sources} onSeek={choose} /> :
          <p className="muted">아직 작성된 학습 자료가 없어요.</p>}
      </article>
    </div>
  )
}

export function LessonViewer({ course, lesson, loading, onBack, onComplete }: {
  course: Course
  lesson?: Lesson
  loading: ReactNode
  onBack: () => void
  onComplete: (updated: Course) => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const done = lesson && course.completed.includes(lesson.lesson_id)

  async function complete() {
    if (!lesson || busy) return
    setBusy(true)
    setError('')
    try {
      onComplete(await api.complete(course.course_id, lesson.lesson_id))
    } catch {
      setError('완료를 저장하지 못했어요. 다시 시도해 주세요.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <button className="breadcrumb" onClick={onBack}><ArrowLeft size={18} /> {course.title}</button>
      {lesson ? (
        <>
          <header className="lesson-heading">
            <div><LessonMeta lesson={lesson} /><h1 className="page-title">{lesson.title}</h1></div>
            {done ? <span className="completion-badge"><Check size={17} /> 학습 완료</span> : (
              <button className="primary-button" disabled={busy} onClick={() => void complete()}><Check size={19} /> {busy ? '저장 중…' : '학습 완료'}</button>
            )}
          </header>
          {error && <p className="form-error" role="alert">{error}</p>}
          <LessonContent lesson={lesson} />
        </>
      ) : loading}
    </>
  )
}
