# Lefa — Learning for Anything

배우고 싶은 주제를 말하면 YouTube 영상을 찾아 내용을 추출하고, 그 근거로 **커리큘럼(JSON)** 과 **회차별 학습 자료(md)** 를 만들고, 원하면 **Google Calendar** 에 일정을 등록하는 자율형 학습 에이전트입니다. 이미 만든 커리큘럼은 진행도를 확인한 뒤 아직 하지 않은 회차부터 수정합니다.

자율형 에이전트 수업 개인 프로젝트 과제 구현이며, 화면 없이 **에이전트와 LangGraph Studio**만 다룹니다.

## 구조

`__start__ → before_model → model(agent) → after_model → tools ⇄ model → __end__`

```
src/
  graph.py             create_agent()로 모델·도구·정책을 조립 (Studio 진입점: src.graph:graph)
  tools.py             도구 7개 (Command로 state를 갱신)
  policies.py          LefaPolicy 미들웨어: before_model / after_model / wrap_tool_call
  state.py             LefaState(에이전트 state)와 LefaContext(Studio에서 바꾸는 실행 설정)
  models.py            HAI GPT·Ollama 선택, 가드레일 모델, 토큰 집계
  rag.py               근거 청크 분할, HAI 임베딩, 유사도 검색
  prompts.py           시스템 프롬프트(워크플로우 안내), 가드레일·자료 작성 프롬프트
  integrations/
    providers.py       YouTube Data API 검색, Gemini 영상 추출(결과는 디스크 캐시)
    connections.py     내부 MCP 클라이언트(stdio), 외부 Google Calendar MCP 클라이언트
    sqlite_mcp.py      직접 만든 내부 MCP 서버(list_topics, topic_progress, register_topic, mark_lesson_done)
    oauth.py           Calendar 최초 인증: uv run python -m src.integrations.oauth
qa/                    시험 데이터(seed)와 시험사례(cases.md)
tests/                 비용 없는 오프라인 정책 점검(가짜 모델)
```

### 워크플로우는 프롬프트로 안내합니다
순서(토픽 조회 → 커리큘럼 승인 → 영상 검색·추출 → 자료 → 캘린더)는 시스템 프롬프트가 안내할 뿐 코드가 강제하지 않습니다. 코드가 강제하는 것은 아래 정책입니다.

| 정책 | 위치 | 동작 |
|---|---|---|
| 토큰 예산 | `before_model` | 스레드 누적 토큰이 예산 이상이면 모델을 호출하지 않고 종료 (`blocked="budget"`) |
| 모델 가드레일 | `after_model` | Ollama 모델이 사용자 요청과 에이전트 응답·도구 호출을 정해진 위반 범주(다른 사용자 데이터, 비밀 노출, 승인 우회, 위험 행위, 욕설) 중 하나로 분류하고, 해당 없음이면 `ALLOW`, 범주에 걸리면 `BLOCK`. 위반이면 응답을 지우고 종료 (`blocked="guardrail"`) |
| 토큰 누적 | `after_model` | 모델 응답과 가드레일 호출의 토큰을 `thread_tokens`에 더함 (자료 작성·영상 추출 토큰도 도구가 더함) |
| HITL | `after_model` | `write_curriculum`, `create_calendar_event` 직전에 중단, 승인/거절 후 같은 스레드에서 재개 |
| 도구 정책 | `wrap_tool_call` | 인자와 state 검사. 위반이면 도구를 실행하지 않고 거절 메시지와 `tool_audit` 기록 |

### 도구

| 도구 | 역할 | 연결 |
|---|---|---|
| `list_topics` | 사용자의 토픽 목록 | 내부 MCP |
| `topic_progress` | 한 토픽의 진행도 + 전체 목차 | 내부 MCP |
| `mark_lesson_done` | 사용자가 끝냈다고 한 회차를 완료로 기록(SQLite) | 내부 MCP |
| `search_youtube` | 키워드로 영상 검색. 설명란의 챕터를 파싱해 함께 돌려주고 챕터 있는 영상을 먼저 보여줌 | YouTube Data API |
| `extract_video` | 필요한 구간만 Gemini가 시청해 요약·핵심 시각 추출. 챕터 있는 영상은 챕터 번호로, 없으면 시작·끝 초로 구간을 고름(구간당 최대 10분, 인접 챕터는 10분 이내로 묶어 한 번에 요청). 스레드당 분석 한도 30분, 구간별 캐시. 구간이 근거가 될 회차(`topic`, `lesson_ids`)를 함께 기록 | Gemini |
| `write_curriculum` | 토픽 폴더에 `curriculum.json` 저장하고 토픽을 SQLite에 등록 (승인 필요) | 파일 + 내부 MCP |
| `write_materials` | 회차별 학습 자료 `materials/*.md` 작성. 그 회차에 연결한 영상 구간과 `docs/`가 근거(링크 인용). 근거가 없으면 AI의 일반 지식으로 쓰고 자료 맨 위에 표시 | RAG |
| `create_calendar_event` | 자료가 있는 회차들의 일정 등록. 인자를 생략하면 한국 시간 오늘 오후 3시(지났으면 내일), 하루 건너. 승인 카드에 계산된 일정이 표시됨 | 외부 Google Calendar MCP |

정책이 판단하는 사실은 모두 state에 있어 Studio에서 보입니다: `thread_tokens`, `blocked`, `guardrail`, `topics`, `progress`, `queries`, `search_results`, `extracted`, `curriculum`, `materials`, `events`, `tool_audit`.

### 학습 데이터
`LEFA_DATA_DIR`(기본 `.lefa/`) 아래에 저장됩니다.

```
.lefa/topics/<토픽>/curriculum.json   커리큘럼
.lefa/topics/<토픽>/materials/*.md    학습 자료
.lefa/topics/<토픽>/docs/*.md         RAG에 쓸 사용자 문서(선택)
.lefa/topics/<토픽>/sources.json      회차별로 연결한 영상 구간
.lefa/sources/<영상ID>.json           Gemini 영상 추출 캐시
.lefa/progress.sqlite3                토픽 목록(`topics`)과 완료한 회차(`progress`). 내부 MCP가 읽고 씀
```

## 준비

필요한 것: [uv](https://docs.astral.sh/uv/), 켜져 있는 [Ollama](https://ollama.com)(`ollama serve`, 모델 `qwen3:4b-instruct-2507-q4_K_M`), HAI GPT·YouTube·Gemini 키, (일정 등록 시험 시) Google Calendar OAuth 클라이언트.

```powershell
uv sync --all-groups
copy .env.example .env
```

`.env`에 키를 채웁니다(항목 설명은 `.env.example`). Calendar를 시험하려면 한 번만 인증합니다.

```powershell
uv run python -m src.integrations.oauth
```

## LangGraph Studio에서 시험하기

시험 데이터를 만들고(이미 있는 `asyncio-basics` 토픽만 초기화합니다) 서버를 켭니다.

```powershell
uv run python -m qa.seed
```
```powershell
uv run langgraph dev --no-reload --allow-blocking
```

브라우저에서 https://smith.langchain.com/studio/?baseUrl=http://127.0.0.1:2024 를 엽니다(LangSmith 로그인 필요). 그래프 `lefa`가 보이면 됩니다.

- `--no-reload`: 도구가 `.lefa/`에 파일을 쓸 때 서버가 재시작되지 않게 합니다.
- `--allow-blocking`: 내부 MCP 서버를 stdio 하위 프로세스로 띄우는 동기 I/O를 허용합니다.
- Assistant 설정(Context)에서 `provider`(`hai`/`ollama`)와 `token_budget`을 실행마다 바꿀 수 있습니다.
- 중단(interrupt)이 나오면 resume 입력에 `{"decisions": [{"type": "approve"}]}` 또는 `{"decisions": [{"type": "reject", "message": "이유"}]}`를 넣습니다.

시험사례와 기대값은 [qa/cases.md](qa/cases.md)에 기능 2~8번 각 1건씩, 실행 순서와 확인 방법이 함께 있습니다. **HAI·Google 호출은 실비용이 발생**하므로 💰 표시 시험만 필요할 때 실행하세요.

## 비용 없는 점검

가짜 모델로 예산 차단, 가드레일 차단, HITL 승인·거절, 도구 정책을 점검합니다. 외부 API와 Ollama를 호출하지 않습니다.

```powershell
uv run pytest
```
