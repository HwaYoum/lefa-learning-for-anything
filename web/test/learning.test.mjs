import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  initialLessonIndex, currentMention, selectMention,
  approvedSources, sourceForLink, formatTimestamp, requestPhase, scheduleAnswer,
} from '../src/learning.ts'

const lessons = [{ lesson_id: 'first' }, { lesson_id: 'second' }, { lesson_id: 'third' }]

test('opens the first unfinished lesson at the server-selected position', () => {
  assert.equal(initialLessonIndex({ lessons, next_lesson_id: 'third', completed: ['first'] }), 2)
  assert.equal(initialLessonIndex({ lessons, next_lesson_id: null, completed: ['first'] }), 1)
  assert.equal(initialLessonIndex({ lessons, next_lesson_id: null, completed: ['first', 'second', 'third'] }), 0)
})

test('only an @ at the start of a word opens a project lookup', () => {
  assert.equal(currentMention('email a@post', 12), null)
  assert.deepEqual(currentMention('다음 @피아노', 7), { start: 3, end: 7, query: '피아노' })
  assert.equal(selectMention('다음 @피아노 템포를 낮춰 줘', { start: 3, end: 7 }), '다음 템포를 낮춰 줘')
})

const source = {
  id: 'intro', title: '첫 영상', video_id: 'abcdefghijk', start: 192, end: 206,
  url: 'https://www.youtube.com/watch?v=abcdefghijk',
  safety: { verdict: 'ALLOW', policy_version: '1' },
}

test('only valid, approved YouTube segments can reach the video player', () => {
  assert.deepEqual(approvedSources([
    source,
    { ...source, id: 'blocked', safety: { ...source.safety, verdict: 'BLOCK' } },
    { ...source, id: 'unversioned', safety: { verdict: 'ALLOW' } },
    { ...source, id: 'wrong-video', url: 'https://youtu.be/abcdefghij0' },
    { ...source, id: 'outside', url: 'https://example.test/watch?v=abcdefghijk' },
    { ...source, id: 'empty', end: 192 },
  ]).map((segment) => segment.id), ['intro'])
})

test('only a verified citation resolves a timestamp or a YouTube destination', () => {
  assert.equal(sourceForLink('source:intro', [source]), source)
  assert.equal(sourceForLink('source:removed', [source]), undefined)
  assert.equal(sourceForLink('https://youtu.be/abcdefghijk?t=192', [source]), source)
  assert.equal(sourceForLink('https://youtu.be/abcdefghijk?t=999', [source]), undefined)
  assert.equal(formatTimestamp(192), '03:12')
  assert.equal(formatTimestamp(3_661), '1:01:01')
})

test('recovers working and waiting run states after a reload', () => {
  assert.equal(requestPhase(undefined), 'working')
  assert.equal(requestPhase({ status: 'working', pending: null }), 'working')
  assert.equal(requestPhase({ status: 'waiting', pending: { stage: 'clarify' } }), 'waiting')
  assert.equal(requestPhase({ status: 'saved', pending: null }), 'finished')
})

test('only sends a date for a recommended schedule and includes a local time for Calendar', () => {
  assert.deepEqual(scheduleAnswer({ date_only: true }, '2027-01-10', '19:00'), {
    start_date: '2027-01-10',
  })
  assert.deepEqual(scheduleAnswer({ date_only: false, time_zone: 'Asia/Seoul' }, '2027-01-10', '19:00'), {
    start_date: '2027-01-10', start_time: '19:00', time_zone: 'Asia/Seoul',
  })
})
