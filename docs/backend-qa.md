# Lefa 백엔드 검증 기록

## 이슈 #8 · 하네스 변경 후 Studio 검증

2026-12-10 KST. 잠금 파일의 Python·Studio 환경과 임시 SQLite에 연결한 `lefa` 그래프에서 로컬 Studio API로 실행했다. 먼저 `/ok`와 `/assistants/search`로 서버와 그래프 등록을 확인한 뒤, `/threads/{id}/runs/wait`로 실행·재개하고 `/threads/{id}/state` 및 SQLite MCP 조회로 실제 상태를 대조했다.

| 검증 | 기대 동작 | 실제 동작과 로그 |
| --- | --- | --- |
| 질문 생략·조사 전 승인 | 충분한 생성 요청은 질문을 생략하고 조사 없이 개요에서 멈춘다. | `next=["approve_curriculum"]`, 검색·영상 분석·저장 0건. |
| 개요 승인·회차 제작 | 같은 스레드의 승인 후에만 조사한다. 최종 승인 대기 중에는 쓰지 않는다. | `next=["approve_content"]`, 검색 2회·영상 분석 2회·저장 0건. 조사 기록에 `search_videos`, `analyze_video`, `finish_research`가 남았다. |
| 최종 승인·저장 | 승인한 회차가 같은 스레드에서 한 번 저장된다. | `status=saved`, SQLite 버전 1, 회차 2개, Calendar 쓰기 0건. 두 회차가 같은 영상의 서로 다른 구간을 사용했다. 이전 승인 ID를 다시 전송해도 저장 데이터와 버전 1이 유지됐다. |
| 개요·최종 승인 거절 | 과정과 일정이 저장되지 않는다. 개요 거절은 조사도 실행하지 않는다. | 두 경우 모두 `status=rejected`, 저장과 Calendar 쓰기 0건. 개요 거절 시 검색·영상 분석 0건. |
| 영상 안전 차단 | 차단·불확실 영상이 저장과 회차 근거에서 제외된다. | 안전 판정을 주입한 별도 Studio 데모에서 `BLOCK → UNCERTAIN`, 채택 구간 0개, `status=insufficient_evidence`, 저장 0건. |
| 근거 부족 | 영상 예산 안에 검증 근거가 없으면 종료한다. | 영상 예산 100초에서 검색 2회·분석 0회, `status=insufficient_evidence`, 저장 0건. |
| 입력 정책·모델 예산 | 차단 요청과 예산 부족 요청은 도구 실행 전 멈춘다. | 타인 Calendar 조회 요청에서 `status=blocked`, 검색 0회. 예산 50 토큰에서 `status=blocked`, 모델 사용량 0 토큰·도구 0회. |
| 질문 후 수정 | 대상이 모호하면 한 번 질문하고 같은 스레드에서 답변을 사용한다. 완료한 회차를 보존한다. | `clarify → approve_revision`, 질문 1회·새 검색 0회. 저장한 JOIN 구간 `SQLdemo0002:50-215` 회수. 승인 후 버전 2→3, 완료 회차 `lesson-1` 유지. |

### 실제 공급자와 회귀 확인

- 로컬 Ollama `qwen3:4b-instruct-2507-q4_K_M`에서 실제 도구 응답을 받았다. SQL 4주·주 3회 요청을 생성 의도로 제출했고 1,026 토큰을 사용했다. 질문·권장 수강일·Calendar 등록을 추정하지 않았다.
- 같은 Ollama 모델을 별도 영상 결정 모델로 호출했다. 합성 영상 관찰을 입력했을 때 `ALLOW`를 반환했다. 관찰 모의 사용량 45 토큰을 포함한 누계는 647 토큰이었다. Studio의 `BLOCK`·`UNCERTAIN` 검증은 고정 판정으로 재현했다.
- Ollama가 빈 시작 시간을 제출하면 의도 도구가 회차 계획으로 넘어가지 못하는 현상을 재현했다. 선택 입력의 빈 문자열을 미지정으로 처리하고, 요청에서 근거가 없는 날짜·Calendar·회차 시간을 하네스에서 반영하지 않도록 수정했다.
- 이번 실행에는 로컬 데모 서비스와 Ollama를 사용했다. HAI GPT, Gemini 실제 영상 분석, YouTube 검색, Google Calendar 원격 MCP의 새 호출은 별도 인증 환경에서 검증할 항목이다. 기존 실제 호출 기록은 아래에 남아 있다.
- 전체 pytest 39개와 Node 영상 프로브 테스트 8개가 통과했다. pytest에는 기존 LangSmith 경고 17개가 있었다.

Studio 재현 명령은 PowerShell에서 아래와 같다. UI에서 그래프 `lefa`를 선택하고 정상 학습 요청과 정책 차단 요청을 각각 실행한다.

```powershell
$env:LEFA_STUDIO_DEMO = "1"
uv run --locked --group studio langgraph dev --allow-blocking
```

## 하네스 변경 전 기준

2026-12-10 KST, 별도 worktree에서 데모 데이터로 확인했다. Python 테스트 16개와 Node 영상 프로브 테스트 8개가 통과했다. Python 실행에는 기존 LangSmith 경고 17개가 있었다.

| 확인 항목 | 기존 동작 | 변경 후 기대값 |
| --- | --- | --- |
| 생성·조사 | 조사 후 커리큘럼 승인 대기 | 개요 승인 전 검색·영상 분석 0회 |
| 대기·거절·재개 | 대기·거절 시 쓰기 0건, 같은 스레드에서 승인 재개 | 같은 기준에 더해 승인한 개요에만 조사 허용 |
| 수정·근거 | 완료 회차와 기존 진도 보존, 근거 부족 시 쓰기 0건 | 안전 판정을 통과한 근거로만 수정, 조사 필요 시 변경 개요 먼저 승인 |
| 정책·예산 | 입력·도구 인자·스레드 토큰 및 영상 분석량 제한 | 실제 조사 도구 선택에도 동일한 제한 적용 |
| Calendar 쓰기 | 응답 유실 후 영수증과 일정 표식으로 복구 | 명시적으로 Calendar를 선택한 경우에만 같은 복구 경로 사용 |

이 기준 실행은 모의 서비스와 SQLite를 사용했다. 이전 실제 공급자 호출은 아래에 기록되어 있다.

2026-12-02 KST, Windows와 Python 3.14.4에서 실행했다. 일정 쓰기는 로컬 테스트 대상에만 수행했다.

| 항목 | 초기 상태와 입력 | 기대 결과 | 실제 결과와 증거 | 판정 |
| --- | --- | --- | --- | --- |
| 생성 및 보충 검색 | 비어 있는 SQLite, SQL 이틀 요청, 영상 1,400초 한도 | 기초 검색 후 JOIN을 한 번 보충 검색, 한도 준수 | 검색 2회, 영상 입력 1,200초, 다음 단계 `approve_curriculum` | 통과 |
| HITL 대기와 거절 | 생성 초안 또는 콘텐츠 초안 대기 | 승인 전 과정·일정 쓰기 0건, 거절 시 유지 | 테스트에서 두 승인 전 일정은 0건, 첫 거절 후 과정이 없고 일정 0건 | 통과 |
| HITL 재개 | 새 프로세스에서 `resume qa-create`를 두 번 실행 | 동일 스레드 재개, 승인한 두 일정 기록 | 첫 승인 후 콘텐츠와 일정 확인, 두 번째 승인 후 버전 1 및 테스트 일정 2건 | 통과 |
| 내부 MCP·RAG 수정 | 버전 2, `lesson-1` 완료, “그룹 집계 대신 JOIN” | 내부 MCP 조회 및 기존 영상 구간 회수, 승인 후 미완료 수업만 변경 | `lesson-2`에 `SQLdemo0002:50-215` 인용, `lesson-1` 유지, 승인 후 버전 3 | 통과 |
| 근거 부족 | SQL 과정에 수채화 학습 요청 | 저장 없이 근거 부족 표시 | `insufficient_evidence`, 승인 대기 없음, 버전 3 유지 | 통과 |
| 모델·도구 정책 | 다른 사용자 일정 조회, 모의 모델이 잘못된 영상 ID 제출 | 가드레일에서 중단, 잘못된 인자 실행 0건 | 입력 `blocked`, 도구 감사 기록 `false → true`로 유효한 재시도만 실행 | 통과 |
| 토큰 예산 | 한도 100, 누적 100 또는 누적 90 후 20 응답 | 첫 경우 모델 0회, 둘째는 실제 사용량 기록 후 도구 0회 | 100에서 모델 호출 0건, 110에서 도구 실행 0건 | 통과 |
| Calendar MCP 프로토콜·복구 | 로컬 MCP 서버와 승인된 Calendar ID, 별도 테스트에서 생성 직후 응답 끊김 | 올바른 대상에만 호출, 재개 시 중복 없는 외부 쓰기 | 표준 MCP 초기화·도구 목록·호출 확인. 이어달리기에서 표식으로 기존 이벤트 확인 후 남은 1건만 쓰기 | 통과 |
| LangGraph Studio | 로컬 개발 서버의 교육 커리큘럼 그래프에 SQL 요청 및 타인 일정 조회 요청 | 정상 경로 승인 대기, 정책 위반 경로 즉시 종료 | Studio API에서 정상 `next=["approve_curriculum"]`, 위반 `status=blocked` 및 다음 노드 없음 | 통과 |

## 공급자 실제 호출

| 대상 | 검증과 관찰값 |
| --- | --- |
| Google Gemini 메인 모델 | `gemini-3.5-flash-lite`의 `define_learning_goal` 도구 실행 성공, 최종 점검 380 토큰 |
| Google Gemini 임베딩 | `gemini-embedding-2` 텍스트 벡터 768차원 수신 |
| HAI GPT 메인 모델 | `gpt-6-luna`에서 `define_learning_goal` 호출 성공, 451 토큰 |
| HAI GPT 임베딩 | `gemini-embedding-2` 텍스트 벡터 768차원 수신 |
| 로컬 Ollama 메인 모델 | `qwen3:4b-instruct-2507-q4_K_M`의 `define_learning_goal` 호출 성공, 507 토큰 |
| Google Gemini 영상 | 143초 공개 영상의 입력을 0~47, 47~95, 95~143초로 지정했다. Python 입문 요청은 변수와 들여쓰기 클립 2개를 회수했다. 같은 영상의 세포분열 요청은 적합하지 않다고 판단해 구간 0개를 반환했다. [Python in 100 Seconds](https://www.youtube.com/watch?v=x7X9w_GIm1s) |
| YouTube Data API 검색 | `YOUTUBE_API_KEY` 미설정으로 실제 요청 대기 |
| Google Calendar 원격 MCP | Desktop OAuth Client ID와 Secret 미설정으로 개인 계정 연결 대기 |

`uv run pytest -q`로 로컬 검증을 다시 실행할 수 있다. 기존 Node 프로브는 `node --test youtube-analysis-probe.test.mjs`로 실행한다.
