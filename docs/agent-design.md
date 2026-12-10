# Lefa 에이전트 설계와 합의 사항

[이슈별 개발 계획과 재개 위치](superpowers/plans/2026-12-10-lefa-course-harness-web.md)에서 진행 상태를 확인할 수 있다.

## 합의 사항

- 두두는 학습 기간에 걸쳐 수강할 과정을 만든다. 기간과 총 회차 수를 별도로 다루고, 회차에는 학습 목표, 영상과 구간, Markdown 개념·예제, 실습, 확인 질문을 담는다. 회차 시간에는 영상·읽기·실습을 합산한다.
- 충분히 구체적인 요청에는 질문을 생략한다. 추가 정보가 결과를 바꿀 때 가장 중요한 질문을 먼저 하고, 답변이 와도 같은 요청 스레드를 이어간다. 생성·수정 판단에 `@`로 고른 과정 ID를 쓸 수 있다.
- **커리큘럼 개요를 승인받은 뒤 자료를 조사한다.** 개요는 회차별 목표·순서·예상 시간을 담는다. 대기와 거절 중에는 검색·영상 분석·저장·외부 Calendar 쓰기가 발생하지 않는다. 수정에 추가 조사나 범위 변경이 필요할 때도 변경 개요를 먼저 승인받는다.
- 하나의 모델이 사용자 요청과 직전 도구 결과를 읽어 의도 구조화부터 초안 제출까지 매번 다음 도구를 고른다. 하네스는 도구 인자·후보 ID·승인 상태와 토큰·검색·영상 처리 한도를 검증한다.
- Gemini는 광고와 수업 외 구간을 포함한 영상 관찰을 요약한다. 별도 모델이 `ALLOW`, `BLOCK`, `UNCERTAIN`을 결정한다. `ALLOW` 영상의 검증된 구간만 회차, 링크, 임베딩, RAG에 사용한다. 미확인 구간이나 불완전한 판정은 `UNCERTAIN`으로 처리한다.
- 최종 승인 뒤 과정과 진도를 SQLite MCP로 관리한다. 수정 시 완료 회차 및 진도를 보존하고, 승인 대기 중 과정 버전이 바뀌면 충돌로 처리한다. 외부 Google Calendar는 별도로 선택한 경우에만 등록한다.
- 기본 일정은 **주차와 회차 순서**다. 권장 수강일은 사용자가 날짜 배정을 요청한 경우에만 저장한다. 날짜 없는 과정은 첫 미완료 회차를 안내한다.
- 웹 홈은 선택한 프로젝트의 회차만 카드로 보여주며 이어서 볼 회차가 앞에 온다. 두두는 고정 대사로 인사하고 학습 재개·과정 완료를 안내한다. 수업 화면은 왼쪽 YouTube 영상과 오른쪽 Markdown 자료를 함께 보여준다.
- 사이드바의 **두두에게 요청하기**로 중앙 입력창을 연다. 현재 화면은 흐려지고, `@`로 기존 프로젝트를 선택할 수 있다. 요청 진행·질문·승인을 같은 오버레이에서 이어간다.
- LangGraph Studio와 FastAPI에서 같은 하네스를 쓴다. 그래프 ID는 `lefa`다. 에이전트·영상 프롬프트는 [src/prompts.json](../src/prompts.json) 한 곳에서 관리하고, 두두의 고정 대사는 웹 UI에서 편집한다.

## 에이전트 워크플로우

Studio에서 `agent`를 펼치면 `create_agent`의 모델·도구 루프를 볼 수 있다. 도구 응답은 다음 모델 호출로 돌아간다. 질문, 일정 입력, 개요 승인은 해당 도구에서 스레드를 일시 중단하고 답변을 받은 뒤 같은 호출을 재개한다.

```mermaid
flowchart TD
    start(["__start__"]) --> input["validate_request<br/>입력 · 실행 정책 검사"]
    subgraph loop["agent · create_agent"]
        direction TB
        before["CoursePolicy.before_model<br/>종료 상태 · 남은 예산 확인"]
        model["model<br/>직전 결과를 읽고 다음 도구 선택"]
        after["CoursePolicy.after_model<br/>출력 · 누적 토큰 검사"]
        tools["tools · wrap_tool_call<br/>의도 결정 · 질문 · 일정 · 개요 승인<br/>기존 근거 조회 · 검색 · 영상 검증 · 초안 제출"]
        result(["에이전트 종료"])
        before --> model --> after
        after -. 도구 하나 선택 .-> tools
        tools -->|결과 또는 거절 이유| before
        before -. 초안 제출 완료 · 종료 상태 .-> result
        after -. 정책 차단 · 도구 없이 종료 .-> result
    end

    input --> before
    input -. 입력 차단 .-> stop(["__end__"])
    result -. 차단 · 근거 부족 · 초안 없음 .-> stop
    result -->|검증된 초안| final["approve_content / approve_revision<br/>사용자 최종 검토"]
    final -. 거절 .-> stop
    final -->|승인| save["SQLite MCP · 과정 버전 저장"]
    save -. 새 과정에서 별도 선택 .-> calendar["Calendar MCP · 승인한 일정 등록"]
    save --> stop
    calendar --> stop

    classDef terminal fill:#e6ebf1,stroke:#75829a,color:#26354a
    classDef policy fill:#eee7fa,stroke:#8e70ce,color:#432788
    classDef model fill:#e1f2ee,stroke:#429588,color:#16554b
    classDef tool fill:#f9f1dc,stroke:#ad8a42,color:#66490c
    class start,stop,result terminal
    class before,after,final policy
    class model model
    class tools tool
```

## 행동 트리

행동 트리는 승인 같은 선행조건과 모델이 선택할 수 있는 행동을 보여 준다. 번호는 상위 실행의 순서를 나타낸다. 에이전트의 도구 선택은 각 도구의 선행조건을 만족하는 범위에서 반복한다.

```mermaid
flowchart TD
    root["→ Lefa 실행<br/>Memory Sequence"]
    root -->|1| guard["요청과 실행 정책 확인"]
    root -->|2| select["모델이 도구를 선택 · 결과를 읽고 재선택"]
    root -->|3| review["최종 승인 대기"]
    root -->|4| save["과정 저장 · 선택 시 Calendar 등록"]

    select --> intent["생성·수정 판단 · 필요할 때만 질문"]
    select --> proposal["새 과정 또는 변경 범위 제안 · 개요 승인 대기"]
    select --> reuse["수정할 과정의 완료 진도 · 검증 근거 조회"]
    select --> research["개요 승인 범위에서 검색 · 영상 분석"]
    select --> draft["검증 근거로 초안 제출 또는 근거 부족 보고"]

    research --> gate["→ 영상 근거 확인<br/>Sequence"]
    gate -->|1| obs["Gemini · 영상과 음성 관찰"]
    gate -->|2| check["별도 모델 · 안전 판정"]
    gate -->|3| accept["ALLOW 구간만 조사 근거에 추가"]

    guard ~~~ select ~~~ review ~~~ save
    intent ~~~ proposal ~~~ reuse ~~~ research ~~~ draft

    classDef tree fill:#e5f2fe,stroke:#b6d1e7,color:#07518b
    class root,guard,select,review,save,intent,proposal,reuse,research,draft,gate,obs,check,accept tree
```
