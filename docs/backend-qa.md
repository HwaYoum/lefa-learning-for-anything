# Lefa 백엔드 검증 기록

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
