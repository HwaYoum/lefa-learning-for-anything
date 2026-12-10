import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

const approval = { name: '승인', exact: true }
const goalHeading = '이 커리큘럼으로 진행할까요?'
const contentHeading = '이 학습 자료를 저장할까요?'

async function openRequest(page: Page) {
  await page.getByRole('complementary').getByRole('button', { name: '두두에게 요청하기' }).click()
  return page.getByRole('dialog', { name: '두두에게 요청하기' })
}

async function submit(page: Page) {
  const response = page.waitForResponse((res) => (
    new URL(res.url()).pathname === '/api/runs' && res.request().method() === 'POST'
  ))
  await page.getByRole('dialog').getByRole('button', { name: '요청 보내기' }).click()
  const started = await response
  expect(started.status()).toBe(202)
  return (await started.json()).run_id as string
}

async function chooseSqlProject(page: Page) {
  const dialog = page.getByRole('dialog')
  const textbox = dialog.getByRole('textbox', { name: '두두에게 보낼 요청' })
  await textbox.fill('@SQL')
  await expect(dialog.getByRole('option', { name: 'SQL 입문', exact: true })).toHaveAttribute('aria-selected', 'true')
  await textbox.press('Enter')
  await expect(dialog.getByRole('button', { name: '프로젝트 선택 해제' })).toBeVisible()
  return textbox
}

test('approves, resumes after refresh, studies, and revises only the remaining lesson', async ({ page, request }, info) => {
  // Simulate YouTube denying an embed. The application still uses the real course and run APIs.
  await page.route('https://www.youtube.com/iframe_api', async (route) => {
    await route.fulfill({
      contentType: 'application/javascript',
      body: `
        window.YT = { Player: class {
          constructor(iframe, options) {
            setTimeout(() => options.events.onError({ data: 101 }), 10);
          }
          destroy() {}
        }};
        window.onYouTubeIframeAPIReady();
      `,
    })
  })
  await page.route('https://www.youtube-nocookie.com/embed/**', (route) => route.fulfill({ body: '' }))
  await page.goto('/')
  await expect(page.getByRole('heading', { name: '첫 프로젝트를 만들어 볼까요?' })).toBeVisible()
  let dialog = await openRequest(page)
  const composer = dialog.getByRole('textbox', { name: '두두에게 보낼 요청' })
  await composer.fill('SQL을 2일 동안 배우고 싶어')
  await dialog.getByRole('button', { name: '두두 요청 닫기' }).click()
  dialog = await openRequest(page)
  await expect(composer).toHaveValue('SQL을 2일 동안 배우고 싶어')

  const requestStarted = Date.now()
  const runId = await submit(page)
  await expect(dialog.getByRole('heading', { name: goalHeading })).toBeVisible()
  const outlineMs = Date.now() - requestStarted
  expect((await (await request.get('/api/courses')).json()).courses).toHaveLength(0)
  const beforeApproval = await (await request.get(`/api/runs/${runId}`)).json()

  await page.reload()
  await expect(dialog.getByRole('heading', { name: goalHeading })).toBeVisible()
  const approvedAt = Date.now()
  await dialog.getByRole('button', approval).click()
  await expect(dialog.getByRole('heading', { name: contentHeading })).toBeVisible()
  const contentMs = Date.now() - approvedAt
  await dialog.locator('summary').first().click()
  await expect(dialog.getByRole('heading', { name: '실습', exact: true }).first()).toBeVisible()
  const accepted = await request.post(`/api/runs/${runId}/respond`, {
    data: { interrupt_id: beforeApproval.pending.id, answer: true },
  })
  expect(accepted.status()).toBe(409)
  await dialog.getByRole('button', approval).click()
  await expect(dialog.getByRole('heading', { name: '프로젝트를 저장했어요.' })).toBeVisible()
  const saved = await (await request.get(`/api/runs/${runId}`)).json()
  expect(saved.course_version).toBe(1)

  const homeOpened = Date.now()
  await dialog.getByRole('button', { name: '프로젝트 열기' }).click()
  const firstCard = page.getByRole('region', { name: '회차 목록' }).getByRole('article').first()
  await expect(firstCard.getByRole('heading', { name: 'SELECT 입문' })).toBeVisible()
  await expect(firstCard.getByText('이어서 볼 회차')).toBeVisible()
  await expect(firstCard.locator('time')).toHaveCount(0)
  const homeMs = Date.now() - homeOpened
  await page.screenshot({ path: info.outputPath('home.png'), animations: 'disabled' })
  const lessonOpened = Date.now()
  await firstCard.getByRole('button', { name: 'SELECT 입문 회차 열기' }).click()
  await expect(page.getByRole('heading', { name: '실습', exact: true })).toBeVisible()
  const lessonMs = Date.now() - lessonOpened
  await page.getByRole('button', { name: /00:30 영상 구간 재생/ }).click()
  await expect(page.locator('.video-host iframe')).toHaveAttribute('src', /[?&]start=30(?:&|$)/)
  await expect(page.getByText('여기에서 영상을 재생할 수 없어요.')).toBeVisible()
  await expect(page.getByRole('link', { name: 'YouTube에서 보기' })).toHaveAttribute('href', /watch\?v=SQLdemo0001&t=30/)
  await expect(page.getByRole('heading', { name: '실습', exact: true })).toBeVisible()
  const [video, notes] = await Promise.all([
    page.getByRole('region', { name: '수업 영상' }).boundingBox(),
    page.getByRole('article', { name: '학습 자료' }).boundingBox(),
  ])
  expect(video && notes && video.x < notes.x).toBe(true)
  await page.screenshot({ path: info.outputPath('lesson.png'), animations: 'disabled' })
  await page.getByRole('button', { name: '학습 완료', exact: true }).click()
  await expect(firstCard.getByRole('heading', { name: '그룹별 집계' })).toBeVisible()
  await expect(firstCard.getByText('이어서 볼 회차')).toBeVisible()
  await expect(page.getByText('1/2회차')).toBeVisible()

  dialog = await openRequest(page)
  await dialog.getByRole('button', { name: '새 요청' }).click()
  const revision = await chooseSqlProject(page)
  await revision.fill('다음 수업을 JOIN으로 바꿔줘')
  await submit(page)
  await expect(dialog.getByRole('heading', { name: '이 변경 내용을 적용할까요?' })).toBeVisible()
  await dialog.getByRole('button', approval).click()
  await expect(dialog.getByRole('heading', { name: '프로젝트를 저장했어요.' })).toBeVisible()
  await dialog.getByRole('button', { name: '프로젝트 열기' }).click()
  await expect(firstCard.getByRole('heading', { name: 'JOIN으로 표 연결' })).toBeVisible()
  expect((await (await request.get(`/api/courses/${saved.course_id}`)).json()).completed).toEqual(['lesson-1'])

  dialog = await openRequest(page)
  await dialog.getByRole('button', { name: '새 요청' }).click()
  const ungrounded = await chooseSqlProject(page)
  await ungrounded.fill('다음 회차를 수채화 물감의 배합으로 바꿔줘')
  await submit(page)
  await expect(dialog.getByRole('heading', { name: '수업에 필요한 근거가 부족해요.' })).toBeVisible()
  console.log('Lefa demo timings (ms)', { runId, outlineMs, contentMs, homeMs, lessonMs })
})

test('shows recommended dates only on the project that requested them', async ({ page, request }) => {
  await page.goto('/')
  const dialog = await openRequest(page)
  await dialog.getByRole('textbox', { name: '두두에게 보낼 요청' }).fill('SQL 과정에 권장 수강일도 붙여줘')
  const runId = await submit(page)
  await expect(dialog.getByLabel('시작일', { exact: true })).toBeVisible()
  await expect(dialog.getByLabel('시작 시간', { exact: true })).toHaveCount(0)
  await dialog.getByLabel('시작일', { exact: true }).fill('2032-01-02')
  await dialog.getByRole('button', { name: '일정 적용' }).click()
  await expect(dialog.getByRole('heading', { name: goalHeading })).toBeVisible()
  await expect(dialog.getByText('2032-01-02', { exact: true })).toBeVisible()
  await dialog.getByRole('button', approval).click()
  await expect(dialog.getByRole('heading', { name: contentHeading })).toBeVisible()
  const draft = await (await request.get(`/api/runs/${runId}`)).json()
  expect(draft.pending.events).toEqual([])
  await dialog.getByRole('button', approval).click()
  await dialog.getByRole('button', { name: '프로젝트 열기' }).click()
  const saved = await (await request.get(`/api/runs/${runId}`)).json()
  await expect(page).toHaveURL(new RegExp(`course=${saved.course_id}`))
  await expect(page.getByRole('main').getByText('2032-01-02', { exact: true })).toBeVisible()
  const plain = await (await request.post('/api/runs', { data: { request: 'SQL을 배우고 싶어' } })).json()
  const runStatus = async () => (await request.get(`/api/runs/${plain.run_id}`)).json()
  for (const stage of ['curriculum', 'content']) {
    await expect.poll(async () => (await runStatus()).pending?.stage).toBe(stage)
    const { pending } = await runStatus()
    const response = await request.post(`/api/runs/${plain.run_id}/respond`, {
      data: { interrupt_id: pending.id, answer: true },
    })
    expect(response.status()).toBe(202)
  }
  await expect.poll(async () => (await runStatus()).status).toBe('saved')
  const { course_id: plainId } = await runStatus()
  const { courses } = await (await request.get('/api/courses')).json()
  const plainIndex = courses.findIndex((course: { course_id: string }) => course.course_id === plainId)
  expect(plainIndex).toBeGreaterThanOrEqual(0)
  await page.reload()
  await page.getByRole('navigation', { name: '학습 공간' }).locator('.project-button').nth(plainIndex).click()
  await expect(page).toHaveURL(new RegExp(`course=${plainId}`))
  await expect(page.getByRole('region', { name: '회차 목록' }).getByRole('article')).toHaveCount(2)
  await expect(page.getByRole('main').locator('time')).toHaveCount(0)
  await page.setViewportSize({ width: 390, height: 844 })
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
})
