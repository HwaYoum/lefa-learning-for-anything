# Lefa 에이전트 설계와 합의 사항

[이슈별 개발 계획과 재개 위치](superpowers/plans/2026-12-10-lefa-course-harness-web.md)에서 진행 상태를 확인할 수 있다.

## 합의 사항

- 두두는 학습 기간에 걸쳐 수강할 과정을 만든다. 기간과 총 회차 수를 별도로 다루고, 회차에는 학습 목표, 영상과 구간, Markdown 개념·예제, 실습, 확인 질문을 담는다. 회차 시간에는 영상·읽기·실습을 합산한다.
- 충분히 구체적인 요청에는 질문을 생략한다. 추가 정보가 결과를 바꿀 때 가장 중요한 질문을 먼저 하고, 답변이 와도 같은 요청 스레드를 이어간다. 생성·수정 판단에 `@`로 고른 과정 ID를 쓸 수 있다.
- **커리큘럼 개요를 승인받은 뒤 자료를 조사한다.** 개요는 회차별 목표·순서·예상 시간을 담는다. 대기와 거절 중에는 검색·영상 분석·저장·외부 Calendar 쓰기가 발생하지 않는다. 수정에 추가 조사나 범위 변경이 필요할 때도 변경 개요를 먼저 승인받는다.
- 에이전트는 승인 범위에서 검색·후보 분석·조사 종료·근거 부족 중 다음 도구를 고른다. 하네스는 도구 인자·후보 ID·승인 상태와 토큰·검색·영상 처리 한도를 검증한다.
- Gemini는 광고와 수업 외 구간을 포함한 영상 관찰을 요약한다. 별도 모델이 `ALLOW`, `BLOCK`, `UNCERTAIN`을 결정한다. `ALLOW` 영상의 검증된 구간만 회차, 링크, 임베딩, RAG에 사용한다. 미확인 구간이나 불완전한 판정은 `UNCERTAIN`으로 처리한다.
- 최종 승인 뒤 과정과 진도를 SQLite MCP로 관리한다. 수정 시 완료 회차 및 진도를 보존하고, 승인 대기 중 과정 버전이 바뀌면 충돌로 처리한다. 외부 Google Calendar는 별도로 선택한 경우에만 등록한다.
- 기본 일정은 **주차와 회차 순서**다. 권장 수강일은 사용자가 날짜 배정을 요청한 경우에만 저장한다. 날짜 없는 과정은 첫 미완료 회차를 안내한다.
- 웹 홈은 선택한 프로젝트의 회차만 카드로 보여주며 이어서 볼 회차가 앞에 온다. 두두는 고정 대사로 인사하고 학습 재개·과정 완료를 안내한다. 수업 화면은 왼쪽 YouTube 영상과 오른쪽 Markdown 자료를 함께 보여준다.
- 사이드바의 **두두에게 요청하기**로 중앙 입력창을 연다. 현재 화면은 흐려지고, `@`로 기존 프로젝트를 선택할 수 있다. 요청 진행·질문·승인을 같은 오버레이에서 이어간다.
- LangGraph Studio와 FastAPI에서 같은 하네스를 쓴다. 그래프 ID는 `lefa`다. 에이전트·영상 프롬프트는 [src/prompts.json](../src/prompts.json) 한 곳에서 관리하고, 두두의 고정 대사는 웹 UI에서 편집한다.

## 에이전트 워크플로우

LangGraph Studio처럼 모델과 정책 훅, 도구의 실행 흐름을 위에서 아래로 나타낸다. 상위 그래프의 승인 상태가 조사 도구에 전달된다.

```mermaid
flowchart TD
    start([__start__]) --> input["요청 해석 · 생성/수정 판단"]
    input -. 필요한 정보가 있을 때 .-> question["clarify · 답변 대기"]
    question --> input
    input --> outline["커리큘럼 개요 · 새 과정 또는 변경 범위"]
    outline --> review["approve_curriculum · 사용자 승인 대기"]
    review -. 거절 .-> stop([__end__])
    input -. 기존 검증 자료로 수정 가능 .-> reuse["RAG · 검증된 근거 회수"]

    subgraph loop["조사 하네스 · create_agent"]
        direction TB
        before["Policy.before_model<br/>입력 · 토큰 예산"]
        model["model<br/>다음 조사 도구 선택"]
        after["Policy.after_model<br/>출력 · 스레드별 토큰 집계"]
        tools["tools · wrap_tool_call<br/>승인, 후보 ID, 예산 검사"]
        before --> model --> after
        after -. 허용된 호출 .-> tools
        tools -. 검색 결과 또는 영상 근거 .-> before
    end

    review -->|승인| before
    before -. 정책 차단 · 예산 소진 .-> stop
    after -. 출력 차단 .-> stop
    tools -->|후보 분석| observe["Gemini · 구간별 중립 관찰"]
    observe --> decide["별도 모델 · ALLOW / BLOCK / UNCERTAIN"]
    decide -. ALLOW 구간 추가 .-> before
    decide -. 제외 후 다음 판단 .-> before
    tools -. 근거 부족 .-> stop
    tools -->|조사 완료| content["회차별 근거 연결 · 자료 작성 또는 변경"]
    reuse --> content
    content --> final["approve_content / approve_revision"]
    final -. 거절 .-> stop
    final -->|승인| save["SQLite MCP · 과정 버전 저장"]
    save -. 별도 선택 .-> calendar["Calendar MCP · 승인한 일정 등록"]
    save --> stop
    calendar --> stop

    classDef terminal fill:#e6ebf1,stroke:#75829a,color:#26354a
    classDef policy fill:#eee7fa,stroke:#8e70ce,color:#432788
    classDef model fill:#e1f2ee,stroke:#429588,color:#16554b
    classDef tool fill:#f9f1dc,stroke:#ad8a42,color:#66490c
    class start,stop terminal
    class before,after,review,final,question policy
    class model,observe,decide model
    class tools tool
```

## 행동 트리

자식은 번호 순서대로 진행한다. 대화 입력이나 승인 대기가 있는 동안 해당 노드는 실행 중 상태로 남고 같은 체크포인트에서 재개한다.

```mermaid
flowchart TD
    root["→ Lefa 실행<br/>Memory Sequence"]
    root -->|1| guard["요청과 실행 정책 확인"]
    root -->|2| intent["의도 구조화 · 필요할 때만 질문"]
    root -->|3| select["? 요청 종류<br/>Selector"]
    select -->|생성| create["→ 과정 생성<br/>Sequence"]
    select -->|수정| revise["→ 과정 수정<br/>Sequence"]

    create -->|1| co["기간 · 주차 · 회차 목표로 개요 작성"]
    create -->|2| ca["커리큘럼 승인 대기"]
    create -->|3| cr["조사 도구 선택 · 반복"]
    create -->|4| cc["검증 근거로 회차 자료 작성"]
    create -->|5| cf["최종 승인 대기"]
    create -->|6| cs["저장 · 선택 시 Calendar 등록"]

    cr --> gate["→ 영상 근거 확인<br/>Sequence"]
    gate -->|1| obs["Gemini · 영상과 음성 관찰"]
    gate -->|2| check["별도 모델 · 안전 판정"]
    gate -->|3| accept["ALLOW 구간만 조사 근거에 추가"]

    revise -->|1| rr["완료 진도와 검증 근거 조회"]
    revise -->|2| rp["영향받는 미완료 회차 개요 작성"]
    revise -->|3| ra["필요 시 변경 개요 승인 · 안전 검증을 거쳐 추가 조사"]
    revise -->|4| re["변경된 회차 자료 작성"]
    revise -->|5| rf["수정안 승인 대기"]
    revise -->|6| rs["버전 확인 · 완료 회차 보존 후 저장"]

    guard ~~~ intent ~~~ select
    co ~~~ ca ~~~ cr ~~~ cc ~~~ cf ~~~ cs
    rr ~~~ rp ~~~ ra ~~~ re ~~~ rf ~~~ rs

    classDef tree fill:#e5f2fe,stroke:#b6d1e7,color:#07518b
    class root,guard,intent,select,create,revise,co,ca,cr,cc,cf,cs,gate,obs,check,accept,rr,rp,ra,re,rf,rs tree
```
