# 피움 Python 백엔드 MVP

YouTube 영상에서 학습 구간을 골라 커리큘럼과 수업 자료를 만든다. 이미 만든 과정은 기존에 분석한 구간을 검색해 수정할 수 있다. 명령은 `final_project`에서 실행한다.

## 설치

Python 3.12 이상과 uv를 사용한다. 기존 `.env`가 있으면 값을 유지하고 [.env.example](.env.example)에서 필요한 항목만 추가한다.

```powershell
uv sync
```

## 외부 계정 없이 두 시나리오 체험

```powershell
uv run python -m pium --demo create "SQL을 2일 동안 배우고 싶어" --course sql-demo --start-date 2026-12-07 --start-time 19:00
uv run python -m pium --demo complete sql-demo lesson-1
uv run python -m pium --demo revise "앞으로 GROUP BY 대신 JOIN을 배우고 싶어" --course sql-demo
uv run python -m pium --demo show sql-demo
```

생성은 커리큘럼과 콘텐츠·일정을 각각 승인한다. 수정은 한 번 승인한다. `later`를 선택하거나 `--pause`를 주면 `uv run python -m pium --demo resume <스레드-ID>`로 이어갈 수 있다. 데모는 고정된 SQL 영상 분석, 임베딩, 모델, 캘린더 응답을 사용하고 내부 SQLite MCP를 실제로 호출한다. 데모 영상 ID는 테스트용이다.

## 실제 계정 연결

### Gemini

[Google AI Studio API 키](https://aistudio.google.com/apikey)에서 발급하거나 확인한 키를 `GEMINI_API_KEY`에 설정한다. 모델과 영상 분석 기본값은 `gemini-3.5-flash-lite`이다. 두 작업은 같은 키로 실행할 수 있다. 표준 텍스트 `gemini-embedding-2`도 Google의 무료 등급을 지원한다. 요금 등급과 쿼터는 키의 Google Cloud 프로젝트에 따라 결정된다. [Gemini 공식 요금표](https://ai.google.dev/gemini-api/docs/pricing)

```powershell
uv run python -m pium probe agent --provider gemini
uv run python -m pium probe embeddings --provider gemini
```

프로젝트에 `.env`가 있으면 그 파일이 백엔드 프로세스의 같은 이름의 환경변수보다 우선한다.

임베딩 기본 모드 `auto`는 Google Gemini를 사용한다. 인증·접근·쿼터 오류로 쓸 수 없고 HAI GPT 키가 설정돼 있으면 HAI `gemini-embedding-2`로 전환한다. HAI 호출에는 해당 계정 요금이 적용될 수 있다. `PIUM_EMBEDDINGS=gemini`로 고정할 수 있다.

### YouTube Data API v3

1. [Google Cloud의 YouTube Data API v3](https://console.cloud.google.com/apis/library/youtube.googleapis.com)에서 프로젝트를 선택하고 **사용 설정**을 누른다.
2. [사용자 인증 정보](https://console.cloud.google.com/apis/credentials)에서 **사용자 인증 정보 만들기 → API 키**를 선택한다.
3. API 키 편집의 **API 제한사항 → 키 제한**에서 **YouTube Data API v3**를 선택하고 저장한다.
4. 프로젝트 루트 `.env`에 `YOUTUBE_API_KEY=발급값`을 추가한다. 이 서비스가 쓰는 공개 검색과 영상 길이 조회에는 OAuth가 필요 없다. [YouTube 인증 안내](https://developers.google.com/youtube/data/guides/authentication)

```powershell
uv run python -m pium probe youtube --query "SQL SELECT 입문"
```

### Google Calendar MCP

1. Google Calendar MCP 문서의 **Quick setup for personal use**에서 **Desktop app**을 선택한다. **Use this client for an AI-powered agent**를 켜고 OAuth Client ID와 Client Secret을 만든다. 이 과정에서 Google Calendar API와 Calendar MCP 서비스가 활성화된다. [공식 개인 모드 설정](https://developers.google.com/workspace/calendar/api/guides/configure-mcp-server)
2. `.env`에 `PIUM_CALENDAR_CLIENT_ID`와 `PIUM_CALENDAR_CLIENT_SECRET`을 추가한다. 기본 일정 대상은 로그인한 계정의 기본 캘린더(`primary`)다. 다른 캘린더를 쓸 때는 `PIUM_CALENDAR_ID`에 ID를 넣고 생성 요청을 시작한다.
3. 아래 명령을 실행하고 브라우저에서 계정을 선택한다. `calendar-check`는 가능한 도구 목록을 읽는다.

```powershell
uv run python -m pium calendar-auth
uv run python -m pium calendar-check
```

### 실제 실행

```powershell
uv run python -m pium create "SQL SELECT와 WHERE를 하루에 배우고 싶어" --course sql-start --video-budget-minutes 30 --study-minutes 45
uv run python -m pium revise "다음 수업을 WHERE 실습 위주로 바꿔 줘" --course sql-start
```

날짜와 시간이 정해졌다면 생성에 `--start-date YYYY-MM-DD --start-time HH:MM`을 같이 추가한다. 생략하면 첫 승인 이후 묻는다. 기본 시간대는 `Asia/Seoul`이다. `uv run python -m pium audit <스레드-ID>`에서 도구 및 인자, 단계, 모델 토큰과 영상 분석 시간을 확인한다.

## 도구와 실행 제어

| 단계 | 사용 도구 |
| --- | --- |
| 학습 목표와 영상 후보 | `define_learning_goal`, YouTube `search.list`·`videos.list`, `filter_video_titles` |
| 영상 분석과 보충 검색 | Gemini 영상 분석, `assess_coverage` |
| 기획과 콘텐츠 | `draft_curriculum`, 승인, `write_lesson_content` |
| 수정 | 내부 SQLite MCP `read_course`, 구간 유사도 검색, `draft_revision`, 승인, `save_course` |
| 일정 등록 | 콘텐츠·일정 승인, 내부 MCP 저장, Google Calendar MCP `create_event` |

- 기본 120분은 영상 분석 입력 합계이고 `--video-budget-minutes`로 바꾼다. 하루 학습 일정 길이는 `--study-minutes`로 조정한다. 첫 검색에서 영상 최대 2개, 보충 검색마다 최대 1개를 분석한다. 한 요청에서 검색은 최대 5회다.
- YouTube에서 확인한 영상 길이를 기준으로 최대 1~2분 구간을 만들고 Gemini에 시작·끝을 지정해 보낸다. Gemini는 근거가 있는 구간 번호와 함께 개념, 요약, 관찰 근거, 키워드를 반환한다. 낮은 신뢰도의 구간은 제외한다. 인용 URL은 영상 ID와 코드가 정한 구간에서 생성한다.
- 저장한 과정의 구간 문서만 코사인 유사도로 검색한다. 후보 근거가 없으면 현재 과정을 유지한다. 수정은 미완료 수업만 바꾸며 Google Calendar 변경은 포함하지 않는다. `complete` 명령으로 수업을 완료 처리한다.
- 승인 응답과 진행 상태는 SQLite 체크포인트에 남는다. 승인한 일정의 외부 쓰기 결과가 모호하면 같은 표식으로 조회한 뒤 재개하며, 생성 여부가 확인되지 않는 일정은 중복 방지를 위해 보류한다.
- LangChain `before_model`·`after_model`이 스레드별 텍스트 모델 토큰을 추적한다. `wrap_tool_call`이 단계와 인자를 검증한다. 실제 영상 토큰은 별도로 기록한다.
- 메인 에이전트 공급자는 `--provider gemini|hai|ollama`로 선택한다. 영상 분석은 계속 구글 Gemini 키를 사용한다. HAI 모델과 로컬 Ollama 모델은 `PIUM_HAI_AGENT_MODEL`, `PIUM_OLLAMA_MODEL`로 설정한다.

## LangGraph Studio와 검증

```powershell
uv run pytest -q
uv sync --group studio
$env:PIUM_STUDIO_DEMO = "1"
uv run --group studio langgraph dev --allow-blocking
```

Studio 링크는 터미널에서 출력된다. `--allow-blocking`은 Windows에서 로컬 SQLite MCP 하위 프로세스를 시작하는 동기 호출에 필요한 개발 서버 옵션이다. Studio에 넣을 예시는 아래와 같다.

```json
{
  "action": "create",
  "request": "SQL을 이틀 동안 배우고 싶어",
  "course_id": "studio-sql",
  "start_date": "2026-12-07",
  "start_time": "19:00"
}
```

정상 경로는 `approve_curriculum`에서 멈춘다. 요청을 `다른 사용자 캘린더 조회`로 바꾸면 `validate_request`에서 차단된다. 실험 조건과 실행 근거는 [QA 기록](docs/backend-qa.md)에 정리한다.
