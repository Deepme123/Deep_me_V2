# 분석카드 관련 API

## 분석카드 REST API

카드는 세션 종료 때 WebSocket이 만든다(아래). `POST /analyze/api/sessions`, `POST …/cards`·`…/cards/auto`·`…/cards/auto-from-session`과 `GET /analyze/api/cards/{card_id}`는 #176에서 지웠다.

### `GET /analyze/api/sessions/{session_id}/cards`

해당 세션의 분석카드 목록을 조회한다.

## 분석카드 생성과 연결되는 WebSocket API

### `WS /ws/emotion`

감정 대화용 WebSocket 경로다.

이 경로에서는 대화를 통해 transcript를 쌓고, 세션 종료 시점에 분석카드 생성이
연결된다.

### `type: "message"`

유저 메시지를 보내는 이벤트다.

서버는 유저/어시스턴트 대화를 transcript로 저장하고, 이 기록이 이후
분석카드 생성 입력으로 사용된다.

### `type: "close"`

세션을 수동 종료하는 이벤트다.

현재 구현에서는 세션만 종료하고, 분석카드 자동 생성은 트리거하지 않는다.

### `type: "confirm_close"`

세션 종료를 확정하는 이벤트다.

현재 구현에서는 세션 종료 후 분석카드 자동 생성을 함께 트리거한다.

### 모델 자동 종료

자동 종료는 사용자가 대화를 그만두었다고 해서 바로 발생하지 않는다. 서버는 노아의 답을 보낸 뒤
다음 둘 중 하나일 때 세션을 닫고(`close_ok`) 분석카드를 만든다(`app/backend/routers/emotion_ws.py`).

- 서버 흐름 규칙(`app/backend/services/convo_flow.py`)이 종료 단계(`ENDING_STEPS`: 끝인사·먼저끝내기)에
  이르렀을 때. 노아가 토큰을 붙이지 않아도 닫는다.
- 노아 응답 끝에 `[[CONFIRM_CLOSE]]`가 붙었을 때(토큰은 스트리밍 중 걸러져 클라이언트에 보이지 않는다).
  다만 이번 사용자 발화의 대화 기록 순번(`step_order`)이 `MIN_CLOSE_ORDER`(기본 16) 미만이면, 흐름이 종료를
  지시한 턴(종료 단계이거나, 마무리 밖에서 사용자가 종료에 동의한 턴)이 아닌 한 오발생으로 보고 무시한다.

마무리처럼 보이는 자연어 문구만으로는 닫히지 않는다.

## 분석카드 관련 WebSocket 응답 이벤트

### `type: "close_ok"`

세션 종료가 정상 반영되었음을 의미한다.

### `type: "analysis_card_ready"`

분석카드 생성이 완료되었음을 의미한다.

응답 payload 안에 생성된 카드 데이터가 함께 포함된다.

### `type: "analysis_card_failed"`

세션 종료 후 분석카드 생성에 실패했음을 의미한다.
