## 요약

1차 검증 후속 ③번 — **체크포인트 재개 시 응답 캐시 누락**으로 완료 배치를 LLM으로 다시 부르던 문제를 고쳤습니다. 이슈: #29

## 원인 (코드 수준)

1. 재개 경로는 `core/services.py` `generate_responses()`의 replay-skip(`if b < resume_from`)입니다. 완료 배치는 **같은 코드 경로로 다시 실행**해 페르소나 샘플링·전략의 난수 소비를 원래 순서대로 재현하고, 행만 체크포인트 것을 씁니다.
2. 재실행되는 전략은 `cached_generate()`를 타므로 LLM 응답이 `ctx.cache`(앱의 세션 상태 `gen_cache`)에 있으면 호출이 없고, 없으면 다시 호출합니다.
3. `gen_cache`는 **세션 전용**입니다 — `PROJECT_STATE_KEYS`에 없고, 프로젝트를 열 때 `store.set("gen_cache", {})`로 비워지며(app.py), durable 체크포인트(`checkpoints` 시트·로컬 체크포인트 전용 파일)에는 실리지 않습니다. 반면 체크포인트는 durable입니다.
4. 따라서 **세션이 끊긴 뒤 재개하면 캐시 커버리지가 0**이 되어 완료 배치 *전부*가 캐시 미스가 됩니다 → 재호출 = 배치 수 × LLM 전략 그룹 수.

실측 대조:
- 청소년 모드 27/60배치 재개 → **27건**(배치당 그룹 1개)
- 684홀드아웃 47/60배치 재개 → **94건**(배치당 그룹 2개)
- 로컬 재현(2배치 완료 체크포인트 + 빈 캐시) → `cache_misses == 4`(2배치 × 2그룹)

`cache_misses`가 \"일부 누락\"이 아니라 배치 수에 정확히 비례하는 것이 세션 캐시 소실의 지문입니다. 체크포인트의 행(응답 자체)은 멀쩡했고, 잃어버린 것은 **재생성에 필요한 프롬프트 응답 캐시**뿐이었습니다.

## 수정

- `_make_checkpoint()`가 스냅샷에 **`replay_cache`**(프롬프트 해시 키 → LLM 원문 응답)를 함께 싣습니다.
- `generate_responses()`가 재개 시 이를 `ctx.cache`에 `setdefault`로 **선반영**합니다(세션에 이미 있는 값은 덮어쓰지 않음).
- 다음 스냅샷은 복원분 + 이번 실행에서 새로 만들어진 항목을 **모두 이어받습니다**(앞 배치 커버리지가 다음 체크포인트에서 빠지면 그 뒤 재개에서 다시 재호출됩니다). 연속 2회 중단 시나리오로 확인했습니다.
- **프롬프트 원문은 저장하지 않습니다.** 재생성이 같은 프롬프트를 다시 만들어 해시 키(`md5(provider|model|prompt)`)만 같으면 적중합니다.
- 응답 원문은 `zlib` + base64로 압축해 싣습니다(Sheets `checkpoints` 시트의 40,000자 청크·배치당 1회 쓰기 부담, 429 회피). 측정: 변동 응답 기준 60배치 = 원문 144KB → **28KB(1청크)**, 300행 포함 체크포인트 전체 50KB·2청크 — 기존과 같은 청크 수입니다.
- 구 체크포인트(`replay_cache` 없음)·손상 값은 **빈 캐시로 무시**하고 예전처럼 재개합니다(재개를 막지 않음).
- 체크포인트 **버전은 올리지 않았습니다**(필드 추가만이라 지문·구 체크포인트 호환 유지, 배포 시 진행 중 체크포인트 무효화 없음).

## 테스트

신규 3건(`tests/test_checkpoint_resume.py`):
1. `test_resume_after_session_loss_makes_no_llm_calls` — 새 서비스 + **빈 세션 캐시** + 새 LLM 카운터로 재개: 완료 배치 재호출 **0건**(남은 배치분만 호출), `cache_misses == 0`, `cache_covered is True`, 행 단위 동일, \"캐시 미커버\" 문구 없음.
2. `test_resume_cache_survives_durable_roundtrip` — 체크포인트를 JSON으로 왕복(Sheets·파일 저장 경로)한 뒤 재개해도 재호출 0건.
3. `test_replay_cache_roundtrip_tolerates_corruption` — 압축·복원 왕복, 손상/타입 오류/빈 값 내성, 실제 배치 규모에서 5배 이상 압축.

기존 `test_resume_cache_miss_still_identical`은 **4-B `test_legacy_checkpoint_cache_miss_still_identical`**로 이름·의도를 바꿔 유지했습니다(구 체크포인트는 예전처럼 재호출되지만 결과는 동일).

전체 스위트: **820 passed + 1 failed**. 실패 1건은 기존 실패 `tests/test_nemotron.py::test_extract_distribution_close_to_original`(`data/extract_metrics.json` 미포함)로, 베이스 `main` `4fbe21a`에서도 동일하게 실패합니다.

## 파일·의존 관계 (①번 PR #30과 겹침 명시)

- 변경: `core/services.py`, `app.py`(4단계 주석 1곳), `tests/test_checkpoint_resume.py`, `UPDATE_LOG.md`
- **①번(이슈 #28) PR #30과 `core/services.py`·`app.py`·`UPDATE_LOG.md`가 겹칩니다.** 코드 위치는 서로 다릅니다 — #30은 `QuestionnaireService.question_summary`(54행 부근)와 파서 프롬프트(2182~2308행), 이 PR은 체크포인트 블록(468~700행)과 `GenerationService`(1030~1290행)입니다. `git merge-tree --write-tree HEAD origin/pickle/28`로 확인한 결과 **`core/services.py`·`app.py`는 자동 병합**되고 **`UPDATE_LOG.md`만 충돌**합니다(두 PR이 같은 날짜 구역 맨 위에 항목을 추가). 나중에 머지되는 쪽이 두 항목을 모두 남기면 됩니다.
- 머지 순서 의존성은 없습니다(지문·체크포인트 형식 불변).
- 라이브 최종 확인: 머지·배포 후 재개가 일어날 때 "캐시 미커버 N건" 문구가 사라지고 재개 소요 시간이 줄어드는지.
