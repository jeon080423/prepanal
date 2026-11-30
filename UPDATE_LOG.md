# PrePanel 업데이트 기록 (트레킹 로그)

이 파일은 PrePanel(가상응답자 스튜디오)의 모든 업데이트를 날짜순으로 남기는 기록이다. 코드 변경·문서 작성·결정 사항을 빠짐없이 적는다. 최신 항목이 위에 온다.

## 2026-11-30

- **청소년 장면 1단계 — 가정 긍정 지시 강도 복원·고등 완화 유지 (2026-11-30, 이슈 #52, 브랜치 `pickle/52`)**
  - 배경: 직전 실행(#50)은 60명 미리보기 세 지표를 v3 다음으로 정확하게 회복하고 부모의 말·태도 문항의 천장 경고를 없앴지만(진단 수치는 저장소 밖 기준 파일에만 둔다), 가정 문항의 최상위 보기를 잃어 효과선·분화선·질서선(D4)이 함께 미달했다. #48(긍정 지시를 넓게 걸면 상위 보기가 오르지만 정확도를 잃는다)과 #50(가정에만 걸면 정확도는 돌아오지만 상위 보기 상승은 사라진다)을 합치면 손잡이는 **가정 지시의 강도 하나**로 좁혀진다.
  - `core/youth_prompt.py` `YOUTH_PROMPT_SCENE_GEN` 한 줄만 수정 — 가정 긍정 경험 원칙에서 축소 표현 "그런 순간은 하나만 담으세요"를 빼고, "장면 가운데 하나를 골라, 그 순간을 분명히 그 학생 하루의 중심 장면으로 구체적으로 넣으세요"로 강도를 되올렸다. 지시 범위는 계속 **가정에만** 두고, 초·중은 분명하고 따뜻하게 / 고등은 "꼭 필요할 때 짧게 들어주고 챙기는 정도로 담담하게"의 학교급 구분(#50)은 그대로 유지했다.
  - 무변경: 학교·온라인 서술(#46 수준), 고등 가정 완화 문장, "옅어지는 것은 다정함이지" 원칙, 마찰 배정 로직(`scene_friction_plan`·`friction_slot`·주기 10%), `YOUTH_PROMPT_SCENE_GEN_S` 동결본, 2단계 블록(`YOUTH_PROMPT_SCENE_USE`·`S` 교차), 성인 경로·`app.py`.
  - `config.py`: `YOUTH_PROMPT_VARIANTS["SA"]` 라벨을 `A + 학년별 장면(v9)·마찰 10% 보정 2단계`로 갱신.
  - 새 문구는 숫자 0건·보기 라벨 0건·부정 어휘 0건(누설 가드 유지).
  - 테스트: T-S26에서 #50 축소 표현 어서션을 범위 한정 어서션으로 바꾸고, T-S28(가정 긍정 지시 강도 복원·범위 가정 한정·고등 완화 유지·부정 어휘 0건)를 신규 추가. 전체 스위트 결과는 아래 실행 기록 참조.
  - 미검증: 효과는 머지 후 라이브 `?ypv=SA` 60명 1회로 사전 등록 규칙(A 기준선) 판정해야 한다.

- **청소년 장면 1단계 — 긍정 지시 가정 한정·고등 문장 낮추기·마찰 학교급 분산 (2026-11-30, 이슈 #50, 브랜치 `pickle/50`)**
  - 배경: 직전 실행(#48)은 효과선·분화선을 처음 통과했지만 세 가지 부작용을 남겼다(진단 수치는 저장소 밖 기준 파일에만 둔다). (1) 가정뿐 아니라 학교·온라인 장면까지 인정받는 긍정 경험을 요구해 학교·온라인 문항의 최상위 보기가 실측 위로 넘치고 부모의 말·태도 문항의 '한 번도 없음'이 천장까지 올랐다. (2) 고등 가정에 "인격으로 대해 주고 끝까지 경청하는 배려"를 넣자 고등의 가정 문항 최상위 보기가 실측보다 높아져 학교급 방향(초 > 중 > 고)이 다시 뒤집혔다. (3) 마찰 배정 6건이 중학교 다섯·초등 하나·고등 없음으로 몰렸다 — 배정 자리 회전이 실제 패널의 학교급 배치와 겹친 결과이고, 초등은 부모의 말·태도 문항 '한 번도 없음'이 전원이 됐다.
  - `core/youth_prompt.py` `YOUTH_PROMPT_SCENE_GEN`과 마찰 배정 로직 수정 — (1) **긍정 지시 가정 한정**: 학교 장면에 긍정 경험을 넣으라는 원칙 1줄을 빼고(#46 수준), 가정 원칙은 "그런 순간은 하나만 담으세요"로 좁혀 초·중학생 장면에서 분명하고 따뜻하게, 고등학생 장면에서는 짧게 들어주고 챙기는 정도로 담담하게 두게 했다. #48에서 초등 온라인에만 더한 "서로 예의를 지키고 다정하게 답해 주는 편입니다" 1구는 #46·#48 비교에서 초등 온라인 최상위 보기를 상대적으로 올리는 방향으로만 작동해 남겼다. (2) **고등 가정 한 단계 낮추기**: "한 사람의 인격으로 대해 주고 … 끝까지 경청하는 배려가 살아 있습니다"를 "학업·진로 이야기가 앞서고 대화가 짧은 편이지만, 꼭 필요할 때는 부모가 그 학생의 이야기를 들어주고 챙겨 주는 정도의 배려는 남아 있습니다"로 바꾸고, 작성 원칙의 같은 문장도 "고등학생도 꼭 필요할 때는 부모와 교사가 이야기를 들어주고 챙겨 주는 정도의 배려는 남아 있는 수준"으로 낮췄다. 부정 어휘("무시"·"함부로"·"말을 끊")는 계속 0건. (3) **마찰 학교급 분산**: `scene_friction_plan(personas, batch_size)`를 더해 패널 전체 기준으로 묶음별 배정 자리를 한 번 계산한다 — 배정 묶음 안에서 아직 가장 적게 배정된 학교급을 고르고, 같은 학교급 안에서는 자리를 돌린다. `build_scene_prompt(..., friction_slot=)`·`scene_friction_block(..., slot=, school_level=)`이 그 자리를 받아 블록에 학교급을 함께 적는다. 배정 학생의 마찰은 "무엇을 두고 누가 어떤 말투로 대했는지"와 "요즘 되풀이되는 잔소리" 같은 빈도가 드러나게 한두 문장 안에서 구체화하되 강도는 가볍게 두고 배정된 10% 학생에게만 한정한다. `core/strategies.py`의 `GenerationContext`에 `youth_panel`·`friction_slots`를 더하고 `_attach_youth_scenes`가 계획의 자리를 넘기며, `core/services.py`가 청소년 패널 샘플링 직후 계획을 한 번 계산한다(결정적이라 재개 시 장면 캐시 키 일치).
  - 마찰 주기 10%는 유지 — `YOUTH_SCENE_FRICTION_PERIOD = 2` 그대로(60명·배치 다섯이면 6명), 배정 없는 묶음은 전원 평온.
  - `config.py`: `YOUTH_PROMPT_VARIANTS["SA"]` 라벨을 `A + 학년별 장면(v8)·마찰 10% 보정 2단계`로만 갱신(4단계 캡션·5단계 메타가 이 값을 읽는다).
  - 무변경: `YOUTH_PROMPT_SCENE_GEN_S`(동결본)·`YOUTH_PROMPT_A`·`YOUTH_PROMPT_SHARED`·`YOUTH_PROMPT_B`·`YOUTH_PROMPT_C_SCENE`·`YOUTH_PROMPT_SCENE_USE`·`YOUTH_PROMPT_S_SCENE_USE`·`YOUTH_PROMPT_BLOCKS`·성인 경로·`app.py`. 워크트리(`8c4916c`) 비교로 2단계 블록 SHA `off`·`A`·`B`·`C`·`S`·`SA` **전부 동일**, 1단계는 `S` **바이트 동일**(`c6c4d293…`), `SCENE_GEN`만 변경을 확인했다.
  - 새 문구는 숫자 0건·보기 라벨 0건(누설 가드 유지), 업체명 리터럴 없음.
  - 테스트: T-S17(강도 문구 갱신)·T-S20b(한두 문장)·T-S21b(배정 묶음이 학교급을 함께 지목)·T-S24(고등 문장 낮춤)·T-S25(학교 원칙 제거·고등 낮춤) 갱신, T-S26(긍정 지시 가정 한정·고등 문장 낮춤·마찰 구체화)·T-S27(마찰 계획이 세 학교급에 각 두 명·10%·결정성·블록 학교급 표기·빈 패널) 신규. 전체 스위트 **955 passed + 1 failed** — 실패는 기존 `test_extract_distribution_close_to_original`(`data/extract_metrics.json` 미포함, 베이스 `8c4916c`에서도 동일). 신규 실패 0.
  - 미검증: 효과는 머지 후 라이브 `?ypv=SA` 60명 1회로 사전 등록 규칙(A 기준선) 판정해야 한다.
  - 범위 밖: 사전 등록 규칙 재개 여부, PR #37·#41·#43·#45·#47·#49 되돌림 여부, 기본 조 선택은 이사님 결정 사항이라 이 PR에 섞지 않았다.

- **청소년 장면 1단계 — 고등 부정 프레임 제거·상위 보기 상향·온라인 순서 보정 (2026-11-30, 이슈 #48, 브랜치 `pickle/48`)**
  - 배경: 직전 실행(#46)은 60명 미리보기 세 지표를 처음으로 전부 통과했고 학교 축의 학교급 방향도 복구했지만 세 가지를 남겼다(진단 수치는 저장소 밖 기준 파일에만 둔다). (1) 고등 과냉을 완화하려고 넣은 "무시하거나 함부로 대하지 않고"·"말을 끊거나 무시하지 않고" 같은 부정 서술이 가정·학교 문항의 부정 보기를 함께 끌어올린 것으로 보인다. (2) 가정·학교 문항의 최상위 보기가 실측보다 낮게 남아 효과선이 세 실행 연속 정체했다. (3) 온라인 서술을 손대지 않은 실행에서 초등의 온라인 경험이 중·고등보다 차갑게 읽혀 축의 학교급 순서가 뒤집혔다.
  - `core/youth_prompt.py` `YOUTH_PROMPT_SCENE_GEN`만 수정 — (1) **고등 부정 프레임 제거 → 긍정 서술만**: 작성 원칙의 "무시하거나 함부로 대하지 않고 기본적인 예의와 배려는 남아 있는 수준"을 "한 사람의 인격으로 대해 주고, 힘들어할 때는 먼저 알아봐 주고 챙겨 주며, 하는 이야기를 끝까지 경청하는 배려가 살아 있는 수준"으로 바꾸고, 고등학교 가정 서술의 "말을 끊거나 무시하지 않고" 문장을 "학업·진로 이야기가 앞서지만 힘들 때는 부모가 먼저 알아봐 주고 챙겨 주며, 한 사람의 인격으로 대해 주고 경청하는 배려가 살아 있습니다"로 교체했다. 본문에서 "무시"·"함부로"·"말을 끊" 0건. (2) **상위 보기 상향**: 가정·학교 장면마다 인정받고 한 사람으로 대해 주는 긍정 경험을 하나 이상 구체적으로 넣으라는 원칙 2줄(가정 — 말을 끝까지 듣고 고개를 끄덕이며 받아 주기·의견을 물어 함께 정하기·힘들어하면 먼저 알아봐 주기, 대화가 짧은 고등 장면에도 분명히 / 학교 — 말을 들어주고 잘한 점을 알아봐 주기, 초등 장면은 더 따뜻하게)을 더했다. 학교급이 올라갈수록 옅어지는 기존 방향(초 > 중 > 고)과 중등 가정 축은 그대로다. (3) **온라인 순서 보정**: 초등학교 온라인 서술에 "주고받는 말에 서로 예의를 지키고 다정하게 답해 주는 편입니다"를 더하고 중·고등 온라인 서술은 손대지 않았다.
  - 마찰 배정 10%는 유지 — `YOUTH_SCENE_FRICTION_PERIOD = 2` 그대로. 배정 자리 회전·첫 번째 학생 제외·결정성도 그대로다.
  - `config.py`: `YOUTH_PROMPT_VARIANTS["SA"]` 라벨을 `A + 학년별 장면(v7)·마찰 10% 보정 2단계`로만 갱신(4단계 캡션·5단계 메타가 이 값을 읽는다).
  - 무변경: `YOUTH_PROMPT_SCENE_GEN_S`(동결본)·`YOUTH_PROMPT_A`·`YOUTH_PROMPT_SHARED`·`YOUTH_PROMPT_B`·`YOUTH_PROMPT_C_SCENE`·`YOUTH_PROMPT_SCENE_USE`·`YOUTH_PROMPT_S_SCENE_USE`·`YOUTH_PROMPT_BLOCKS`·`YOUTH_SCENE_VARIANTS`·`scene_friction_slot`·`scene_friction_block`·성인 경로·`app.py`. 워크트리(`5dff61a`) 비교로 2단계 프롬프트 SHA `off`·`A`·`B`·`C`·`S`·`SA` **전부 동일**, 1단계는 `S` **바이트 동일**·`SA`만 변경을 확인했다.
  - 새 문구는 숫자 0건·보기 라벨 0건(누설 가드 유지), 업체명 리터럴 없음.
  - 테스트: T-S24에서 부정 서술 어서션을 긍정 서술로 교체하고, T-S25 신규 — 부정 어휘 0건·긍정 서술 존재·가정/학교 긍정 경험 원칙 2줄·학교급 방향 유지·고등 학교 축 유지·초등 온라인 예의 서술과 중·고등 불변. 전체 스위트 **953 passed + 1 failed** — 실패는 기존 `test_extract_distribution_close_to_original`(`data/extract_metrics.json` 미포함, 베이스 `5dff61a`에서도 동일). 신규 실패 0. `py_compile` 통과.
  - 미검증: 효과는 머지 후 라이브 `?ypv=SA` 60명 1회로 사전 등록 규칙(A 기준선) 판정해야 한다.
  - 범위 밖: 사전 등록 규칙 재개 여부, PR #37·#41·#43·#45·#47 되돌림 여부, 기본 조 선택은 이사님 결정 사항이라 이 PR에 섞지 않았다.

- **청소년 장면 1단계 — 중학교 학교 서술 누르기 + 고등 과냉 완화 (2026-11-30, 이슈 #46, 브랜치 `pickle/46`)**
  - 배경: 직전 실행(#44)에서 정확도는 회복하고 가정 축의 학교급 방향(D4)이 처음으로 초 > 중 > 고가 됐지만 두 부작용이 남았다(진단 수치는 저장소 밖 기준 파일에만 둔다). (1) 가정 축을 살리려고 넣은 중학교 학교 서술("손을 들면 들어주고 잘한 점을 짚어 준다")이 초등과 겹쳐 학교 축(D5)에서 중학생이 초등을 넘었고, 학교 문항의 최상위 보기가 실측 1순위가 아니라 그 위 보기로 쏠렸다. (2) 고등학생을 "가장 차갑게" 강조한 톤이 거리감이 아니라 수준까지 끌어내려 세 학교급 가운데 가장 낮아졌다(실측은 세 학교급이 고르다).
  - `core/youth_prompt.py` `YOUTH_PROMPT_SCENE_GEN` 두 곳만 수정 — (1) **중학교 학교 서술만 누르기**: "교사가 진도와 규칙을 앞세워 지시" + "그래도 손을 들면 들어주고 잘한 점을 짚어 주는 일이 있습니다"를 "교칙과 수행평가·성적 기준을 분명히 밝히고 그 기준에 맞춰 지도" + "손을 들어 말할 수는 있지만 받아들여지는 것은 기준과 결과에 달려 있어, 초등학교처럼 다정하게 칭찬하고 격려해 주는 자리는 줄어듭니다"로 바꿨다. 가정 축의 부모 서술(하루를 물어보고 들어주고 달래 주기)은 그대로 두었다. (2) **고등 과냉 완화**: 작성 원칙의 "가장 서운한 쪽" 최상급을 "서운함이 잦은 쪽"으로 낮추고, "옅어지는 것은 다정함이지 사람으로서의 배려가 아니다 — 고등학생도 부모와 교사가 무시하거나 함부로 대하지 않고 기본적인 예의와 배려는 남아 있는 수준으로 쓰세요" 1줄을 더했다. `[학교급·학년별 생활 맥락]` 고등학교 가정 서술에 "가족은 그 학생의 말을 끊거나 무시하지 않고, 힘들어하면 알아봐 주고 챙기는 마음이 말투에 드러나는 편입니다" 1문장을 더했다. 고등학교 학교 서술(성적·진학 중심)은 그대로다.
  - 마찰 배정 10%는 유지 — `YOUTH_SCENE_FRICTION_PERIOD = 2` 그대로. 배정 자리 회전·첫 번째 학생 제외·결정성도 그대로다.
  - `config.py`: `YOUTH_PROMPT_VARIANTS["SA"]` 라벨을 `A + 학년별 장면(v6)·마찰 10% 보정 2단계`로만 갱신(4단계 캡션·5단계 메타가 이 값을 읽는다).
  - 무변경: `YOUTH_PROMPT_SCENE_GEN_S`(동결본)·`YOUTH_PROMPT_A`·`YOUTH_PROMPT_SHARED`·`YOUTH_PROMPT_B`·`YOUTH_PROMPT_C_SCENE`·`YOUTH_PROMPT_SCENE_USE`·`YOUTH_PROMPT_S_SCENE_USE`·`YOUTH_PROMPT_BLOCKS`·`YOUTH_SCENE_VARIANTS`·`scene_friction_slot`·`scene_friction_block`·성인 경로·`app.py`. 워크트리(`9102308`) 비교로 2단계 프롬프트 SHA `off`·`A`·`B`·`C`·`S`·`SA` **전부 동일**, 1단계는 `S` **바이트 동일**·`SA`만 변경을 확인했다.
  - 새 문구는 숫자 0건·보기 라벨 0건(누설 가드 유지), 업체명 리터럴 없음.
  - 테스트: T-S24 신규 — 원칙에 최상급 부재·"옅어지는 것은 다정함이지"·"무시하거나 함부로 대하지 않고" 존재, 중등 학교 축에서 초등과 겹치는 따뜻한 문구 부재와 기준·규칙 중심 서술 존재, 중등 가정 축 따뜻함 유지, 고등의 무시하지 않음·기본 배려와 학교 축 유지. 전체 스위트 **952 passed + 1 failed** — 실패는 기존 `test_extract_distribution_close_to_original`(`data/extract_metrics.json` 미포함, 베이스에서도 동일). 신규 실패 0. `py_compile` 통과.
  - 미검증: 효과는 머지 후 라이브 `?ypv=SA` 60명 1회로 사전 등록 규칙(A 기준선) 판정해야 한다.
  - 범위 밖: 사전 등록 규칙 재개 여부, PR #37·#41·#43·#45 되돌림 여부, 기본 조 선택은 이사님 결정 사항이라 이 PR에 섞지 않았다.

- **청소년 장면 1단계 — 마찰 배정 10% 상수와 학교급 서술 재배분 (2026-11-30, 이슈 #44, 브랜치 `pickle/44`)**
  - 배경: 직전 실행(#42)에서 두 손잡이 가운데 마찰 배정은 의도한 비율로 작동했으나(비율 문구 → 0 수렴, 명시 배정 → 의도한 비율) 두 가지가 남았다(진단 수치는 저장소 밖 설계 문서에만 둔다). (1) 묶음마다 한 명(20%) 배정은 부모의 말·태도를 묻는 문항을 실측 가까이 옮긴 대신 마찰을 받은 학생의 가정·학교 긍정 꼬리를 함께 깎아 정확도와 최상위 보기 평균을 내렸다. (2) 가정 축의 학교급 방향이 아직 뒤집혀 중학교가 고등학교보다 차갑게 읽혔고, 세 학교급 모두 실측보다 아래였다.
  - `core/youth_prompt.py`: `YOUTH_SCENE_FRICTION_PERIOD`를 1 → **2**로 바꿔 두 묶음에 한 번(배치 다섯 기준 10%, 60명이면 6명)만 배정한다. 배정 없는 묶음은 전원 마찰 없이 평온하게 쓰라는 블록이 붙는다(배정 자리 회전·첫 번째 제외 규칙은 그대로 — 무작위를 쓰지 않아 재개 시 장면 캐시 키도 일치).
  - `YOUTH_PROMPT_SCENE_GEN` 학교급 서술 재배분 — 작성 원칙의 방향 1줄을 세 학교급으로 풀어 쓰고 "중학생을 고등학생보다 차갑게 그리지 마세요"·"세 학교급 모두 가족이 그 학생을 아끼고 챙긴다는 바탕" 2구를 더했다. 초등 가정은 묻고 끝까지 듣고 칭찬하고 함께 정하고 달래 주는 쪽으로 더 따뜻하게, 중등 가정은 잔소리·확인·지시가 늘어도 부모가 아직 하루를 물어보고 들어주고 달래 주는 쪽으로 부드럽게 조정했고(고등보다 차갑지 않게), 고등 가정은 대화가 세 학교급 가운데 가장 짧고 기대·간섭이 앞서며 가족의 챙김이 성적·진로에 집중되는 쪽으로 유지했다. 학교 서술도 초등(묻고 격려·잘한 점 짚기) / 중등(지시가 늘어도 손을 들면 들어주고 잘한 점 짚기) / 고등(성적·진학 기준) 순서를 유지했다. 온라인 서술은 방향이 맞았으므로 그대로다.
  - `config.py`: `YOUTH_PROMPT_VARIANTS["SA"]` 라벨을 `A + 학년별 장면·마찰 10% 보정 2단계`로만 갱신(4단계 캡션·5단계 메타가 이 값을 읽는다).
  - 무변경: `YOUTH_PROMPT_SCENE_GEN_S`(동결본)·`YOUTH_PROMPT_A`·`YOUTH_PROMPT_SHARED`·`YOUTH_PROMPT_B`·`YOUTH_PROMPT_C_SCENE`·`YOUTH_PROMPT_SCENE_USE`·`YOUTH_PROMPT_S_SCENE_USE`·`YOUTH_PROMPT_BLOCKS`·`YOUTH_SCENE_VARIANTS`·성인 경로·`app.py`·`build_checkpoint_fingerprint`. 워크트리(`32d70e8`) 비교로 2단계 프롬프트 SHA `off`·`A`·`B`·`C`·`S`·`SA` **전부 동일**, 1단계는 `S` **바이트 동일**·`SA`만 변경을 확인했다.
  - 테스트: T-S20을 주기 2(12묶음 중 6묶음·배정 없는 묶음은 전원 평온)에 맞게 갱신, T-S21b를 3묶음(배정·비배정·배정)으로 고쳐 실행 경로가 묶음 순서를 넘기는지 확인, T-S22(배정 주기 10%·자리 회전 유지)·T-S23(초 따뜻함 상향·중등은 고등보다 부드럽게·#42의 차가운 중등 문구 부재) 신규. 전체 스위트 **951 passed + 1 failed** — 실패는 기존 `test_extract_distribution_close_to_original`(`data/extract_metrics.json` 미포함, 베이스에서도 동일). 신규 실패 0. `py_compile` 통과.
  - 미검증: 효과는 머지 후 라이브 `?ypv=SA` 60명(24콜) 1회로 사전 등록 규칙(A 기준선) 판정해야 한다.
  - 범위 밖: 사전 등록 규칙 재개 여부, PR #37·#41·#43 되돌림 여부, v3(정확도 최고)와 v4(안전선·Q4 최고) 중 기본 조 선택은 이사님 결정 사항이라 이 PR에 섞지 않았다.

- **청소년 장면 1단계 — 학교급별 대접 방향 교정 + 묶음 내 마찰 명시 배정 (2026-11-30, 이슈 #42, 브랜치 `pickle/42`)**
  - 배경: 직전 실행(#40)에서 정확도는 크게 올랐으나 손잡이 두 개가 남았다(진단 수치는 저장소 밖 설계 문서에만 둔다). (1) 학년·학교급 템플릿으로 장면은 갈렸고 온라인 축은 기대 방향을 맞췄지만 가정·학교 축은 반대 부호로 기울었다 — 고등학교를 "스스로 정하는 일이 늘고 진로를 함께 정한다"로, 초등학교를 "가족이 정해 주는 일이 많다"로 적어 분포 단계가 자율성 낮음 = 대접 낮음으로 읽은 것으로 보인다. (2) 마찰을 "다섯 명에 한 명을 넘지 않게, 대개는 한 명도 없게"라는 비율 문구로 적은 실행에서 마찰이 든 장면이 0건이 됐다 — 비율을 문구로 흘리면 0으로 수렴한다.
  - `core/youth_prompt.py` `YOUTH_PROMPT_SCENE_GEN` 재작성 두 축 — (1) **학교급별 대접 방향 교정**: 작성 원칙에 "가정과 학교에서 말을 들어주고 한 사람으로 대해 주는 느낌은 학교급이 올라갈수록 옅어진다" 1줄과 "스스로 정하는 일의 많고 적음으로 이 느낌을 정하지 말 것" 1줄을 넣고, `[학교급·학년별 생활 맥락]`의 초등(끝까지 듣고 되받아 주기·칭찬·격려) / 중등(대화가 줄고 잔소리·확인과 지시가 늘어남) / 고등(대화가 짧고 성적·진학 이야기와 기대·간섭, 교사도 진학 기준) 서술을 다시 썼다. 온라인 서술은 방향이 맞았으므로 유지. (2) **묶음 내 마찰 명시 배정**: 비율 문구를 없애고 "어느 학생의 장면에 마찰을 넣을지는 [묶음 내 마찰 배정]이 정한다"로 바꿨으며, 배정 블록이 지목한 학생 한 명에게만 가벼운 마찰(잔소리 한 번·짧은 다툼·서운한 말 한마디, 한 문장 이내)을 넣고 나머지는 마찰·갈등·언성 없이 평온하게 쓰라고 명시한다.
  - `scene_friction_slot(batch_index, batch_size)` 신설 — 묶음 번호로 배정 학생을 **결정적으로** 계산한다. 첫 번째 학생은 쓰지 않고(목록 맨 앞에 마찰이 몰리지 않게) 두 번째부터 자리를 회전하며, `YOUTH_SCENE_FRICTION_PERIOD`(현재 1)로 배정 간격을 둔다. 60명·배치 5명이면 12묶음 → 12명(20%)이 정확히 1명씩 마찰을 갖는다. 무작위를 쓰지 않아 재개해도 같은 프롬프트(장면 캐시 키 일치)다.
  - `scene_friction_block(batch_index, batch_size)` 신설 — `[묶음 내 마찰 배정]` 블록 본문. 서수는 "두 번째"처럼 숫자 없이 적어 프롬프트 누설 가드(숫자 0건)와 `^\d+\.` 프로필 줄 탐지를 흔들지 않는다.
  - `build_scene_prompt(personas, variant="SA", batch_index=0)` — `SA`에만 배정 블록을 덧붙이고, `S` 동결본 프롬프트는 **바이트 동일**로 유지한다.
  - `core/strategies.py`: `GenerationContext.batch_index`(기본 0) 신설, `_attach_youth_scenes`가 `build_scene_prompt(..., ctx.batch_index)`로 넘긴다. `core/services.py`: 배치 루프 진입에서 `ctx.batch_index = b` 1줄(재개 재생성도 같은 값).
  - `config.py`: `YOUTH_PROMPT_VARIANTS["SA"] = "A + 학년별 장면·마찰 보정 2단계"`로 라벨만 갱신(4단계 캡션·5단계 메타가 이 값을 읽는다).
  - 무변경: `YOUTH_PROMPT_A`·`YOUTH_PROMPT_SHARED`·`YOUTH_PROMPT_B`·`YOUTH_PROMPT_C_SCENE`·`YOUTH_PROMPT_SCENE_USE`·`YOUTH_PROMPT_S_SCENE_USE`·`YOUTH_PROMPT_BLOCKS`·`YOUTH_SCENE_VARIANTS`·성인 경로·`app.py`·`build_checkpoint_fingerprint`. 워크트리 비교로 `off`·`A`·`B`·`C`·`S`·`SA`의 **2단계 프롬프트 SHA 전부 동일**, 1단계 프롬프트는 `S` 동일·`SA`만 변경을 확인했다.
  - 테스트: T-S17을 배정 취지로 갱신(비율 어구 부재·배정 블록 참조), T-S19(학교급 대접 방향 문구), T-S20/T-S20b(배정 결정성·자리 회전·첫 번째 제외·숫자 0건), T-S21/T-S21b(`S` 바이트 동일·`SA`만 배정 블록·실행 경로가 묶음 순서를 넘겨 묶음마다 자리가 바뀜). 전체 스위트 **949 passed + 1 failed** — 실패는 기존 `test_extract_distribution_close_to_original`(`data/extract_metrics.json` 미포함, 베이스 `af0bce5`에서도 동일). 신규 실패 0. `py_compile` 통과.
  - 미검증: 효과는 머지 후 라이브 `?ypv=SA` 60명(24콜) 1회로 사전 등록 규칙(A 기준선) 판정해야 한다.
  - 범위 밖: 사전 등록 규칙 재개 여부, PR #37·#41 되돌림 여부는 이사님 결정 사항이라 이 PR에 섞지 않았다.

- **청소년 장면 1단계 — 학교급·학년 생활 맥락 템플릿 + 마찰 빈도·강도 절제 (2026-11-30, 이슈 #40, 브랜치 `pickle/40`)**
  - 배경: 장면 2단계 60명 실행 두 번과 A 블록 제거 교차 한 번에서 세 가지가 확인됐다(진단 수치는 저장소 밖 설계 문서에만 둔다). (1) 장면→분포 채널은 작동한다 — 일상 마찰 어휘가 든 장면이 늘면 부모의 말·태도를 묻는 문항의 최하위 보기가 줄고 가정 관련 최상위 보기가 함께 내려간다. (2) 이슈 #36의 "일상 마찰은 흔한 경험" 문구는 **과보정**이었다 — 전 학생에게 마찰을 쓰게 만들어 마찰이 0이던 실행과 반대 방향으로 지표를 밀어냈다. (3) 학교급 축은 장면 수준에서 갈려도 분포로 넘어오지 않았다 — 1단계 지침이 "초·중·고의 하루 구조가 다르다" 한 줄뿐이라 장면이 가정·학교·온라인에서의 경험 차이로 구체화되지 않았다.
  - `core/youth_prompt.py` `YOUTH_PROMPT_SCENE_GEN` 재작성 — (1) `[학교급·학년별 생활 맥락]` 절 신설: 초등학교·중학교·고등학교 각각의 등하교·수업·방과후·저녁 구조와, 가정(말을 듣는 방식·스스로 정하는 일·가족이 함께 정하는 일에 의견이 반영되는지), 학교(교사의 지시와 의견 요청·친구 관계·맡은 역할), 온라인(주고받는 말·자기 생각 표시·그 자리에서 말이 다뤄지는 방식)을 적고, 같은 학교급 안에서도 학년 단계(중간/마지막, 초반/마지막)를 따로 적었다. 템플릿을 그대로 옮기지 말고 학생 조건에 맞게 바꾸라는 1줄을 더해 학교급 안 개인차가 죽지 않게 했다. (2) 마찰은 **드문 일**로 되돌렸다 — "가정의 마찰은 흔한 일이 아닙니다. 학생 대부분은 마찰 없이 지나가고, 다섯 명을 한 묶음으로 볼 때 마찰이 드러나는 학생은 한 명을 넘지 않게, 대개는 한 명도 없게 쓰세요" + 강도는 가벼운 잔소리·짧은 다툼·서운함 수준, 공격적 언행으로 키우지 말 것. 극단 사건 창작 금지는 유지.
  - `YOUTH_PROMPT_SCENE_GEN_S` 신설 — `S`(이슈 #38 교차 진단)는 실행 재현을 위해 1단계 문구를 **바이트 동일**하게 동결한다. `scene_gen_text(variant)`가 `S`만 동결본을, 나머지 장면 변형(`SA`)은 현행 본문을 고른다. `build_scene_prompt(personas, variant="SA")`로 변형을 받고, `core/strategies._attach_youth_scenes`가 `ctx.youth_prompt_variant`를 넘긴다(호출부 1줄).
  - `YOUTH_PROMPT_SCENE_USE` 1줄 추가 — 장면에 적힌 학교급·학년의 생활 조건을 문항마다 확인해 "그 조건이 다른 학생과 같은 분포가 되지 않게" 하라는 문장. A 블록·A와의 화해 문구는 그대로다. `YOUTH_PROMPT_S_SCENE_USE`는 건드리지 않았다.
  - 무변경: `YOUTH_PROMPT_A`·`YOUTH_PROMPT_SHARED`·`YOUTH_PROMPT_B`·`YOUTH_PROMPT_C_SCENE`·`YOUTH_PROMPT_S_SCENE_USE`·`YOUTH_PROMPT_BLOCKS`·`YOUTH_SCENE_VARIANTS`·성인 경로·`core/services.py`·`app.py`·`build_checkpoint_fingerprint`. `?ypv=off`·`?ypv=A`·성인 프롬프트는 바이트 동일, `?ypv=S` 프롬프트도 바이트 동일(동결본). 새 문구는 숫자 0건·보기 라벨 0건·판정 용어 0건(금지 토큰 `존중`·`참여` 포함 회피).
  - `config.py`: `YOUTH_PROMPT_VARIANTS["SA"] = "A + 학년별 장면 템플릿 2단계"`로 라벨만 갱신(4단계 캡션·5단계 메타가 이 값을 읽는다).
  - 테스트: `tests/test_youth_prompt.py` — T-S11을 절제 취지로 갱신, T-S16(세 학교급·학년 단계·세 생활 축·템플릿 복사 금지), T-S17(마찰 빈도·강도 절제 문구 존재 + `흔한 경험입니다`·`빼지 마세요` 부재), T-S18(`S` 동결본 SHA256 고정·`SA`와 분리·변형별 본문 선택), T-S18b(실행 경로에서 `SA`는 새 본문, `S`는 동결본). 테스트 헬퍼 `SceneAwareLLM`이 두 본문을 모두 장면 프롬프트로 인식하게 고쳤다. 전체 스위트 **944 passed + 1 failed** — 실패는 기존 `test_extract_distribution_close_to_original`(`data/extract_metrics.json` 미포함, 베이스 `b2fd64b`에서도 동일). `py_compile` 통과.
  - 미검증: 효과는 머지 후 라이브 `?ypv=SA` 60명(24콜) 1회로 사전 등록 규칙(A 기준선) 판정해야 한다.
  - 범위 밖: 사전 등록 규칙 재개 여부는 이사님 승인 사항이라 이 PR에 섞지 않았다.
  - 배포: 머지 후 Streamlit Cloud 자동 재배포가 걸리지 않아(4단계 캡션 라벨이 옛 값) 빈 커밋에 이어 이 문서 커밋으로 재배포를 다시 트리거했다. 코드 변경은 없다.

- **청소년 장면 2단계 A 블록 제거 교차 변형(`S`) — `?ypv=S` 진단 조 (2026-11-30, 이슈 #38, 브랜치 `pickle/38`)**
  - 배경: 장면 2단계(`SA`, 이슈 #34)는 A 블록을 유지한 채 장면 근거를 더하므로, 장면 자체의 효과와 A 블록(“프로필에 없는 집단 사정을 미리 전제하지 말 것”)의 간섭을 분리할 수 없다. 설계서(저장소 밖) §5 이동 순서 2번이 **A 블록만 제거한 `S` 교차**로 원인을 분리하라고 정했다. 진단 수치는 저장소 밖 설계 문서에만 둔다.
  - `core/youth_prompt.py`: `YOUTH_PROMPT_S_SCENE_USE` 신설 — `SA`의 장면 근거 사용 블록에서 **A와의 화해 문구만 빼고**(A가 없으면 “앞에서 전제 금지를 말했다”는 참조가 성립하지 않는다) “장면에 적힌 경험을 먼저 확인”과 “일반 인상으로 채우지 말 것” 두 줄을 남겼다. `YOUTH_PROMPT_BLOCKS["S"] = SHARED + S_SCENE_USE`, `YOUTH_SCENE_VARIANTS = {"SA", "S"}` — 두 변형만 1단계 장면 호출·`장면` 열·2단계 메타가 켜진다. 공통 접두(SHARED)는 A/B/C/SA와 같이 유지해 `S`·`SA` 차이를 A 하나로 좁혔다. A·SA·성인 프롬프트 문자열은 **바이트 동일**.
  - `config.py`: `YOUTH_PROMPT_VARIANTS["S"] = "장면 2단계 (A 제거)"` 1줄. `app.py`의 `resolve_youth_prompt_variant`는 등록 목록에서 허용 값을 읽으므로 **코드 변경 없이 `?ypv=S`가 동작**한다.
  - `benchmarks/youth_ab_report.py`: `ARMS_ORDER`·`INTERVENTION_ORDER`에 `S` 추가, `SCENE_ARMS = ("SA", "S")`. `CROSS_ARMS = ("S",)` 신설 — `S`는 **교차 진단 조**이므로 안전선·병목선·미리보기는 같은 규칙으로 계산하되 `select()`(채택) 후보에서 빼고, 판정에 `교차 진단` 표시와 md 안내(“S만 보고 채택하지 않는다”)를 남긴다. 채택 후보가 교차 조뿐이면 선택 없음을 사유와 함께 남긴다.
  - 무변경: `core/services.py`·`core/strategies.py` 본문(장면 모드는 `is_scene_variant()`가 파생, 조 이름이 이미 체크포인트 지문 `youth_prompt_variant` 키로 들어간다), `app.py`, `build_checkpoint_fingerprint`, `_CHECKPOINT_VERSION`.
  - 테스트: `tests/test_youth_prompt.py`에 T-S12~T-S14 추가 — S 블록 = 공통 접두 + S 전용 장면 근거(A 본문·A 참조 0건), S와 SA의 공통 부분·차이(A 유무), `config` 등록·`"s"` 정규화, 배치당 장면 1콜 + 분포 1콜·`장면` 열·메타 라벨, A·SA 체크포인트를 S로 이어받지 않고 S는 자기를 이어받는다. 기존 변형 파라미터 목록에 `S` 추가. `tests/test_youth_ab_report.py`에 T-S15 추가 — S 인식·`교차 진단` 표시·선택 제외·md 문구, 교차 조만 있을 때 선택 없음. 전체 스위트 **940 passed + 1 failed** — 실패는 기존 `test_extract_distribution_close_to_original`(`data/extract_metrics.json` 미포함, 베이스 `5743640`에서도 동일). `py_compile` 통과.
  - 미검증: `S` 조의 실제 60명 실행(24콜)은 머지 후 라이브에서 `?ypv=S`로 1회 돌려 `A`·`SA`와 3자 비교해야 한다. 이번 범위는 이슈·구현·테스트·PR까지다.
  - 범위 밖: PR #37 되돌림, 브랜드 가드 단언 2건 제거는 이사님 결정 대기이므로 이 PR에 섞지 않았다.

- **청소년 장면 1단계 원칙 보완 — 일상적 마찰(잔소리·언성·무시·다툼) 허용 명시 (2026-11-30, 이슈 #36, 브랜치 `pickle/36`)**
  - 배경: 장면 2단계(이슈 #34, PR #35) 60명 SA 비교에서 긍정 문항은 개선됐으나, 부모의 말·태도를 묻는 문항의 최하위 보기가 기준선보다 과대해지고 꼬리가 사라지는 부작용이 나왔다(진단 수치는 저장소 밖 설계 문서에만 둔다). 원칙 "큰 사건을 지어내지 말 것"이 극단 사건뿐 아니라 가정 내 일상적 마찰까지 평탄화한 것으로 판단했다.
  - `core/youth_prompt.py` `YOUTH_PROMPT_SCENE_GEN` 작성 원칙만 최소 수정: (1) 큰 사건 목록에 폭력·학대를 더해 **극단 사건 창작 금지는 유지**, (2) 가정에서 잔소리를 듣거나 언성을 듣고, 말을 무시당하거나 사소하게 다투는 일은 **지어낸 사건이 아니라 흔한 경험이므로 장면에서 빼지 말라**는 1문장 추가, (3) 마찰의 정도·빈도는 학생 조건에 맞게 달리 적어 전원 동일 장면을 막는다. "프로필에 없는 사건을 만들지 말 것"은 "프로필에 없는 **큰** 사건"으로 좁혀 마찰 허용과 충돌하지 않게 했다.
  - 무변경: `YOUTH_PROMPT_A`·`YOUTH_PROMPT_SCENE_USE`·`YOUTH_PROMPT_BLOCKS`·성인 경로·`config.py`·`core/strategies.py`·`core/services.py`. 새 문구도 숫자 0건·보기 라벨 0건·판정 용어 0건.
  - 테스트: `tests/test_youth_prompt.py`에 T-S11 추가 — 극단 사건 금지 문구 유지(질병·이혼·전학), 일상적 마찰 토큰(잔소리·언성·무시·다투) 존재와 "빼지 마세요" 지시, 빈도 분화 문구 확인. 전체 스위트 **926 passed + 1 failed** — 실패는 기존 `test_extract_distribution_close_to_original`(`data/extract_metrics.json` 미포함, 베이스 `6129e3f`에서도 동일). `py_compile` 통과.
  - 미검증: 수정 문구의 실제 효과는 **머지 후 SA 60명 1회 재실행**(24콜)으로 기준선·직전 SA와 3자 비교해야 한다.

- **청소년 모드 장면 생성 2단계 — 배치 1콜 장면 생성 + 장면 근거 분포추출 (2026-11-30, 이슈 #34, 브랜치 `pickle/34`)**
  - 배경: A안(`?ypv=A`) 300명 검증에서 안전선·효과선은 통과했지만 판정선 3개 중 일부만 통과했고, 남은 오차가 특정 문항의 부정 꼬리와 학교급 축 반응 평준화에 몰려 있었다. 3.8-flash 60명에서도 개선이 없었으므로(=`모델 교체로는 안 됨`) 원인은 프롬프트 구조로 보고, 분포를 뽑기 전에 **그 학생의 하루 장면을 먼저 생성**해 프로필에 붙이는 2단계를 `SA` 변형으로 추가했다. 진단·실측 수치는 저장소 밖 설계 문서(`youth-2stage-scene-design.md`)에만 둔다.
  - `core/youth_prompt.py`: `YOUTH_PROMPT_SCENE_GEN`(1단계 작성 원칙 — 학교급·학년을 생활 조건으로 반영, 가정/학교/온라인 3장면, 큰 사건 창작 금지, 프로필 밖 정보 창작 금지, "설문에서 무엇을 답할지 쓰지 말 것", 2~3문장)·`YOUTH_PROMPT_SCENE_USE`(A 뒤에 붙는 화해 문구 1블록 — 장면은 이 학생 개인의 경험이므로 근거로 써도 되고, A의 '전제 금지'는 집단 평균을 상상하지 말라는 뜻)·`YOUTH_SCENE_VARIANTS`(=`{"SA"}`)·`YOUTH_PROMPT_BLOCKS["SA"]`(=`SHARED + A + SCENE_USE`, **A 블록은 한 글자도 고치지 않음**)·`build_scene_prompt(personas)`(프로필을 `학교급: … / 학년: …`처럼 축 이름과 함께 적어 학교급 축을 장면의 필수 조건으로 통과시킴)·`validate_scenes(parsed, n)`(개수·형식·빈 값·240자 상한·금지어 — 실측/정답/목표/비율/확률/보기 라벨)·`is_scene_variant()`. 문구는 숫자 0건·보기 라벨 0건(A/B/C와 같은 누설 가드).
  - `core/strategies.py`: `GenerationContext`에 `youth_scene_mode`·`batch_scene_map`·`scene_calls`·`scene_lengths`(메타 평균 길이 계측). 신규 `_attach_youth_scenes(ctx, personas, ptexts)` — **배치 1콜**(5명), `cached_generate` 경유라 장면 호출도 `ctx.cache`에 쌓이고 체크포인트 `replay_cache`에 실려 재개 시 완료 배치는 장면 콜까지 재호출 0, **rng 미소비**(재개 난수 순서 불변), 형식 위반은 `_call_with_retry`로 3회 재시도 후 **예외(조용한 폴백 없음)**. 분포추출 `generate()`의 `ptexts` 직후 1블록 분기 — 조건부·정치블록·주관식·성인 경로는 미접촉.
  - `core/services.py`: `is_scene_variant()`로 `youth_scene_mode`를 파생해 ctx에 전달. 청소년 행에 `장면` 열을 **2단계 실행에서만** 추가(순서: 프로필 → 장면 → 문항). 5단계 메타 2줄(`2단계 장면: 사용`·`장면 호출 n회 · 평균 m자` — 재개 시 캐시 적중이면 0회로 보이는 것이 정상). `build_checkpoint_fingerprint`·`_CHECKPOINT_VERSION`·`app.py`는 **변경 없음** — 등록된 변형 `SA`가 이미 `youth_prompt_variant` 지문 키로 들어가 A 체크포인트 재개를 자동 차단한다.
  - `config.py`: `YOUTH_PROMPT_VARIANTS`에 `"SA": "A + 장면 2단계"`(캡션·메타가 같은 이름을 쓴다). `app.py`의 `resolve_youth_prompt_variant`는 등록 목록에서 허용 값을 읽으므로 `?ypv=SA`가 추가 코드 없이 동작한다.
  - `benchmarks/youth_ab_report.py`: `ARMS_ORDER`·`INTERVENTION_ORDER`에 `SA` 추가, `SCENE_ARMS` 신설. 기준선을 인자로 바꿀 수 있게 `--baseline`(기본 `off`, `off`가 없으면 `ARMS_ORDER`상 첫 조)과 `resolve_baseline()` 추가 — `off`는 더 이상 `--arms` 필수가 아니다(장면 A/B는 A 기준). 장면 조에만 **병목선 (d)(e)**(부정 2보기 합 평균이 기준선 대비 5%p 이상 감소 / Q1·Q2 MAE가 3%p 이상 감소)과 **60명 미리보기**(평균 MAE ≤5.0 · 평균 TVD ≤13.5 · 1순위 ≥4/5)를 걸고, 병목선만 탈락한 선택은 채택이 아니라 "1단계 문구 1회 수정 후 같은 조 1회 재실행"으로 명시한다. md에 `2-1. 장면 2단계 고유선` 절, xlsx 조 요약에 `병목선`·`60명 미리보기`·`기준선` 칸.
  - 테스트: `tests/test_youth_prompt.py`에 T-S1~T-S9 추가(성인·청소년 off 프롬프트 불변·성인 SHA 고정, SA 블록/1단계/2단계 숫자·금지어 0건 + SA=A+SCENE_USE, `is_scene_variant`, **배치당 장면 1콜+분포 1콜**, off/A/B/C는 장면 콜 0, 형식 오류 3회 재시도 후 예외·폴백 없음·JSON 오류 재시도, 장면 검증 8종, A↔SA 체크포인트 차단·SA 자기 재개, **세션 캐시를 비운 재개에서 완료 배치 장면+분포 재호출 0**, `장면` 열은 SA만·프로필 바로 뒤·A/off/성인 열 집합 불변, 1단계 프롬프트의 학교급·학년 응답자별 존재). `tests/test_youth_ab_report.py`는 조 순서·`off` 필수 계약을 새 기준선 규칙으로 갱신하고 SA 인식·`--baseline`·병목선 (d)(e)·미리보기·기준선 누락 예외 테스트를 추가. 전체 스위트 **925 passed + 1 failed** — 실패는 기존 `test_extract_distribution_close_to_original`(`data/extract_metrics.json` 미포함, 베이스 `origin/main` `2b8bfad`에서도 동일). `py_compile` 통과.
  - 미검증: 60명 A/B(36콜)와 300명 게이트는 **PR 머지·라이브 배포 후** 실행해야 한다(이번 범위는 이슈·구현·테스트·PR까지). 실제 모델의 장면 문구 품질·호출 수·소요는 라이브 실행에서 확인해야 한다.

## 2026-11-29

- **청소년 모드 중앙값 압착 완화 — A/B/C 프롬프트 변형 + A/B 리포트 도구 (2026-11-29, 이슈 #32, 브랜치 `pickle/32`)**
  - 배경: 1차 300명 검증(이슈 #17 도구)에서 4점 긍정 편포 문항의 최상위 보기 질량이 문항과 무관하게 비슷한 구간에 머물고, 중간 보기 질량이 문항별로 거의 같은 값으로 고정되는 현상이 확인됐다. 진단 수치는 저장소 밖 설계 문서(`youth-compression-mitigation-design.md`)에만 두고 코드·프롬프트·테스트에는 넣지 않는다. 원인 가설 4개(자기보고 겸손 편향·극단 상한·4점 척도 오독·부정 기저율 사전)는 문구 하나로 동시에 겨냥되지 않으므로 안을 나눠 A/B로 분리한다.
  - 신규 `core/youth_prompt.py`: `YOUTH_PROMPT_BLOCKS`(off는 빈 블록) — 공통 접두(프로필 축의 뜻) + A(자기보고 극단 허용)·B(척도 앵커·톤 보정)·C(A+B+장면 근거). `normalize_youth_prompt_variant()`·`youth_prompt_block()`·`is_experimental_youth_variant()`. 숫자 0건·보기 라벨 인용 0건·문항 유형 비의존 표현만 쓴다(같은 4점 문항이 파서 상태에 따라 single/likert로 들어오므로).
  - `config.py`: `YOUTH_PROMPT_VARIANTS`(off·A·B·C 표시 이름, 문구 본문은 youth_prompt.py)·`YOUTH_PROMPT_VARIANT_DEFAULT="off"`.
  - `core/strategies.py`: `GenerationContext.youth_prompt_variant`(기본 off) 추가, 신규 `build_dist_prompt(ctx, …)` — `_build_dist_prompt` 결과 뒤에 **청소년 모드 + 비-off일 때만** 빈 줄 하나를 두고 블록을 붙인다. 분포추출 경로(`DistributionElicitationStrategy.generate`)의 유일한 호출부를 이 함수로 교체. 조건부(앵커)·정치 블록 경로는 성인 전용이라 그대로 둔다.
  - `core/services.py`: `generate_responses(..., youth_prompt_variant="off")` — 모르는 값과 **성인 + 비-off**는 `ValueError`(조용한 누설·조 라벨 오염 금지). 5단계 메타에 `청소년 프롬프트 변형` 1줄(청소년일 때만, off도 남겨 기준선 조 실행을 확인). `build_checkpoint_fingerprint`는 `respondent_mode`·`youth_prompt_variant` 인자를 받되 **지문 dict에 키는 `youth` + 비-off일 때만** 넣는다 — 기존 성인·청소년(off) 체크포인트의 키 집합이 그대로라 이전 진행을 이어받는다. 다른 조의 체크포인트는 지문 불일치로 이어받지 않는다(조가 섞이면 라벨이 오염된다).
  - `app.py`: 4단계에서 `?ypv=` 쿼리 파라미터로 조를 고른다(`off` 기본, `A`·`B`·`C`). 청소년 모드에서만 유효하고 모르는 값·성인 모드 값은 `off`로 폴백하며 화면에 경고를 남긴다. 비-off면 "청소년 프롬프트 변형: A · 자기보고 극단 허용 (실험 — A/B 실행 전용)" 캡션. 생성 호출·재개 지문 양쪽에 같은 값을 넘긴다.
  - 신규 `benchmarks/youth_ab_report.py`: 4개 조 CSV + 설문지(+선택: 저장소 밖 기준값) → §5.4 지표(T·M·SD_top·부정 2보기 합·ΔMAE·보기 사용률·최대 집중·P1/P2·경제수준별 부정 합)와 §5.5 **사전 등록** 선택 규칙(안전선 a/b/c · 효과선 · 분화선 · 질서선 · 선택 · 애매 시 재실행 · 전부 실패 시 다음 지렛대)을 자동 산출해 md·xlsx(조 요약/문항별/분화/원자료 검사)를 만든다. 기준값·실측 수치는 인자로만 받고 코드에는 규칙(기준값)만 둔다. `--meta 조=파일`로 5단계 메타의 프롬프트 변형 표기를 읽어 조 이름과 대조하고, 다르면 경고한다(라벨링 사고 방지). 4점이 아닌 문항(5점 빈도형)의 '최상위/중간/부정 합'은 의미가 다르므로 계산하지 않고 비운다.
  - 성인 경로 무영향: 성인 프롬프트는 문자열 **바이트 동일**이며, fake LLM이 프롬프트를 무시해 프롬프트 변경을 잡지 못하는 `ADULT_GOLDEN_SHA256`와 별도로 **성인 프롬프트 문자열 SHA256 상수**를 테스트에 고정했다.
  - 테스트: 신규 `tests/test_youth_prompt.py` 31건 — 성인 프롬프트 바이트 동일·SHA 고정, 성인+비-off ValueError, 청소년 off 프롬프트 동일, A/B/C 블록 부착·숫자/금지어 0건, C=A+B+장면 구성, 변형 등록=config, 지문 키 집합 불변·비-off만 키 추가·조 간 체크포인트 차단·같은 조 재개, 캐시 키 분리, 메타 표기, 성인 골든 해시 불변. 신규 `tests/test_youth_ab_report.py` 20건 — 사전 등록 기준값, 입력 검증(off 필수·모르는 조·중복), T·M·SD·부정 합·퇴화·MAE 계산, 안전선 a/b/c·효과선·분화선·질서선(2/3+뒤집힘 0), 선택(최대 효과·동률 애매 시 재실행·전부 실패), 기준값 없을 때 안전선 (a) 미판정이 탈락 사유가 아님, 4시트 산출물, 메타 라벨 불일치 경고. 전체 스위트 **888 passed + 1 failed** — 실패는 기존 `test_extract_distribution_close_to_original`(`data/extract_metrics.json` 미포함, 베이스 `e368199`에서도 동일). `py_compile` 통과.
  - 도구 확인: 가짜 4조 CSV(조당 60행, 합성 난수)로 실행해 판정·선택·산출물(시트 4개)이 규칙대로 나오는 것을 확인했다. 이 출력은 도구 동작 확인용이며 판정 근거가 아니다(실측 수치가 들어가므로 저장소 밖에만 둔다).
  - 겹침: 이슈 #28(PR #30)·#29(PR #31)가 `core/services.py`·`app.py`·`UPDATE_LOG.md`를 먼저 건드렸으므로 **둘 다 머지된 `origin/main` `e368199` 위에서** 착수했다(`UPDATE_LOG.md` 충돌 없음).
  - 미검증: 4조 × 60명 A/B 실행은 라이브 앱에서 `?ypv=`로 조를 골라 해야 하고 무료 한도 때문에 다음 날로 나눈다. 300명 재검증과, 검증 후 실험 장치(`?ypv=` 분기·캡션·미선택 변형) 제거 PR은 이 PR 범위 밖이다.

- **설문 파서: 4점 척도 보기 보존 — 고정 5점 리커트 덮어쓰기 제거 (2026-11-29, 이슈 #28, 브랜치 `pickle/28`)**
  - 배경: 라이브 1단계에서 5문항 설문지(.docx)를 업로드했을 때 4점 척도 4문항이 "5점 리커트"로 인식됐다. 자동 인식 자체는 5/5 성공했으나 원문 보기 4개가 사라지고 5점 보기로 바뀌어, 원문 척도로 검증할 수 없었다(검증 때는 문항을 삭제하고 단일선택으로 수동 재입력). 원인은 두 곳 — ① `_parse_prompt()`의 유형 기준이 `likert: 5점 척도`로 고정돼 보기 4개짜리 척도도 likert로 분류되고, ② `LikertType.options_for()`가 `q["options"]`를 무시하고 `LIKERT_OPTIONS`(5점)를 반환해 원문 보기를 덮어썼다. 성인 설문에서도 4·6·7점 척도가 5점으로 왜곡될 수 있는 일반 결함이다.
  - 변경 ① `core/services.py` `_parse_prompt()`: likert 정의를 "척도형(리커트·빈도·정도) — 보기 개수가 곧 척도 점수(4개면 4점, 5개면 5점, 7개면 7점)"로 바꾸고, `options`에 원문 보기를 순서 그대로 넣도록 규칙 3을 신설(보기 개수를 늘리거나 줄이지 말 것, 원문에 없는 보기를 만들지 말 것, 문구 의역 금지). 분기·번호 제거 이하 규칙은 번호만 밀렸다.
  - 변경 ② `core/question_types.py` `LikertType`: `options_for()`가 원문 보기(2개 이상)가 있으면 그대로 반환하고, 없을 때만 `LIKERT_OPTIONS`로 폴백한다(직접 추가·구버전 데이터 하위 호환). `scale_points()`·`scale_label()` 신설로 `prompt_fragment()`가 실제 척도(예: "4점 리커트")와 원문 보기를 제시한다. 표시명 `5점 리커트` → `리커트 척도`, 문항 요약에 실제 척도 점수(`리커트 척도 · 4점`)를 붙이는 `QuestionType.summary_note()` 추가.
  - 변경 ③ `app.py`: 리커트 문항 편집 화면에 실제 척도 보기를 읽기 전용 캡션으로 표시(원문 보존 여부 즉시 확인). 저장 구조·편집 동작은 그대로. 파싱 알림에 `likert_without_options` 경고 추가 — 모델이 원문 보기를 못 준 척도형 문항은 5점으로 폴백하므로, 그 건수를 알려 원문과 다를 수 있음을 사용자에게 알린다.
  - 범위: `core/services.py`·`core/question_types.py`·`app.py`·신규 테스트. 응답 분포 해석(척도 극단 편향)과 기존 프로젝트 문항 마이그레이션은 범위 밖.
  - 테스트: `tests/test_likert_scale_preservation.py` 신규 17건(4·3·6·7점 보존, 5점 원문 문구 보존, 보기 없는 리커트의 5점 폴백, 단일·다중 불변, 프롬프트·요약 표기, 응답 샘플링이 원문 척도 밖으로 나가지 않음, 파서 프롬프트 규칙, `_clean_questions` 보존, .docx 추출 → 파싱 파이프라인 모킹 2건) 전부 통과. 전체 스위트 **834 passed + 1 failed**(기존 실패 `test_extract_distribution_close_to_original` — `data/extract_metrics.json` 미포함, 베이스 `main`과 동일). `py_compile` 통과. 실제 5문항 .docx를 추출·모킹 파싱해 4점 4문항이 `리커트 척도 · 4점`으로 보존되고 5점 빈도 문항은 `5점`으로 남는 것을 확인.
  - 미검증: 실제 모델의 응답 형태는 로컬에 API 키가 없어 미실측 — 배포 후 1단계 재업로드로 (a) 4점 척도 `options`가 원문 그대로 채워지는지, (b) `likert_without_options` 경고가 0인지 확인 필요.

- **배치 재개 응답 캐시 누락 수정 — 세션 중단 후 재개 시 완료 배치 LLM 재호출 0건 (2026-11-29, 이슈 #29, 브랜치 `pickle/29`)**
  - 배경: 라이브 300명(청소년 모드) 생성 도중 Streamlit 세션이 끊겨 체크포인트 27/60배치(135건)에서 재개했고, 재개 로그에 **"캐시 미커버 27건 LLM 재호출"**이 남았다. 4차 홀드아웃 47/60배치 재개에서는 94건이었다.
  - 원인(코드 확인): 재개 경로(replay-skip, `core/services.py` `if b < resume_from`)는 완료 배치를 같은 코드 경로로 다시 실행해 페르소나·전략의 난수 소비를 재현한다. 이때 LLM 응답은 `ctx.cache`(= 세션 상태 `gen_cache`)에서 오고, 없으면 다시 호출한다. 그런데 `gen_cache`는 **세션 전용**이다 — `PROJECT_STATE_KEYS`에 없고 프로젝트를 열 때 `store.set("gen_cache", {})`로 비워지며(앱 재시작·재로그인 시 소실), durable 체크포인트(`checkpoints` 시트·로컬 체크포인트 전용 파일)에는 실리지 않는다. 체크포인트만 durable이므로 세션이 끊긴 뒤 재개하면 캐시 커버리지가 **0**이 되어 완료 배치 **전부**가 미스가 된다 → 배치 수 × 전략 그룹 수만큼 재호출(27배치×1그룹=27건, 47배치×2그룹=94건). `cache_misses`가 "일부 누락"이 아니라 배치 수와 정확히 일치하는 것이 세션 캐시 소실의 지문이다.
  - 변경: ① `_make_checkpoint()`가 스냅샷에 `replay_cache`(프롬프트 해시 키 → LLM 원문 응답)를 함께 싣는다. ② `generate_responses()`가 재개 시 이를 `ctx.cache`에 `setdefault`로 선반영하고, 다음 스냅샷은 복원분 + 이번 실행에서 새로 만들어진 항목을 모두 이어받는다(앞 배치 커버리지가 다음 체크포인트에서 빠지면 그 뒤 재개에서 다시 재호출된다). ③ 프롬프트 **원문은 저장하지 않는다** — 재생성이 같은 프롬프트를 다시 만들어 해시 키(`md5(provider|model|prompt)`)만 맞으면 적중한다. ④ 응답 원문은 `zlib`+base64로 압축해 싣는다 — Sheets `checkpoints` 시트의 40,000자 청크·배치당 1회 쓰기(429 회피) 부담을 늘리지 않기 위함(측정: 변동 응답 60배치 = 원문 144KB → 28KB, 1청크; 체크포인트 전체 300행 포함 50KB·2청크). ⑤ 구 체크포인트(`replay_cache` 없음)와 손상·미지원 값은 빈 캐시로 무시하고 예전처럼 재개한다(재개를 막지 않는다). 체크포인트 버전은 올리지 않았다(필드 추가만이라 지문·구 체크포인트 호환 유지).
  - 범위: `core/services.py`(압축 헬퍼·체크포인트 스냅샷·재개 선반영·배치별 캐시 누적), `app.py` 4단계 주석 1곳, `tests/test_checkpoint_resume.py`. **①번(이슈 #28, PR #30)과 `core/services.py`·`app.py`·`UPDATE_LOG.md`가 겹치지만** #30은 `QuestionnaireService.question_summary`·파서 프롬프트(54행·2182~2308행)를, 이 PR은 체크포인트 블록(468~700행)·`GenerationService`(1030~1290행)을 건드려 `git merge-tree` 기준 코드 파일은 자동 병합되고 **UPDATE_LOG.md만 충돌**한다(같은 날짜 구역 맨 위에 둘 다 항목을 추가). 둘 중 나중에 머지되는 쪽이 UPDATE_LOG의 두 항목을 모두 남기면 된다. 이 PR이 나중에 머지되는 쪽이라 `origin/main` `a3a5d83` 위로 리베이스하며 `UPDATE_LOG.md` 충돌을 두 항목(#30·#31) 유지로 해소했다.
  - 테스트: 전체 스위트 **837 passed + 1 failed**(PR #30 머지 후 `origin/main` `a3a5d83` 위로 리베이스한 상태 기준; 기존 실패 `test_extract_distribution_close_to_original` — `data/extract_metrics.json` 미포함, 베이스에서도 동일). 신규 3건 — 세션 캐시를 완전히 비운 재개(세션 중단 재현)에서 완료 배치 LLM 재호출 **0건**·`cache_misses == 0`·행 단위 동일, durable JSON 직렬화 왕복 후에도 캐시 복원, 압축 왕복·손상 내성. 기존 "캐시가 비면 재호출" 테스트는 4-B(구 체크포인트 경로)로 이름·의도만 바꿔 유지.
  - 미검증: 라이브 실측은 배포 후 다음 재개에서 확인해야 한다(재개 완료 문구에서 "캐시 미커버 N건"이 사라지고 재개 소요 시간이 줄어드는지).

- **청소년 판정 도구 — 5문항 MAE·TVD·1순위·방향·앵커 (2026-11-29, 이슈 #17, 브랜치 `pickle/17`)**
  - 배경: 청소년 모드(#15 코어·#16 배선) 결과를 2024 아동·청소년 인권실태조사 5문항 실측 분포와 비교해 판정할 도구가 없었다. 판정선은 설계 §7 사전 등록값 3개(평균 MAE ≤ 4.0%p · 1순위 ≥ 4/5 · 평균 TVD ≤ 12.0%p)이고, 방향(학교급 5건·프로필 축 6건)과 개인 수준 앵커(P1·P2)는 원인 진단용 보조다.
  - 신규 `benchmarks/youth_2024_validation.py`: 결과 CSV(앱 5단계 다운로드) + **저장소 밖** 기준값 JSON → 문항별 MAE·TVD·1순위, 학교급별 실측·생성 대조표, 방향 규칙 D1~D12(실측 방향과 쌍별 비교), P1·P2 계측(`core.youth_anchor` 재사용). `--questions`를 주면 P1·P2를 계산하고, 없으면 '계산 안 함'으로 남긴다.
  - 출력: `--out-dir`(기본: 기준값 파일 옆)에 md·xlsx 4시트(요약/문항별/학교급별/앵커). 요약 시트 한 표에 판정선 3개와 보조 지표를 함께 두고 '1차 판정'을 낸다. `--fail-on-miss`면 미달 시 종료 코드 1. 같은 CSV·기준값이면 같은 산출물이 나온다(작성 시각 줄 제외).
  - 누설 방지: 실측 분포·표 번호는 코드에 두지 않고 기준값 JSON에서만 읽는다. 보기 문구도 문항 원문에서 표식(`매우`·`한 번도 없음`)으로 해석한다. 산출물에는 실측 수치가 들어가므로 저장소에 커밋하지 않는다(스크립트 docstring과 산출물 '주의'에 명시).
  - 판정 동작: 실측 격차 0.5%p 미만 쌍은 방향 판정에서 제외(반올림 잡음), 한 쌍이라도 비교 자료가 없으면 규칙 전체 '확인 불가'(반쪽 판정을 내리지 않는다 — `core/youth_anchor.py`와 같은 원칙). 정의 밖 응답·결측, 표본 수(300명)·문항 수(5문항)가 설계와 다르면 경고로 남긴다.
  - 테스트: 신규 `tests/test_youth_validation.py` 28건 — 지표 계산·방향(일치/불일치/집단 없음/기준값 없음), BOM CSV 로딩, 기준값 검증 오류, CLI 재현성(같은 입력 → 같은 md)·`--fail-on-miss` 종료 코드·문항 컬럼 누락 안내, 4시트 xlsx, 사전 등록 판정선 상수와 코드 내 벤치마크 수치 부재. 전체 스위트 **817 passed + 1 failed** — 실패는 기존 `test_extract_distribution_close_to_original`(`data/extract_metrics.json` 미포함, 베이스 `origin/main`에서도 동일). 신규 실패 0.
  - 미검증: 실제 300명 생성 결과로는 아직 돌리지 않았다(라이브 청소년 모드 생성 후 판정 실행). 모의 CSV(기준값에서 잡음 추출)로 산출물 형식만 확인했고 그 수치는 판정 근거가 아니다.

- **청소년 모드 배선 — respondent_mode + 2·4·5단계 UI + 청소년 방향 진단 (2026-11-29, 이슈 #16, 브랜치 `pickle/16`)**
  - 배경: 청소년 모드 코어(#15)는 `persona_source="youth"` 분기만 있고 앱에서 선택할 수 없었다(`PERSONA_SOURCES` 미등록). 이 이슈에서 2단계 쿼터 UI·4단계 `respondent_mode` 전달·5단계 청소년 진단을 배선해 2→5단계로 완주하게 한다. **내부 검증 전용**으로, 결과 화면에 "실제 아동·청소년 응답 아님"을 고지한다.
  - `PERSONA_SOURCES`에 `youth` 추가(맨 뒤) — 라디오는 키를 저장하므로 기존 프로젝트 선택값은 그대로다. `core/projects.py PROJECT_STATE_KEYS`에 `youth_dims` 추가(구 프로젝트에는 None으로 복원), `init_state`·`_init_blank_project_state`·프로젝트 로드 기본값에 함께 넣었다.
  - 2단계: `_render_youth_quota_ui()` 신설 — 성별·학교급·지역·가족유형·학업성적·경제수준을 편집(기본값=인구구성 분포), 축별 합계 100% 검증, 초기화 버튼(위젯 세션 값까지 지워 실제로 되돌린다). 학년(학교급 내 조건부)·고교유형(고등학교만)은 자동 배분이라 편집 불가로 안내만 한다. 관심도×성향 교차쿼터 표는 정치 축 기준이라 청소년 모드에서 표시하지 않는다. 고정밀(인터뷰) 모드는 청소년 모드와 함께 쓸 수 없다고 안내.
  - 4단계: `_generation_inputs()`가 `(persona_source, respondent_mode, persona_dims)`를 확정 — 청소년이면 `respondent_mode="youth"`·축은 `youth_dims`, 그 외는 `"adult"`·`persona_dims`(기존과 동일). 생성 호출과 재개 지문 계산 **양쪽**에 이 값을 쓴다(청소년 축을 바꾸면 재개 지문이 달라져 조용히 섞이지 않는다). 고정밀 체크박스는 청소년 모드에서 비활성화(Nemotron과 같은 방식).
  - 5단계: 청소년 모드 상단 고지 배너, 성인 앵커(지지정당) 지표 블록 **건너뛰기**(캡션도 성인 전제라 표시하지 않음), 대신 `core/youth_anchor.py`의 방향 진단 표를 보여준다.
  - 신규 `core/youth_anchor.py`: 방향 규칙 D1~D10 + 개인 수준 P1·P2. 응답을 고치거나 버리지 않고 집단별 비율만 계측한다(성인 앵커와 같은 원칙). Q5는 단조가 아니어서 `초>중, 고>중` 두 쌍으로만 판정. P1·P2는 실측 교차표가 없어 판정선에서 제외하고 표시만 한다. 보기 문구는 문항 원문에서 표식(`매우`·`한 번도 없음`)으로 해석하므로 보기 표기가 바뀌어도 엉뚱한 보기를 세지 않는다(확인 불가로 남는다). 규칙·기대는 **방향(부등호)만** 두고 실측 수치는 저장소에 넣지 않았다.
  - `core/strategies.py BlockJointStrategy.supports()`에 청소년 제외 가드 1줄 — 셀 정보·정치 역할이 우연히 갖춰져도 정치 블록 공동 추출을 쓰지 않는다(성인 기본값 `"adult"`는 무변경).
  - 테스트: 신규 `tests/test_youth_anchor.py` 23건 + `tests/test_youth_services.py` 15건 — 규칙별 일치/뒤집힘, Q5 비단조, 소표본 확인 불가, P1·P2 계측 표시, 응답 불변, 보기 해석 / 등록·저장 키·4단계 확정·2단계 완료 판정·쿼터 UI 합계 검증·block_joint youth 가드(성인 대조군)·청소년 생성 컬럼·고지 메타·배치 재개. 전체 스위트 **789 passed + 1 failed** — 실패는 기존 `test_extract_distribution_close_to_original`(`data/extract_metrics.json` 미포함, 베이스에서도 동일 실패). 신규 실패 0.
  - 미검증: 라이브 반영은 머지·배포 후. 청소년 300명 생성의 MAE·TVD·방향 판정은 #17 판정 도구 몫이다.

- **청소년 모드 코어 — 청소년 축·템플릿 프로필·정치/상한 차단 (2026-11-29, 이슈 #15, 브랜치 `pickle/15`)**
  - 배경: 성인 페르소나(Nemotron은 만 19세 이상만 포함)로는 2024 아동·청소년 인권실태조사 기반 설문을 생성할 수 없다. 설계 문서 `youth-mode-design.md`의 3분할 중 **코어(A1)**만 구현한다. 앱 UI는 이 이슈에서 바꾸지 않는다(`PERSONA_SOURCES`에 youth 미추가 → 라이브에서 선택 불가, 성인 2026-11-20·2026-11-27·2026-10-30 조사 회귀 0).
  - 신규 `core/youth_persona.py`: `sample_youth_personas(dims, n, rng)` / `youth_age_of(학년)` / `youth_persona_to_text(p)` / `youth_profile_columns(dims)` / `default_youth_dims()` / `validate_youth_dims(dims)` / 내부 `_exact_counts(dist, n)`(최대잔여법). 순수 함수 — LLM·IO·전역 상태·정치 축 없음.
  - 축·쿼터 `config.py`: `YOUTH_SCHOOL_LEVELS`·`YOUTH_SCHOOL_QUOTAS`(34.2/33.5/32.3, 표 Ⅰ-1 전체 표본), `YOUTH_GRADES`·`YOUTH_GRADE_SHARES`(학교급 내 조건부, 2023 교육통계 모집단 학생 수), `YOUTH_AGE_BY_GRADE`(초4=10 … 고3=18), `YOUTH_DEFAULT_DIMS`(성별·지역 3분류·가족유형·학업성적·경제수준·고교유형), `YOUTH_PROFILE_DIM_ORDER`(스키마 고정), `YOUTH_TEXT_MAX_CHARS=200`, `YOUTH_MODE_LABEL`·`YOUTH_SOURCE_NOTE`, `AGE_BANDS` 주석 경고(10대 밴드 추가 금지), `METHODOLOGY_NOTE` 항목 8. **문항별 응답 분포(타겟)는 저장소에 넣지 않는다** — 인구구성 쿼터만 둔다.
  - 격리: `persona_source="youth"` 단일 스위치. `core/persona.py build_persona_texts`에 youth 분기 1개, `core/strategies.py`는 `GenerationContext.respondent_mode="adult"`(파생값) 추가 + `persona_texts()` youth 분기 + `_apply_cap_for_respondent`·`_apply_party_balance` 청소년 조기 반환 + `ConditionalElicitationStrategy.supports()` youth 제외. `core/services.py`는 `generate_responses(respondent_mode=...)`·패널 사전 샘플링(배치 루프 전 1회, Nemotron과 같은 재개 재현 방식)·행/`profile_cols`·`_build_gen_meta` youth 분기(출처·쿼터 근거·내부 검증 전용 고지, 정치 관심도 근거 문구 미부착). `build_checkpoint_fingerprint`는 **무변경**(성인 진행 중 체크포인트 재개 호환, `_CHECKPOINT_VERSION` 유지).
  - 학교급만 최대잔여법 정확 배분(n=300 → 103/100/97, seed 무관). 나머지 축은 비율 독립 샘플링.
  - 테스트: 신규 `tests/test_youth_persona.py` 26건 + `tests/test_youth_mode_isolation.py` 18건. 격리는 ① 정치 축 함수 monkeypatch 예외화 → 청소년 생성 완주 ② 정치 컬럼 부재 ③ 상한(순수·복합)·군소정당 상한 미적용(성인 대조군은 발동) ④ 조건부 전략 미선택(성인 대조군은 선택) ⑤ 역방향 — 성인 수동·Nemotron 생성에서 청소년 모듈 호출 시 예외 ⑥ **성인 골든 해시**(#15 착수 전 main `78a2f42`에서 같은 fake LLM·seed 12345로 채취, 바이트 동일 확인) ⑦ 지문 키 집합 불변·청소년 지문 분리 ⑧ 청소년 체크포인트 재개. 전체 스위트 **751 passed + 1 failed** — 실패는 기존 `test_extract_distribution_close_to_original`(`data/extract_metrics.json` 미포함, 베이스 `main`에서도 동일 실패). 신규 실패 0.
  - 범위 밖(다음 이슈): `PERSONA_SOURCES` 등록·2·4·5단계 UI·`block_joint.supports()` youth 제외 가드·`core/youth_anchor.py`는 #16, 판정 도구(MAE·TVD·방향)는 #17. 라이브 300명 생성·판정 전이므로 청소년 모드의 MAE·TVD는 미측정이다.

- **④-A 거시·주택시장 맥락 스냅샷 빌더 (2026-11-29, 이슈 #20, 브랜치 `pickle/20`)**
  - 배경: 680 Q1·Q2 오차가 개인 조건화 실패가 아니라 **전역 수준 이동**(집값 '오를 것' 35.0 vs 실제 53, '내릴 것' 27.3 vs 14; 이념·관심도·연령·지역 어느 하위집단도 31~40%)이라, 모델에 "지금 주택시장이 어떤 국면인가"라는 **전역 정보**를 주는 것이 대응 처방이다(설계 문서 §4.2 ④-A).
  - 변경: ① `core/macro_context.py` 신설 — 스냅샷 JSON → 분포추출 프롬프트 블록(순수 함수·네트워크 없음). `build(questions, survey_month)` / `render_block` / `select_snapshot` / `detect_housing_topic` / `summarize_macro_context`. ② `data/macro_series.yaml` — 지표 스펙(ECOS 722Y001·KOSIS 408 DT_30404_C012/C013 후보, 단위·변환·우선순위·항목별 확인 기록). ③ `data/macro_context/2026-10.json`·`2026-11.json` — 월별 확정 스냅샷 2건. ④ `tests/test_macro_context.py` 신규 37건.
  - 값 원칙: 공식 발표에서 확인한 수치·기준일·출처 URL·확인일만 수록. **확인하지 못한 수도권 아파트 YoY·전국 입주물량 12개월은 값을 만들지 않고 `skipped`(no_value)로 기록**. `period`·`published_month` 둘 다 `as_of` 이하여야 함(2026-10 지수는 11-16 공표라 2026-10 스냅샷에는 2026-09 지수를 쓴다). 항목 2개 미만이면 블록 생략, 3개월 이상 낡으면 생략, 상한 지표 6줄·400자·지시문 금지.
  - 범위: `core/macro_context.py`·`data/macro_series.yaml`·`data/macro_context/*.json`·테스트·로그만. `core/strategies.py`·`core/services.py`·`app.py` 무수정 — ①-B(#19)와 파일이 겹치지 않게 **전략 배선 2줄은 #19 머지 후 후속**으로 분리(설계 §5 파일 접점 규칙).
  - 적용 범위: 주거·부동산·경제·자산 키워드 2개 이상 + 토글(기본 ON)일 때만. 정치·복지 설문(→ 테스트로 확인) 무영향. 수집기(`macro_indicators`)·KOSIS/ECOS 키 호출은 이 PR 범위 밖(오프라인 CLI·별도 PR).
  - 테스트: 신규 37건 전부 통과. 전체 스위트 **657 passed + 1 failed** — 실패는 기존 `test_extract_distribution_close_to_original`(`data/extract_metrics.json` 미포함, 베이스 `origin/main`에서도 동일 실패).
  - 리뷰 반영·리베이스 (2026-11-29): `origin/main`(`74bef60`, PR #18) 위로 리베이스 — `UPDATE_LOG.md` 충돌은 이 항목과 PR #18 항목을 모두 남겨 해소. 문대리 리뷰(채팅 ID 655) 지적 2건 반영 — ① `+0.66%`는 수도권 아파트가 아니라 **경기 주택종합** 2026-10 월간 변동률(9월 0.63%→10월 0.66%)이고 경기 아파트는 `+0.87%`, 수도권 주택종합은 `+0.57%`라서(`한국부동산원` 보도자료 2026-11-16) `data/macro_series.yaml`·양쪽 스냅샷 `skipped.detail`의 표기를 정정 ② 2026-09 전년동월 지수 `97.86`→`97.88`(KOSIS 기준값, YoY `+3.2%`는 불변)로 `2026-10.json` 출처 문구 정정. 리베이스 후 `tests/test_macro_context.py` 37건·전체 스위트 재실행 확인.
  - 미검증: 자동 수집기·새 회차 재측정 전이므로 ④-A 효과(방향·크기)는 아직 미측정. ①-B 머지 후 배선 → 680 재측정에서 확인한다.
- **Gemma 3 12B(404) 모델 목록 삭제 + 키 전환 폴백 오탐 경고 수정 (2026-11-29, 이슈 #14, 브랜치 `pickle/14`)**
  - 배경 ①: 4차 스모크에서 `gemma-3-12b-it`이 **404 NOT_FOUND**(모델 부재/지원 종료)로 확인됐다(429·400 아님, 키 1개에서 1회 실패 후 폴백 → 모델 ID 단위 실패). 목록에 두면 사용자가 고를 때마다 404 폴백이 난다. 문대리 동의(채팅 636): 12B는 삭제, 27B는 실제 응답·429 스모크 통과 후 별도 추가.
  - 배경 ②: 폴백이 **없던** 683·684 4차 실행에서도 "요청 모델 gemini-3.5-flash-lite 대신 gemini-3.5-flash-lite(으)로 생성했습니다"가 표시됐다. `app.py`가 `used_model != current_model()`로 비교하는데, `GeminiProvider.generate()`가 성공 시 `last_used_model`에 `" (키 n/7)"`을 붙여 같은 모델이 다른 문자열이 된다(키 라운드로빈은 매 호출 정상 동작).
  - 변경: ① `config.py` gemini 모델 목록에서 `gemma-3-12b-it` 항목 삭제. 기본(`gemini-3.5-flash-lite`)·폴백(`gemini-3.8-flash`)·순서 불변. ② `core/diagnostics.py`에 순수 함수 `normalize_model_id()`( `(키 n/m)`·`[자동 전환]` 접미사만 제거) + `model_switched()`(대소문자 무시, 둘 중 하나가 비면 False) 추가. ③ `app.py` 경고 게이트를 `model_switched(current_model(), used_model)`로 교체 — 같은 모델·다른 키는 경고 없음, 실제 모델/provider 전환은 기존 ③ 사유별 문구 그대로. `gen_meta["모델"]`의 ` (키 n/7)` 표기는 유지.
  - 유지: `core/providers.py`의 Gemma 호출 본문 분기(`_is_gemma`·`_build_body`·역량 400 마커)는 27B 검증 때 재사용하므로 그대로 둔다. 모델 목록에 없어도 요청 문자열은 후보 1순위로 살아남아 수동 입력 스모크가 가능하다(테스트로 고정).
  - 테스트: 신규 `tests/test_model_switch_detection.py` 26건(접미사 변형·멱등·같은 모델/다른 모델/provider 폴백·빈 값·목록 전 모델 정합·실제 provider 키 라운드로빈 접미사 end-to-end). `tests/test_providers_gemma.py`의 config/레지스트리 테스트를 "목록에 없음" 기준으로 교체. 전체 스위트 **620 passed + 1 failed**(기존 실패 `test_extract_distribution_close_to_original` — `data/extract_metrics.json` 미포함, 베이스 `main`과 동일). `py_compile` 통과.
  - 미검증: 라이브 반영은 문대리 머지·배포 후. Gemma 27B 스모크는 이 이슈 범위 밖(별도).

- **Gemma 3 12B(`gemma-3-12b-it`) 연동 (2026-11-29, 이슈 #6, 브랜치 `pickle/6`)**
  - 배경: 이사님 지시로 Google AI Studio API의 Gemma 3 12B를 PrePanel에서 선택해 쓸 수 있게 한다. 기존 `GeminiProvider._call_rest()`는 모델과 무관하게 `thinkingConfig {"thinkingLevel": "LOW"}`를 보냈는데, Gemma는 thinking 모드가 없어 이 필드에 **400 INVALID_ARGUMENT**("Thinking budget is not supported for this model")가 난다. 400은 폴백 마커에 없어 모델·provider 전환도 없이 실행이 끊겼다. `config.py` 모델 목록에도 Gemma가 없어 UI 선택지에 뜨지 않았다.
  - 사양 확인(2026-11-29): 모델 ID `gemma-3-12b-it`, 무료 티어 **30 RPM / 15,000 TPM / 14,400 RPD**(Gemma 3 계열 공통, 등급과 무관하게 동일), 입력 128K·출력은 입력을 뺀 나머지(현재 `GEMINI_MAX_OUTPUT_TOKENS=8192`는 한도 안). `systemInstruction` 미지원 — 보내면 400 "Developer instruction is not enabled for models/gemma-…"이라 시스템 지시는 첫 **user** 턴 앞머리에 합쳐야 한다. 폐기 공지 없음(Gemma 4가 최신이나 Gemma 3 엔드포인트 유지). 출처: Gemma 3 모델 카드, Gemini API rate limits/thinking/deprecations 문서, vercel/ai #6854·agno #3505·google/adk 구현 이력.
  - 변경: ① `config.py` gemini 모델 목록 **맨 뒤**에 `gemma-3-12b-it` 추가(라벨·설명·출처). 기본 모델은 `gemini-3.5-flash-lite` 그대로 — Gemma는 선택·최후 폴백용. ② `core/providers.py` `GeminiProvider._build_body()` 신설: `gemma`(대소문자·`google/`·`models/` 접두 무시)면 `thinkingConfig` 제외, 시스템 지시는 첫 user 턴에 병합, 그 외 Gemini 3.x는 기존과 동일(`thinkingLevel: LOW`·`systemInstruction` 별도 필드). ③ `_RETRYABLE_ERROR_MARKERS`에 모델 역량 400 문구 3종 추가 → 필드가 남아 400이 나도 다음 모델·provider로 폴백해 실행을 살린다.
  - 범위: `core/providers.py`·`config.py`·신규 테스트만. `core/strategies.py`·`app.py`·`core/services.py`는 무수정(모델 추가는 `step4()`가 `prov.models`를 그대로 읽으므로 목록 추가만으로 노출됨). 이슈 #3·#4(`pickle/3`·`pickle/4`)와 분리.
  - 테스트: `tests/test_providers_gemma.py` 신규 26건(본문 필드·시스템 병합·실제 전송 본문 캡처·역량 400 폴백·config/레지스트리 기본값 불변). 전체 스위트 **369 passed + 1 failed**(기존 실패 `test_extract_distribution_close_to_original` — `data/extract_metrics.json` 미포함, 베이스 `main`과 동일). `py_compile` 통과.
  - 미검증: 실제 API 스모크 호출은 로컬에 `GEMINI_API_KEY`가 없어(Streamlit Cloud secrets에만 있음) 미실행 — 배포 후 4단계에서 Gemma 선택 1회 확인 필요.

## 2026-11-28

- **묶음 수정: 파싱 재시도·Gemini thinking·조건부 연동·저장소 플립·배치 재개·키 라운드로빈 (2026-11-28)**
  - 배경: 기존 주간 여론조사 300명 베이스라인이 8회 전부 실패. 원인 2가지 코드 확인 — (1) strategies.py의 parse_json_array가 재시도 try 밖에 있어 파싱 실패 1회면 실행 전체 중단, (2) providers.py GeminiProvider._call_rest가 generationConfig에 temperature만 보내 thinkingConfig·maxOutputTokens·finishReason 검사가 없어 3.x thinking 토큰이 출력 예산 잠식 시 빈/절단 응답.
  - (1) 파싱 재시도: `_call_with_retry()` 헬퍼 신설 — LLM 호출 + parse_json_array를 try 안에서 최대 3회 재시도. elicitation·precision·open_ended(동일 결함) 전부 적용.
  - (2) Gemini thinking: generationConfig에 thinkingConfig `{"thinkingLevel": "LOW"}` + maxOutputTokens 8192 추가(temperature 유지). finishReason MAX_TOKENS·빈 candidates·빈 parts·토큰 상한 도달 시 재시도 가능 오류를 던져 키/모델 폴백이 탐. `LOW` 수용 여부는 실제 API 실측 전(300명 실행 전 스모크 호출 권장).
  - (3) (b) ConditionalElicitationStrategy 신규 (`core/strategies.py`, 레지스트리 등록): 앵커 문항(지지정당·이념 성향) 먼저 분포추출 → 앵커 답변을 페르소나 텍스트에 부착 → 나머지 문항만 2차 호출로 앵커 조건부 확률 추정. 캐시 키에 앵커 포함. 학습 분포 문항은 조건부 prior로 처리, 없는 문항만 LLM 호출. (a) 프롬프트 확장(`_build_dist_prompt(anchor_conditional=True)`)은 2차 호출 실패 시 폴백. `config.py` STRATEGY_ORDER에 "conditional" 추가(순서 ["learned","precision","conditional","elicitation","open_ended"] — precision 앞에 두면 고정밀 모드 가려짐). 앵커 없으면 일반 분포추출과 동일 동작.
  - (4) 저장소 플립 수정 (1순위): 메커니즘은 app.py:977-995 모듈 레벨 백엔드 선택 블록이 매 rerun마다 Sheets 프로브 성공 여부 하나로 `_project_store` 전역을 로컬↔Sheets 통째로 갈아끼운 것. 신규 `core/hybrid_projects.py` HybridProjectStore(Sheets ∪ 로컬 합집합, 백엔드 소유권 추적, 장애 중 편집은 로컬 안전본→복구 후 Sheets 동기화) + app.py 선택 블록만 감싸는 최소 변경. 시트 기존 행 수정·삭제·자동이관 없음.
  - (5) 배치 중간 저장/재개: 배치 완료 시점마다 체크포인트 스냅샷(완료 배치 수·행·지문·분기 건수·캐시 미스)을 콜백으로 내보내고, 재개는 replay-skip(완료 배치를 같은 코드 경로로 다시 실행해 난수 소비만 재현, 행은 체크포인트 것 사용). 지문 불일치·seed 없는 재개는 ValueError. 앱에 "N배치 완료, 이어서 진행" 표시 + "처음부터 다시 생성" 버튼. 기존 app.py는 seed를 안 넘겨(seed=None) 재개가 원천 불가였음 — "생성 시작" 클릭 시 seed 1회 생성·세션 저장(gen_seed).
  - (6) 키 라운드로빈: `AIProvider.generate`가 매 호출 시작 키를 순환(인스턴스 카운터). 429/503/404/타임아웃 시 다음 키 폴백 유지.
  - 테스트: 전체 스위트 131 passed + 1 failed(기존 실패 test_extract_distribution_close_to_original — data/extract_metrics.json 부재, 베이스에서도 동일). 신규 테스트 41개 전부 통과(파싱 재시도·앵커 일관성·thinking/빈 응답·라운드로빈·429 폴백·플립 시뮬레이션·중단→재개 행 단위 동일). 앱 진입점 임포트 통과, use-before-definition 검사 통과.
- **응답 상한 200→500 (2026-11-28, 커밋 86bcac02)**
  - 이사님 확정 "상한 해제 후 300명 실행"에 따라 config.py MAX_RESPONDENTS 200→500. 랜딩 문구 "최대 200명"→"최대 500명"(히어로·스텝 카드·예시 카드·배지), 셀 쿼터 상한도 500으로 통일. 라이브 반영 확인(랜딩 "최대 500명" 확인, 구 문구 없음).
- **2차 배포: A안 UI + B-2 KST + 5단계 KPI + 합성 표기 + 4단계 예상 시간 + 진단→개선 제안 DOCX (2026-11-28, 커밋 a8c903ce)**
  - 스테퍼 라벨 변경("설문 설계 / 응답자 구성 / 실측 응답 학습(선택) / 가상 응답 생성 / 결과·진단"), 상단 메뉴를 "⋯ 더보기" 3항목으로 축소, "제품 소개"→"모델·대표성 안내" 개명, 저장 시각 KST 표시, 5단계 KPI, 합성 표기 `[합성 응답 · Pre-test]` 표준화, 4단계 예상 소요 시간(시간만), 진단→개선 제안 DOCX 버튼. 피주임 라이브 검증 통과(더보기·4단계 시간·DOCX·KPI·합성 표기·KST 정상).

## 2026-11-24

- **좌측 사이드바 제거 → 프로젝트 관리로 통합 (2026-11-24)**
  - 이사님 지시로 좌측 '프로젝트 폴더' 사이드바 제거. `_render_sidebar()` 호출·함수 삭제, `initial_sidebar_state`를 collapsed로 변경. 프로젝트 목록·열기·삭제·만들기·이름 변경은 주 메뉴 '프로젝트 관리' 페이지에 이미 있어 거기로 통합.
  - 사이드바가 없어져도 현재 프로젝트를 알 수 있게 헤더에 현재 프로젝트명(📁 [이름]) 표시 추가.
  - '새 프로젝트' 기본 이름 혼동도 함께 해소 — 사이드바의 한 번 클릭 생성(기본 이름 '새 프로젝트')이 사라지고, 프로젝트 관리 페이지의 이름 입력 폼으로만 생성.
  - '랜딩으로 돌아가기' 중복 정리: 주 메뉴의 '🏠 랜딩페이지로 돌아가기' 제거, 헤더 '🏠 랜딩' 버튼 하나로 통합. 제품 페이지의 '← 랜딩으로'는 헤더가 안 뜨는 별도 화면이라 유지.
  - 테스트: `py_compile` 통과, `pytest` 90 passed + 1 failed(기존 실패), AppTest로 사이드바('프로젝트 폴더') 미표시·헤더/스테퍼 정상 확인.
- **상단 여백 축소 (2026-11-24)**
  - 이사님 로컬 화면에서 상단 여백이 너무 많다는 지적 → 전역 `.block-container` 상단 패딩 2rem→0.5rem으로 축소. 네비가 페이지 최상단 가까이 붙고, 1920x1080 한 화면에 히어로·수치 스트립·'어떻게 동작하나요?'까지 들어옴.
  - 테스트: `py_compile` 통과, `pytest` 90 passed + 1 failed(기존 실패), 로컬 실기동 1920x1080 스크린샷 확인.
- **히어로 하단 잘림 수정 — 일러스트 축소 + 목업 압축 (2026-11-24)**
  - 이사님 로컬 화면에서 히어로 하단이 잘린다는 지적 → 일러스트 너비 100%→72%(가운데 정렬)로 줄여 세로 높이 낮춤.
  - 목업 압축: 막대 차트 높이 74→52px, 사이드바·메인 패딩 축소, 제목·카드·탭·Q07 카드·패널 여백 축소(9곳). 800px 뷰포트에서 목업 하단(응답자 프로필)이 잘리지 않고 보이고, 900px에서는 수치 스트립까지 보임.
  - 테스트: `py_compile` 통과, `pytest` 90 passed + 1 failed(기존 실패), 로컬 실기동 800px·900px 스크린샷 확인.
- **히어로 밀도있게 + 일러스트 배경 투명화 (2026-11-24)**
  - 일러스트 배경을 랜딩 배경(#F8F9F6)과 동일하게 재생성해 경계가 안 보이게 처리(모서리 둥글림 제거). `hero_illustration_b64.py` 교체.
  - 히어로 상하 여백 축소(좌측 패딩 0.6→0.2rem, 제목·부제 여백 축소, 일러스트 위 여백 1.4→0.8rem, 수치 스트립 여백 1.4→0.8rem)해 밀도있게. 기존 '어떻게 동작하나요?' 섹션(01 설문 가져오기·02 가상 응답 생성·03 문제 문항 찾기) 제목 여백도 1.8→0.8rem으로 축소해 3요소가 화면에 들어오게. '첫 프로젝트 시작하기' CTA 버튼은 유지(주요 진입 경로).
  - 테스트: `py_compile` 통과, `pytest` 90 passed + 1 failed(기존 실패), AppTest로 일러스트·CTA·'어떻게 동작하나요?' 1개·3요소 확인, 로컬 실기동 스크린샷 확인.
- **히어로 일러스트 추가 — 좌측 빈 공간 채움 (2026-11-24)**
  - 이사님 지적(동그라미 친 히어로 좌측이 휑함) → CTA 아래에 일러스트 추가. 스타일 가이드(`ILLUSTRATION_STYLE_GUIDE.md`) 기준 생성: 모던 플랫 벡터, 짙은 네이비(#2A3663) 외곽선, 단색 채색, 연한 블루 사선 그림자, 팔레트(#E8F3FC/#FFFFFF/#F3B2B2/#9AD6B3/#7B8FB8/#F6CBB8), 소두·점 눈·둥근 팔다리·흰 스니커즈 캐릭터, 이미지 내부 텍스트·숫자 없음. 장면: 가상 페르소나 3명이 설문에 답하는 모습(설문지 카드·응답 막대·돋보기). 가로 1000px webp를 base64로 `hero_illustration_b64.py`에 임베드해 히어로에 표시(파일이 없어도 앱이 안 죽도록 방어적 import).
  - 테스트: `py_compile` 통과(앱+모듈), `pytest` 90 passed + 1 failed(기존 실패), AppTest로 img 태그·alt·CTA 확인, 로컬 실기동 스크린샷 확인.
- **레이아웃 정돈 — 네비·제품 페이지 줄·폰트 통일 (2026-11-24)**
  - 네비: '제품' 버튼(Streamlit)과 HTML 링크(기능·요금제·문의)가 따로 놀아 줄이 안 맞던 문제를 해결 — 4개 항목을 하나의 HTML 블록으로 통일, '제품'은 쿼리파라미터 링크(`?page=product`)로 이동. 라우팅이 쿼리파라미터와 `show_product`를 동기화. 제품 페이지에도 공유 가능한 URL이 생김.
  - 제품 페이지 상단: '← 랜딩으로'(작음) vs '로그인'(큰 초록 블록) 크기 불일치 해결 — 양쪽을 같은 너비·같은 높이의 버튼으로 맞춤([1,4,1] 컬럼). 뒤로/앱으로 이동 시 쿼리파라미터도 함께 지움.
  - 대표성 수치: `st.metric`을 랜딩 카드와 같은 스타일의 HTML 카드 4개로 교체 — 폰트·크기·줄을 랜딩과 통일, 수치 줄바꿈 방지. 타이틀도 랜딩 히어로와 같은 타이포그래피(HTML)로 교체.
  - 테스트: `py_compile` 통과, `pytest` 90 passed + 1 failed(기존 실패), AppTest로 쿼리파라미터 진입·왕복·네비 링크 확인, 로컬 실기동 스크린샷(네비·제품 페이지) 확인.
- **제품 상세 페이지 신설 — 모델 상세 설명 + 대표성 (2026-11-24)**
  - 랜딩 네비 '제품'을 상세 페이지로 연결. 이론적 배경 본문을 `_render_theory_content()`로 분리해 다이얼로그·제품 페이지가 공용으로 씀. 제품 페이지 상단에 대표성 요약(페르소나 10,000건·분포 오차 최대 0.44%p·17개 시도 쿼터·KOSIS 벤치마크 + 분산복원 베이스라인 평균 오차 0.102·SD 비율 1.018·JSD 0.0151·소수 의견 재현율 1.00) + 정직한 주의( 대표성 ≠ 응답 정확도, Pew 평균 12%p 오차, 실측 대체 불가). 앱 주 메뉴에도 '📦 제품 소개 (모델·대표성)' 추가. 로그인 상태면 제품 페이지에서 '앱으로 →'로 복귀, 미로그인이면 '로그인'.
  - 테스트: `py_compile` 통과, `pytest` 90 passed + 1 failed(기존 실패), AppTest로 제품 페이지 왕복(랜딩→제품→랜딩, 앱→제품→앱) + 내용 전수 확인, 로컬 실기동 스크린샷 확인.
- **랜딩으로 돌아가는 버튼 추가 (2026-11-24)**
  - 로그인 후 앱 헤더에 '🏠 랜딩' 버튼 추가(주 메뉴에 '🏠 랜딩페이지로 돌아가기'도 추가). `show_landing` 상태로 랜딩을 다시 보여주고, 로그인 상태면 랜딩 버튼이 코드 재입력 없이 앱으로 복귀(`_enter_app()` 헬퍼). AppTest로 왕복 확인.
- **랜딩페이지 재디자인 적용 (2026-11-24, 커밋 b24586f0)**
  - 지서방 시안 기반. 테마 색상 교체: 딥틸 #176F68 / 민트 #39BCA7 / 밝은 배경 #F8F9F6 / 본문 #17242C (파생: 호버 #115750, 연민트 배경 #E4F2ED, 민트 선 #BFE3DA, 하이라이트 #9ADCD0, 보조 텍스트 #5A6E6B, 사이드바 호버 #D2E8E0). `.streamlit/config.toml` 전문 교체 + `app.py` 색상 치환(사이드바·헤더·스테퍼).
  - 랜딩 교체: 상단 '무료로 시작하기' 버튼 삭제(로그인만), 히어로 "설문을 배포하기 전, 응답을 먼저 만나보세요." + 리포트 목업(딥틸 사이드바 5단계 + Q07 상세·분포 차트·프로필, '예시' 배지). 수치 스트립은 검증된 내용만(10,000명·5단계·17개 시도·CC BY 4.0) — 시안의 92%·3분·54%는 검증되지 않아 쓰지 않음.
  - 기능 3단 카드에 일러스트 추가(문서+파일 칩 XLSX/DOCX/PDF, 아바타 3명, Q06/Q07/Q11 체크리스트+돋보기). 네비(제품·기능·요금제·문의)를 앵커 링크로 기능화, 요금제("첫 프로젝트 무료 / 정식 요금제는 준비 중")·문의(메트릭스 홈페이지 연결) 섹션 신설.
  - 테스트: `py_compile` 통과, `pytest` 90 passed + 1 failed(기존 실패, `data/extract_metrics.json` 미포함), 로컬 실기동 + Playwright 데스크톱·모바일 스크린샷 확인. 푸시 후 Streamlit Cloud 재부팅, 라이브 랜딩 정상 확인.
- **상단 메뉴별 페이지 분할 (2026-11-24)**
  - 5개 단계(설문 설계·페르소나 설계·분포 학습·가상 응답 생성·결과) + 프로젝트 관리 + 업데이트 기록 = 7개 페이지를 상단 메뉴별로 분할. 페이지 상태(`page`) 방식, 네이티브 멀티페이지 미사용. 헤더 주 메뉴에서 고르면 해당 페이지만 본문에 렌더링. 스테퍼는 상단에 유지.
  - 프로젝트 관리 페이지: 프로젝트명을 텍스트 목록으로 제시(드롭다운 아님), 각 프로젝트마다 열기 + 🗑️ 삭제 버튼. 삭제는 `delete_project()` 재사용, 마지막 프로젝트 삭제 불가 가드 유지, 삭제 후 남은 첫 프로젝트로 이동하고 관리 페이지에 머무름. 생성·이름 변경도 이 페이지에 있음.
  - 업데이트 기록 페이지: 기존 다이얼로그를 별도 페이지로 전환, `UPDATE_LOG.md`를 그대로 렌더링.
  - 테스트: `py_compile` 통과, `pytest` 90 passed + 1 failed(기존 실패, `data/extract_metrics.json` 미포함), AppTest 스모크 26개 항목 전부 통과.
- **페르소나 출처 기본값을 Nemotron 실측분포로 변경 (2026-11-24, 커밋 cd4dd89b)**
  - `PERSONA_SOURCES` 순서 변경(Nemotron 먼저, 직접 분포 설정 나중), 앱 기본값·새 프로젝트·프로젝트 불러오기·미지정 시 폴백을 전부 Nemotron으로 변경. 기존 저장된 프로젝트의 출처 설정은 바뀌지 않음. core/ 함수 기본값은 테스트 의존성 때문에 그대로 둠.

## 2026-11-23

- **좌측 패널 + 상단 헤더를 Qualtrics 로그인 후 화면에 맞춰 재구성 (2026-11-23, 로컬만 — 푸시 전)**
  - 좌측 패널("프로젝트 폴더", 밝은 회색 #F2F2F0): "📁 귀하의 폴더"(기본 펼쳐짐, 실제 프로젝트 목록, 현재 프로젝트 ● + 차콜(#36454F) 강조, 클릭 시 저장 후 불러오기 전환) + 하단 "＋ 새 프로젝트" 버튼(이름 입력 없이 생성, 중복 시 날짜를 붙여 고유 이름). 없는 기능(별표 표시·공유)은 UI에 넣지 않음. 접기는 네이티브 사이드바 접기 컨트롤.
  - 상단 헤더: 로고·제목 옆 "☰ 주 메뉴" 팝오버(5개 단계 — 스테퍼와 같은 이동 방식 + 프로젝트 관리 + 업데이트 기록), 💾 저장, "?" 도움말(이론적 배경 다이얼로그), "👤 내 계정" 팝오버(AI 설정 다이얼로그·로그아웃·액세스 코드 확인됨 표시). 알림 종·전환기는 해당 기능이 없어 넣지 않음. 2행(작업 순서 가이드·저장 상태) 유지.
  - 프로젝트 관리·AI 설정은 기존 렌더 함수를 `@st.dialog` 다이얼로그로 감싸 재사용(팝오버 중첩 없음). 이론적 배경·업데이트 기록 다이얼로그는 기존 것 재사용. 스테퍼와 5개 섹션 본문 무변경. 랜딩·로그인 다이얼로그·테마 색상 무변경.
  - 사이드바 색상: 검정 그라데이션 CSS를 밝은 회색(#F2F2F0) 배경·어두운 텍스트(#232323)로 교체.
  - 테스트: `pytest` (streamlit 의존 파일 제외) **91 passed**. 로컬 실행 + Playwright 검증 64개 체크 전부 통과(랜딩 사이드바 없음, 폴더 트리·별표/공유/메뉴 흔적 없음, 밝은 회색 패널·가독성, 폴더 접기/펼치기, 주 메뉴 팝오버·단계 이동, 프로젝트 관리·업데이트 기록·이론·AI 설정 다이얼로그 동작, 내 계정 팝오버, 사이드바 접기/다시 열기, 스테퍼+5개 섹션 정상, 페이지 오류 없음).
- **레이아웃 개편: Qualtrics 방식 랜딩 + 로그인 후 단일 화면 앱 (2026-11-23, 푸시 완료, 커밋 0ead0bb4)**
  - 첫 화면은 인덱스 랜딩페이지(상단 네비·히어로·수치 스트립·기능 3단·문제 제기·마지막 CTA), 로그인하면 앱이 나오는 구조. 로그인 전에는 앱이 보이지 않음.
  - 로그인: 기존 액세스 코드 방식을 로그인 다이얼로그로 이동(코드 입력 → 확인 → 빈 새 프로젝트로 시작, 기존 흐름 유지).
  - 앱 화면: 사이드바 제거. 상단 헤더(프로젝트 선택 드롭다운·저장·프로젝트 관리 팝오버·AI 설정 팝오버·이론적 배경·업데이트 기록·로그아웃) + 1~5단계 진행 표시 + 5개 섹션을 한 페이지에 순서대로 쌓기(완료된 단계 접기 없이 전부 펼쳐두는 방식). 단계 이동 버튼·프로젝트 저장·자동 저장은 기존 동작 유지.
  - 색상: 차콜 그레이 톤 — 테마 primary #36454F, secondary 배경 #F2F2F0, 텍스트 #232323.
  - 테스트: `pytest tests/` (streamlit 의존 파일 제외) **91 passed**. 로컬 실행으로 랜딩·로그인·단일 화면 렌더링 확인 후 푸시. 라이브 검증은 재배포 후 진행.
- **합성응답자 모델 고도화 구현 완료 (2026-11-23, 커밋 e40a6add)**
  - 갈래 1 Phase 2 Nemotron: 건수 쿼터(비율과 함께 오면 건수 우선, 합계≠n이면 경고·채움·절단)·시도 단위 쿼터(17개 시도, 부족 시 권역 완화)·측면 선택(발췌본 내장 4종만 실제 반영)·패널-모집단 비교 진단(`diagnose()` `panel_reference` 인자, ±5%p 이상 차이 나는 차원마다 심각도 "참고" 1건씩). `app.py` 통합 완료(스토어 키 4개 + `PROJECT_STATE_KEYS` 4개, 쿼터 UI·진단 호출부). 테스트 37개 신규 포함 전체 91개 통과.
  - 갈래 2 분산복원: Phase A 베이스라인(임시 벤치마크, n=200) — 평균 오차 0.102, SD 비율 1.018, 극단 동질화 문항 비율 0.00, JSD 0.0151, 소수 의견 재현율 1.00. **이 벤치마크에서는 분산 붕괴가 관측되지 않음.** Phase B — A-1 온도 1.3 확인만(미미 개선, 잡음 범위), A-3 평탄화·온도 스케일·보정 전부 버림(평균 오차 단조 악화 0.170→0.390), A-2 혼합 중립(보류). 통계청 자료: KOSIS 집계표 접근 가능(주변분포 참조용), MDIS 마이크로데이터는 이용하지 않음(결정).
  - 갈래 3 사이드 메뉴 이론적 배경: 사이드바 단계 이동 버튼 바로 아래 "이론적 배경" 섹션 신설 + 다이얼로그 5·6·7절 보강(Nemotron 출처·동질화/분산 붕괴·검증 방식). 기존 절은 번호만 이동(본문 무변경).
  - 갈래 4 사이트 업데이트 트레킹: 사이드바 "업데이트 기록" 버튼 + `update_log_dialog()` — 실행 시점에 레포 안 `UPDATE_LOG.md`를 직접 읽어 마크다운 표시.
  - 테스트: `pytest tests/` (streamlit 의존 파일 제외) **91 passed**.
- **체크포인트 4건 검증 완료 (2026-11-23)**
  - CP1 소표본 쿼터: 건수 쿼터 3셀 동시 적용 시 목표 정확 달성(3/3, 2/2, 5/5). 제주 70대 이상 여성 풀 11건에 15건 요구 시 정확 셀 11건 + 같은 권역 다른 시도(강원) 4건으로 채움(완화 level='province'). n=7 시도 비율 쿼터는 7건 전부 경기에 배정됨 — 비례 배분의 정상 결과(소표본에서 최대 시도 집중)이며 합계는 정확. 패널-모집단 진단은 수치(Δ%p)만 출력하고 심각도 "참고"로 1건씩 보고.
  - CP2 분산복원 분리 비교: 온도·혼합·반최빈값 보정을 각각 분리 비교한 표가 실험 리포트에 있음. 베이스라인 고정(표준편차·엔트로피 ~1.8 bits·최빈값 확률 0.40~0.51). A-3은 분포 왜곡(평균 오차 악화 + 과분산) 및 희소 셀 부풀림(Q4 '전혀 그렇지 않다' 0.036 → α=0.3에서 0.085, ×2.35) 확인. 문항 간 일관성(Q3-Q4 Spearman): 실측 −0.006으로 사실상 무상관이라 이 벤치마크에서는 저하 판정 불가 — 평탄화 시 0.132→0.109(α=0.3)로 소폭 약화.
  - CP3 사이드바 대비·줄바꿈: 알림 CSS(`stSidebar stAlert`, 423~424행)·단계 이동 CSS(15px/600) 그대로 유지, 이론·업데이트 버튼은 고유 키로 DuplicateWidgetID 방지. 코드 기준 확인 완료(라이브 화면 확인은 별도).
  - CP4 UPDATE_LOG.md 다이얼로그 경로: `Path(__file__).parent / "UPDATE_LOG.md"`로 실행 시점 읽기 + 파일 없음/읽기 실패 안내 처리. 푸시에 포함되어 배포 환경에서도 표시됨 (커밋 e40a6add).
- **검토 보완 의견 3건 구현 반영 (2026-11-23)**
  - (1) VR 용어 구분: `benchmarks/metrics.py`에 문항별 VR(= 1 − 최빈 선택지 비율)과 극단 동질화 문항 비율(VR < 0.05인 문항 비중)을 분리 — 요약 키 `vr_mean_synth`/`vr_mean_real`(문항 평균, 합성 0.488 / 실측 0.521) + `extreme_homog_rate_synth`/`_real`(합성·실측 모두 0.00, 분모 4문항). 베이스라인·실험 리포트 표기 교체. 지표 JSON 3종 재생성(`baseline_metrics.json` 재계산·`variance_experiments.json` 오프라인 리플레이 재실행·`temp_1_3_metrics.json` 키 교체). 정정 1건: 실험 리포트 A-3 temp-scale T=3.0 JSD 0.0470 → **0.0477** (재생성 값 기준, 전사 오류).
  - (2) KOSIS/MDIS 역할 분리: `benchmark-data.md` §0 신설 — KOSIS 집계표는 문항별 주변분포 벤치마크용, MDIS 마이크로데이터는 문항 간 상관·결합분포용. 문항 간 일관성 지표는 MDIS 없이는 측정 불가 — KOSIS만으로 상관을 재려고 하지 말 것. 베이스라인·실험 리포트에도 동일 고지 추가.
  - (3) Phase B 비중 조정: A-1은 확인만(추가 실험 없음) 명시, A-3·A-2를 중심 실험으로 표기. A-3절에 분포 왜곡·문항 간 일관성·희소 셀 부풀림 결과 추가 + 희소 셀 fallback 규칙 확인 — 분포 쪽: 현재 `flatten_distribution()`에 희소 셀 보호 하한이 없어 재사용 시 floor/α 상한 규칙 선행 필요. 쿼터 쪽: 희소 셀 완화 체인(시도→권역→연령→성별→전체) 동작 확인.
- **합성응답자 모델 고도화 착수 (진행 중)**
  - 결정 사항: 벤치마크는 통계청 자료 사용 / Phase 2 Nemotron 착수 / 분산복원부터 진행.
  - 작업 갈래 3개: (1) Phase 2 구현 — 건수 쿼터·시도 단위 쿼터·측면 선택·패널-모집단 비교 진단 (설계안 `nemotron-personas-design.md` §14 기준), (2) 분산복원 — Phase A 통계청 벤치마크 베이스라인 측정 → Phase B 온도·혼합 샘플링·반최빈값 보정 실험, (3) 사이드 메뉴 이론적 배경 추가 — 사이드바에 이론적 바탕·방법론 설명을 눈에 띄게 배치하고 내용 보강 (Nemotron·동질화/분산 붕괴·검증·한계 고지 포함).
  - **추가 (2026-11-23): 사이트에도 업데이트 트레킹 표시 — 앱 사이드바에 "업데이트 기록" 버튼을 두고 이 로그(`UPDATE_LOG.md`) 내용을 다이얼로그로 보여준다.**
  - **계획서 검토 (2026-11-23)**: 보완 의견 3건 — (1) VR 용어 구분(문항별 VR vs 극단 동질화 문항 비율), (2) KOSIS/MDIS 역할 분리(주변분포 vs 상관·결합분포, 상관계수는 MDIS 필요), (3) A-1 확인만·A-3·A-2 비중 확대·희소 셀 fallback 확인. 계획서에 반영 완료.
  - **MDIS 이용 불가 확정 (2026-11-23)**: 사회조사 마이크로데이터는 쓰지 않는다. 벤치마크는 KOSIS 집계표(주변분포 참조용) + 샘플 200건으로 가고, 문항 간 일관성(상관계수) 지표는 측정하지 않고 한계로 남긴다. 계획서·benchmark-data.md에 반영해 푸시에 포함.
  - 상태: 로컬 구현 완료, **푸시 완료 (커밋 e40a6add, 2026-11-23 17:33 KST)**.
  - **배포 장애·복구 (2026-11-23 17:35~17:40)**: 푸시 직후 라이브 앱이 ImportError(새 app.py + 옛 config.py 섞인 상태 — 트레이스백은 config import 1프레임뿐). 대시보드 재부팅으로 복구, 17:40 정상 로딩 확인(사이드바 '이론적 배경'·'업데이트 기록' 버튼 표시, 하단 Nemotron 출처 문구 표시). 교훈: 푸시 직후 ImportError가 뜨면 파일 문제가 아니라 배포 상태가 섞인 것일 수 있으니 재부팅부터 할 것.
- **합성응답자 모델 고도화 계획 작성**
  - 파일: `~/workspace/goals/synthetic-respondent-prepanel-platform-build-and-deployment/files/synthetic-respondent-model-advancement-plan.md`
  - 내용: 현 상태 진단, 핵심 문제(응답 동질화·분산 붕괴, Li 등 2025 근거), 고도화 6개 축, 단계별 로드맵 Phase A~F, 성공 기준 지표(SD 비율·VR·JSD·소수 의견 재현율), 결정 사항 6건.
  - 결정 반영 (2026-11-23 16:24): 벤치마크 통계청 자료 / Phase 2 착수 / 분산복원 우선.
- **프로젝트 관리 워크스루 문서 작성 + GitHub 푸시 완료**
  - 파일: `PROJECT_MANAGEMENT_WALKTHROUGH.md` (레포 `jeon080423/prepanal`, 커밋 `d2a6c247`)
  - 내용: 액세스 코드 → 프로젝트 생성 → 5단계 마법사 → 자동 저장 → 이름 변경·삭제 흐름, 저장소(Sheets 우선·로컬 폴백), 엣지 케이스, 코드 맵.
  - 참고: 로컬 수정 중인 `app.py`는 이번 푸시에 포함하지 않음 (문서만 푸시).

## 2026-11-18

- **프리패널 UX 고도화 작업 시작**
  - 프로젝트 관리 워크스루 정리로 이어짐 (2026-11-23).

## 2026-11-06

- **Phase 1 완료 — Nemotron 페르소나 출처 (MVP)**
  - 10,000건 발췌본 (`data/nemotron_personas_10k.parquet`, 4.13MB), 분포 오차 셀 기준 최대 0.44%p, 로드 0.07초.
  - 테스트 40개 전부 통과. 커밋 `a29bfd9`.
- **Phase 0 완료 — 발췌본 구축·검증**
  - 원본 1.98GB(9개 샤드) 다운로드, 계층추출 10,000건 생성, 검증 리포트 작성. 커밋 `4658dac`.
