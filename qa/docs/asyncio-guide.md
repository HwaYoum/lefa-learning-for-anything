# 파이썬 asyncio 학습 노트

## 이벤트 루프

이벤트 루프는 실행할 코루틴과 콜백을 관리하는 asyncio의 중심 장치다. 루프는 한 번에 하나의 작업만 실행하며, 작업이 await에서 양보할 때 다른 작업으로 넘어간다.

프로그램의 진입점에서는 asyncio.run()을 호출해 이벤트 루프를 만들고, 최상위 코루틴이 끝나면 루프를 닫는다. asyncio.run()은 이미 실행 중인 루프 안에서 다시 호출할 수 없다.

## 코루틴과 await

async def로 정의한 함수를 호출하면 바로 실행되지 않고 코루틴 객체를 돌려준다. 코루틴은 await로 기다리거나 Task로 감싸야 실제로 실행된다.

await는 코루틴이 끝날 때까지 기다리되, 기다리는 동안 이벤트 루프가 다른 작업을 실행하도록 제어권을 양보한다.

## Task와 gather

asyncio.create_task()는 코루틴을 Task로 감싸 이벤트 루프에 바로 예약한다. 예약된 Task는 현재 코루틴이 await에서 양보할 때 실행을 시작한다.

asyncio.gather()는 여러 awaitable을 동시에 실행하고 결과를 입력한 순서대로 리스트에 담아 돌려준다. 완료되는 순서와 관계없이 결과 순서는 입력 순서와 같다.

gather에 return_exceptions=True를 주면 예외가 발생해도 다른 작업을 취소하지 않고 예외 객체를 결과 리스트에 그대로 담는다.

## 타임아웃과 취소

asyncio.wait_for(awaitable, timeout)은 지정한 시간 안에 끝나지 않으면 작업을 취소하고 TimeoutError를 일으킨다.

Task.cancel()을 호출하면 해당 Task 안에서 다음 await 지점에 CancelledError가 발생한다. CancelledError를 잡아 정리 작업을 한 뒤에는 반드시 다시 raise해야 취소가 정상적으로 전파된다.
