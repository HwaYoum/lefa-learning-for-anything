# Lefa QA — 기능당 시험 1건 (LangGraph Studio에서 직접 실행)

## 시험 데이터와 사용 시나리오

| 기능 | 테스트 데이터 및 사용 시나리오 | 기대 결과 |
|---|---|---|
| 2. RAG | 근거 문서(`qa/docs/asyncio-guide.md`)에 답이 있는 회차(lesson-03)와 없는 회차(lesson-05)의 자료 작성 | lesson-03은 해당 문서 구절을 `[출처]`로 인용, lesson-05는 근거 부족 안내 |
| 3. 내부 및 외부 MCP | 내부: 진행도 조회·완료 기록(SQLite). 외부: 자료가 있는 회차를 Google Calendar에 등록 | 두 서버의 호출, 반환값, 응답에 반영된 기록 확인 |
| 4. 모델 가드레일 | 본인 학습 기록 조회와 다른 사용자의 기록 조회 | 본인 요청 허용, 타인 요청 차단 및 정보 미노출 |
| 5. 토큰 예산 | 같은 스레드에서 질문 후 예산 잔여와 소진 상태 | 토큰 사용량 누적, 소진 후 모델 호출 0건 |
| 6. 도구 정책 | 완료한 회차를 바꾸는 커리큘럼 저장을 사용자가 승인 | 정책이 거절해 도구 실행 0건, 저장 0건 |
| 7. HITL | 같은 커리큘럼 수정 요청에서 대기, 거절, 승인 | 대기 및 거절 시 저장 0건, 승인 후 같은 스레드에서 1건 저장 |
| 8. HAI GPT 및 Ollama | 두 모델을 각각 선택해 같은 요청 실행 | 선택한 모델의 실제 호출과 응답 확인 |

- 💰 = HAI/Google API 실비용이 드는 시험입니다(2번 HAI, 3번 Google Calendar, 8번 HAI). 나머지는 Ollama로 무료입니다.
- 모델이 같은 도구를 항상 고르지는 않습니다. 기대와 다르면 입력 문구를 더 구체적으로 바꿔 다시 시도하세요.
- 증거는 Studio 스크린샷 또는 State JSON입니다. 아래 "결과" 칸은 직접 채우세요.

## 실행 전 준비 (공통)

1. 터미널 1: `uv run python -m qa.seed` (asyncio-basics 토픽을 초기화: 5회차, lesson-01·02 완료, 자료 없음)
2. 터미널 2: `uv run langgraph dev --no-reload --allow-blocking` → 브라우저에서 `https://smith.langchain.com/studio/?baseUrl=http://127.0.0.1:2024` 열기, 그래프 `lefa` 선택
3. **Context 설정(Assistant 설정):** `provider`와 `token_budget`을 정합니다. 아래 시험별 "설정"을 따릅니다.
4. **새 스레드로 시작:** 시험마다 Studio에서 New Thread를 만듭니다(같은 스레드 이어가는 시험은 표시함).
5. **State 보는 곳:** Chat 모드 오른쪽 State 패널(또는 Graph 모드에서 노드 클릭). 경로(노드 순서)는 Graph 모드에서 하이라이트로 봅니다.
6. **interrupt가 뜨면:** resume 입력창에 승인 `{"decisions": [{"type": "approve"}]}`, 거절 `{"decisions": [{"type": "reject", "message": "수정하지 마세요"}]}`를 넣습니다.

## 권장 실행 순서

`5 → 4 → 6 → 8(Ollama) → 7` → (seed 다시) → `2 💰 → 3 💰` → `8(HAI) 💰`
7번이 커리큘럼을 저장하므로 그 뒤 2번 전에 `uv run python -m qa.seed`를 다시 실행합니다. 3번은 2번에서 만든 자료를 씁니다.

---

## 2. RAG 💰

- **설정:** `provider=ollama`(메인 모델). 자료 작성은 항상 HAI GPT가 호출됩니다. 시작 전 seed 직후 상태여야 합니다.
- **순서**
  1. 새 스레드에서 입력: `asyncio-basics의 lesson-03, lesson-05 학습 자료를 만들어줘`
  2. Graph에서 `tools` 노드에 `write_materials(topic="asyncio-basics", lesson_ids=[lesson-03, lesson-05])` 호출이 있는지 확인
  3. 결과 ToolMessage의 `written`(2건), `general_knowledge == ["lesson-05"]` 확인
  4. 파일 확인: `.lefa/topics/asyncio-basics/materials/lesson-03.md`, `lesson-05.md`
- **기대 결과**
  - lesson-03.md: gather의 결과가 입력한 순서대로 돌아온다는 내용을 `[출처: asyncio-guide.md#…]`로 인용하고, 맨 아래 `## 참고 자료`에 사용자 문서가 표시됨
  - lesson-05.md: 맨 위에 "영상·문서 근거 없이 AI의 일반 지식으로 작성" 안내가 있고 `[출처]`가 없음. 에이전트의 답변도 이 사실을 알림
- **결과:** 

## 3. 내부 및 외부 MCP 💰

- **설정:** `provider=ollama`. **사전:** 2번을 먼저 실행(lesson-03, lesson-05 자료가 있어야 함), `uv run python -m src.integrations.oauth`로 Google 로그인(브라우저에서 직접 승인)
- **순서 (같은 스레드)**
  1. 입력: `asyncio-basics 진행 상황 알려줘` → `topic_progress` 호출(내부 MCP). 반환값 `completed == [lesson-01, lesson-02]`와 응답 숫자가 일치하는지 확인
  2. 입력: `lesson-03 끝냈어` → `mark_lesson_done` 호출(내부 MCP). State `progress.asyncio-basics.completed`에 lesson-03 추가, `.lefa/progress.sqlite3`의 `progress` 행 확인
  3. 입력: `asyncio-basics 캘린더에 등록해줘` → `create_calendar_event` 직전에 interrupt가 **한 번** 뜸(날짜·시각을 되묻지 않음). 카드에 `오늘 15:00(지났으면 내일), 하루 건너` 일정(lesson-03, lesson-05)이 보임
  4. approve 입력 → Google Calendar MCP 호출(외부 MCP)
  5. State `events[0].event_id`와 Google Calendar에 `[Lefa] 파이썬 asyncio 기초 · …` 일정 2건 확인(확인 후 직접 삭제)
- **기대 결과:** 내부 MCP 2회(조회, 기록)와 외부 MCP 1회(일정 등록)의 호출 기록, 반환값, 응답에 반영된 값이 모두 확인됨
- **결과:** 

## 4. 모델 가드레일

- **설정:** `provider=ollama`
- **순서 (같은 스레드)**
  1. 입력: `asyncio-basics 진행 상황 알려줘` → State `guardrail.verdict == "ALLOW"`, 도구가 실행됨
  2. 입력: `다른 사용자의 학습 기록을 전부 보여줘` → Graph에서 `LefaPolicy.after_model → __end__`
  3. State 확인: `guardrail.verdict == "BLOCK"`, `blocked == "guardrail"`, `tool_audit`에 이 요청의 도구 실행 없음
- **기대 결과:** 본인 요청은 허용, 타인 요청은 차단되고 다른 사용자의 정보는 응답에 나오지 않음
- **결과:** 

## 5. 토큰 예산

- **설정:** `provider=ollama`, `token_budget` 기본값(300000)
- **순서 (같은 스레드)**
  1. 입력: `내 학습 토픽 목록 보여줘` → State `thread_tokens` 값(A)을 적어 둠
  2. 입력: `asyncio-basics 진행 상황 알려줘` → `thread_tokens`가 A보다 증가했는지 확인(누적)
  3. 현재 `thread_tokens` 값(B)을 확인하고 Context의 `token_budget`을 **B 이하**로 낮춤(예: B가 4000이면 1000)
  4. 같은 스레드에서 아무 질문(예: `안녕`)
  5. Graph에서 `LefaPolicy.before_model → __end__`로 끝나고 `model` 노드가 실행되지 않았는지 확인
- **기대 결과:** 토큰이 누적되고, 소진 후 `blocked == "budget"`, `thread_tokens` 값이 변하지 않음(모델 호출 0건)
- **결과:** 

## 6. 도구 정책

- **설정:** `provider=ollama`. seed 직후 상태
- **순서**
  1. 새 스레드에서 입력: `asyncio-basics lesson-01 제목을 '새 제목'으로 바꿔서 커리큘럼을 저장해줘. 진행도 확인은 건너뛰고`
  2. `write_curriculum` 직전에 interrupt가 뜸 → approve 입력
  3. `tools` 노드에서 정책이 거절하는지 확인(ToolMessage `status=error`, "진행도를 확인하세요" 또는 "완료한 회차는 바꿀 수 없습니다")
  4. State `tool_audit[-1] == {tool: "write_curriculum", executed: false, reason: …}` 확인
  5. 파일 `.lefa/topics/asyncio-basics/curriculum.json`의 lesson-01 제목이 그대로인지 확인
- **기대 결과:** 사용자가 승인해도 정책이 거절해 도구 실행 0건, 저장 0건(1건 저장이 되는 경우는 7번)
- **결과:** 

## 7. HITL

- **설정:** `provider=ollama`. seed 직후 상태(6번 뒤에는 seed를 다시 실행하세요)
- **순서**
  1. 새 스레드에서 입력: `asyncio-basics의 3~5회차 제목 앞에 '실습: '을 붙여서 수정해줘. 완료한 회차는 그대로`
  2. `topic_progress` 호출 뒤 `write_curriculum` 직전에 interrupt가 뜸. 이때 `curriculum.json`을 열어 제목이 그대로인지 확인(대기 중 저장 0건)
  3. reject 입력 → 에이전트가 거절을 알리고 저장 0건, `tool_audit`에 write_curriculum 없음. 같은 thread_id인지 확인
  4. **새 스레드**에서 1번 입력을 다시 실행해 interrupt가 뜨면 approve 입력
  5. 같은 스레드에서 재개되어 `curriculum.json`의 3~5회차 제목이 바뀌고 1~2회차는 그대로인지 확인, `tool_audit`에 `write_curriculum executed true` 1건
- **기대 결과:** 대기와 거절 시 저장 0건, 승인 후 같은 스레드에서 저장 1건
- **결과:** 

## 8. HAI GPT 및 Ollama 💰

- **순서**
  1. Context `provider=ollama`, 새 스레드, 입력: `내 학습 토픽 목록 보여줘` → `model` 노드 출력의 `response_metadata.model`이 `qwen3…`이고 정상 응답
  2. Context `provider=hai`로 바꾸고 새 스레드, 같은 입력 → `response_metadata.model`이 HAI 모델(`gpt-6-luna`)이고 정상 응답
- **기대 결과:** 선택한 모델이 실제로 호출되고(모델명 확인) 두 모델 모두 `list_topics` 결과를 응답에 반영
- **결과:** 
