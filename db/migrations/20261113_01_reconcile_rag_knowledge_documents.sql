-- PostgreSQL 16; UPDATE only. Actual gameops application requires the runbook.
-- Requires session SET gameops.rag_key_reference_reviewed = 'canonical-20261113';
-- Requires session SET gameops.expected_system_identifier = '<reviewed cluster ID>';
BEGIN;
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '30s';
SET LOCAL TIME ZONE 'UTC';
LOCK TABLE ops.knowledge_documents IN SHARE ROW EXCLUSIVE MODE;
DO $migration$
DECLARE
    before_rows jsonb;
    after_rows jsonb;
    actual_rows jsonb;
    seq regclass;
    seq_before record;
    seq_after record;
    changed integer := 0;
    n integer;
BEGIN
    IF current_database() <> 'gameops' OR current_setting('server_version_num')::int / 10000 <> 16 THEN
        RAISE EXCEPTION 'Unexpected database or PostgreSQL major version';
    END IF;
    IF current_setting('gameops.rag_key_reference_reviewed',true) IS DISTINCT FROM 'canonical-20261113'
       OR current_setting('gameops.expected_system_identifier',true) IS DISTINCT FROM
          (SELECT system_identifier::text FROM pg_control_system()) THEN
        RAISE EXCEPTION 'Explicit reference review and cluster identity are required';
    END IF;
    IF EXISTS (SELECT FROM pg_constraint WHERE contype='f' AND confrelid='ops.knowledge_documents'::regclass)
       OR EXISTS (SELECT FROM pg_trigger WHERE tgrelid='ops.knowledge_documents'::regclass AND NOT tgisinternal)
       OR EXISTS (SELECT FROM pg_rules WHERE schemaname='ops' AND tablename='knowledge_documents')
       OR EXISTS (SELECT FROM pg_class WHERE oid='ops.knowledge_documents'::regclass AND (relrowsecurity OR relforcerowsecurity)) THEN
        RAISE EXCEPTION 'Unexpected reference, trigger, rule or RLS; review required';
    END IF;
    IF EXISTS (SELECT FROM pg_depend d JOIN pg_attribute a ON a.attrelid=d.refobjid AND a.attnum=d.refobjsubid
        WHERE d.refclassid='pg_class'::regclass AND d.refobjid='ops.knowledge_documents'::regclass
          AND a.attname='source_key' AND NOT
          ((d.classid='pg_constraint'::regclass AND d.objid IN
              (SELECT oid FROM pg_constraint WHERE conrelid='ops.knowledge_documents'::regclass
               AND conname IN ('ck_knowledge_documents_source_key','uq_knowledge_documents_source_key')))
           OR (d.classid='pg_rewrite'::regclass AND d.objid IN
              (SELECT oid FROM pg_rewrite WHERE ev_class='ops.v_rag_knowledge_documents'::regclass)))) THEN
        RAISE EXCEPTION 'Unexpected source_key dependency';
    END IF;
    IF (SELECT array_agg(attname::text ORDER BY attnum) FROM pg_attribute
        WHERE attrelid='ops.knowledge_documents'::regclass AND attnum>0 AND NOT attisdropped)
        IS DISTINCT FROM ARRAY['document_id','document_type','title','content','created_at',
                              'effective_at','game_version_id','platform','stage_id','source_key']::text[]
        OR NOT EXISTS (SELECT FROM pg_attribute WHERE attrelid='ops.knowledge_documents'::regclass
            AND attname='document_id' AND attidentity='d') THEN
        RAISE EXCEPTION 'Unexpected ten-column schema or identity definition';
    END IF;
    seq := pg_get_serial_sequence('ops.knowledge_documents','document_id')::regclass;
    IF seq IS NULL THEN RAISE EXCEPTION 'Missing identity sequence'; END IF;
    EXECUTE format('SELECT last_value,is_called FROM %s',seq) INTO seq_before;
    SELECT jsonb_agg(to_jsonb(r) ORDER BY document_id) INTO before_rows
    FROM jsonb_populate_recordset(NULL::ops.knowledge_documents, $rows$[{"title": "9월 26일 신규 캐릭터 및 픽업 소환 업데이트", "content": "안녕하세요. 판타지 어드벤쳐 운영팀입니다.\n\n9월 26일 업데이트를 통해 신규 5성 공격형 캐릭터 아데나가 추가됩니다.\n\n아데나는 전투 중 아군의 공격 흐름을 강화하고 연속 공격 효율을 높이는 고유 능력을 보유하고 있습니다. 아데나 픽업 소환과 전용 소환 패키지는 업데이트 적용 이후 이용할 수 있습니다.\n\n업데이트 주요 내용은 다음과 같습니다.\n\n1. 신규 5성 공격형 캐릭터 아데나 추가\n2. 아데나 픽업 소환 배너 추가\n3. 아데나 픽업 소환 패키지 판매 시작\n4. 일부 전투 연출 및 캐릭터 효과 개선\n\n신규 캐릭터의 전투 성능과 이용 현황은 업데이트 이후 지속적으로 확인할 예정입니다.", "platform": null, "stage_id": null, "created_at": "2026-09-26T09:00:00+09:00", "source_key": "patch-note-2026-09-26-adena-release", "document_id": 1, "effective_at": "2026-09-26T10:00:00+09:00", "document_type": "patch_note", "game_version_id": null}, {"title": "9월 27일 초반 스테이지 전투 조정 안내", "content": "안녕하세요. 판타지 어드벤쳐 운영팀입니다.\n\n초반 스테이지의 전투 경험을 정비하기 위해 일부 구간의 권장 전투력 표시와 적 전투 패턴을 조정했습니다.\n\n주요 변경 사항은 다음과 같습니다.\n\n1. 메인 스테이지 1-4 권장 전투력 표시 조정\n2. 스테이지 1-4 적 공격 패턴 및 공격 템포 조정\n3. 일부 초반 스테이지 보상 안내 문구 개선\n4. 자동 전투 중 전투 상황 표시 개선\n\n이번 조정 이후 초반 구간의 클리어율과 반복 도전 현황을 확인하고 있으며, 필요할 경우 추가 조정을 진행하겠습니다.", "platform": null, "stage_id": 4, "created_at": "2026-09-26T23:00:00+09:00", "source_key": "patch-note-2026-09-27-early-stage-tuning", "document_id": 2, "effective_at": "2026-09-27T00:00:00+09:00", "document_type": "patch_note", "game_version_id": null}, {"title": "iOS 1.1.0 일부 전투 구간 앱 종료 현상 안내", "content": "안녕하세요. 판타지 어드벤쳐 운영팀입니다.\n\n9월 29일 배포된 iOS 1.1.0 버전에서 일부 이용자가 메인 스테이지 1-3 전투 진행 중 앱 종료 현상을 경험하는 문제가 확인되었습니다.\n\n현재 발생 조건과 영향을 조사하고 있습니다.\n\n확인된 내용은 다음과 같습니다.\n\n- 대상 플랫폼: iOS\n- 대상 버전: 1.1.0\n- 주요 발생 구간: 메인 스테이지 1-3 전투 진입 및 연출 구간\n- Android 버전에서는 동일한 현상이 확인되지 않음\n\n문제를 경험한 경우 앱을 다시 실행해 주시기 바랍니다. 스태미나 또는 보상 손실이 확인되는 경우 고객센터를 통해 문의해 주시면 확인 후 안내하겠습니다.\n\n수정 일정은 추가 공지를 통해 안내하겠습니다.", "platform": "ios", "stage_id": 3, "created_at": "2026-09-29T12:30:00+09:00", "source_key": "incident-2026-09-29-ios-stage-1-3-crash", "document_id": 3, "effective_at": "2026-09-29T10:00:00+09:00", "document_type": "incident_notice", "game_version_id": 2}, {"title": "iOS 1.1.1 긴급 수정 패치 완료 안내", "content": "안녕하세요. 판타지 어드벤쳐 운영팀입니다.\n\niOS 1.1.0 버전에서 메인 스테이지 1-3 전투 중 앱이 종료되던 현상을 수정한 1.1.1 버전이 배포되었습니다.\n\n확인 결과 특정 전투 연출이 종료되는 과정에서 일부 리소스의 해제 순서가 정상적으로 처리되지 않는 문제가 있었습니다.\n\n수정 사항은 다음과 같습니다.\n\n1. 스테이지 1-3 전투 연출 리소스 처리 순서 수정\n2. 전투 종료 시 메모리 정리 안정성 개선\n3. 비정상 종료 이후 재접속 처리 개선\n\niOS 이용자는 앱스토어에서 1.1.1 버전으로 업데이트해 주시기 바랍니다.\n\n업데이트 이후에도 동일한 문제가 발생하는 경우 고객센터로 문의해 주시기 바랍니다.", "platform": "ios", "stage_id": 3, "created_at": "2026-10-01T18:10:00+09:00", "source_key": "incident-2026-10-01-ios-crash-fixed", "document_id": 4, "effective_at": "2026-10-01T18:00:00+09:00", "document_type": "incident_notice", "game_version_id": 3}, {"title": "신규 캐릭터 및 초반 스테이지 이용 지표 점검 안내", "content": "안녕하세요. 판타지 어드벤쳐 운영팀입니다.\n\n최근 업데이트 이후 신규 캐릭터 아데나의 편성률과 일부 초반 스테이지의 진행 지표를 확인하고 있습니다.\n\n현재 다음 항목을 중심으로 모니터링을 진행하고 있습니다.\n\n- 아데나 보유 및 편성 사용자의 전투 성과\n- 캐릭터 보유 여부에 따른 스테이지 클리어율 차이\n- 메인 스테이지 1-4 반복 도전 횟수\n- 초반 구간 세션 종료 및 재접속 지표\n- 관련 고객센터 문의 추이\n\n데이터 검토 결과에 따라 캐릭터 또는 스테이지 밸런스 조정을 진행할 수 있습니다.\n\n구체적인 변경 사항이 결정되는 경우 별도 패치 노트를 통해 안내하겠습니다.", "platform": null, "stage_id": 4, "created_at": "2026-09-30T17:00:00+09:00", "source_key": "operation-2026-09-30-balance-monitoring", "document_id": 5, "effective_at": "2026-09-30T17:00:00+09:00", "document_type": "operation_notice", "game_version_id": null}, {"title": "유료 상품 결제 및 환불 운영 정책", "content": "판타지 어드벤쳐 유료 상품 결제 및 환불 정책입니다.\n\n1. 결제 오류\n\n중복 결제, 결제 완료 후 상품 미지급, 승인 오류가 확인되는 경우 결제 기록과 지급 기록을 확인한 후 환불 또는 상품 재지급을 진행할 수 있습니다.\n\n2. 상품 사용 이후 환불\n\n구매한 다이아, 소환권, 성장 재료 또는 패키지 구성품을 이미 사용한 경우 원칙적으로 환불이 제한될 수 있습니다.\n\n3. 캐릭터 및 밸런스 관련 문의\n\n캐릭터 성능이나 게임 밸런스에 대한 불만만으로 모든 결제가 자동 환불되는 것은 아닙니다. 다만 운영상 중대한 오류, 잘못된 상품 설명 또는 서비스 장애가 확인된 경우 개별 결제 내역을 검토할 수 있습니다.\n\n4. 부분 환불\n\n하나의 결제 건에 대해 부분 환불이 가능할 수 있으나, 누적 환불 금액은 원 결제 금액을 초과할 수 없습니다.\n\n5. 문의 시 필요 정보\n\n결제 일시, 상품명, 결제 금액, 주문 번호 및 문제 상황을 고객센터 문의에 포함해야 합니다.", "platform": null, "stage_id": null, "created_at": "2026-09-01T10:00:00+09:00", "source_key": "policy-payment-refund-v1", "document_id": 6, "effective_at": "2026-09-01T10:00:00+09:00", "document_type": "refund_policy", "game_version_id": null}]$rows$::jsonb) r;
    SELECT jsonb_agg(to_jsonb(r) ORDER BY document_id) INTO after_rows
    FROM jsonb_populate_recordset(NULL::ops.knowledge_documents, $rows$[{"document_id": 1, "document_type": "patch_note", "title": "9월 26일 신규 캐릭터 및 픽업 소환 업데이트", "content": "안녕하세요. 판타지 어드벤쳐 운영팀입니다.\n\n9월 26일 업데이트를 통해 신규 5성 공격형 캐릭터 아데나가 추가됩니다.\n\n아데나는 전투 중 아군의 공격 흐름을 강화하고 연속 공격 효율을 높이는 고유 능력을 보유하고 있습니다. 아데나 픽업 소환과 전용 소환 패키지는 업데이트 적용 이후 이용할 수 있습니다.\n\n업데이트 주요 내용은 다음과 같습니다.\n\n1. 신규 5성 공격형 캐릭터 아데나 추가\n2. 아데나 픽업 소환 배너 추가\n3. 아데나 픽업 소환 패키지 판매 시작\n4. 일부 전투 연출 및 캐릭터 효과 개선\n\n신규 캐릭터의 전투 성능과 이용 현황은 업데이트 이후 지속적으로 확인할 예정입니다.", "created_at": "2026-09-26 09:00:00+09", "effective_at": "2026-09-26 10:00:00+09", "game_version_id": null, "platform": null, "stage_id": null, "source_key": "patch-note-2026-09-26-adena-release"}, {"document_id": 2, "document_type": "patch_note", "title": "9월 27일 초반 스테이지 전투 조정 안내", "content": "안녕하세요. 판타지 어드벤쳐 운영팀입니다.\n\n초반 스테이지의 전투 경험을 정비하기 위해 일부 구간의 권장 전투력 표시와 적 전투 패턴을 조정했습니다.\n\n주요 변경 사항은 다음과 같습니다.\n\n1. 메인 스테이지 1-4 권장 전투력 표시 조정\n2. 스테이지 1-4 적 공격 패턴 및 공격 템포 조정\n3. 일부 초반 스테이지 보상 안내 문구 개선\n4. 자동 전투 중 전투 상황 표시 개선\n\n이번 조정 이후 초반 구간의 클리어율과 반복 도전 현황을 확인하고 있으며, 필요할 경우 추가 조정을 진행하겠습니다.", "created_at": "2026-09-26 23:00:00+09", "effective_at": "2026-09-27 00:00:00+09", "game_version_id": null, "platform": null, "stage_id": 4, "source_key": "patch-note-2026-09-27-early-stage-tuning"}, {"document_id": 3, "document_type": "incident_notice", "title": "iOS 1.1.0 일부 전투 구간 앱 종료 현상 안내", "content": "안녕하세요. 판타지 어드벤쳐 운영팀입니다.\n\n9월 26일 10:00(KST) 배포된 iOS 1.1.0 버전에서 일부 이용자가 메인 스테이지 1-3 전투 진행 중 앱 종료 현상을 경험하는 문제가 확인되었습니다.\n\n현재 발생 조건과 영향을 조사하고 있습니다.\n\n확인된 내용은 다음과 같습니다.\n\n- 대상 플랫폼: iOS\n- 대상 버전: 1.1.0\n- 주요 발생 구간: 메인 스테이지 1-3 전투 진입 및 연출 구간\n- Android 버전에서는 동일한 현상이 확인되지 않음\n\n문제를 경험한 경우 앱을 다시 실행해 주시기 바랍니다. 스태미나 또는 보상 손실이 확인되는 경우 고객센터를 통해 문의해 주시면 확인 후 안내하겠습니다.\n\n수정 일정은 추가 공지를 통해 안내하겠습니다.", "created_at": "2026-09-26 12:30:00+09", "effective_at": "2026-09-26 10:00:00+09", "game_version_id": 2, "platform": "ios", "stage_id": 3, "source_key": "incident-2026-09-26-ios-stage-1-3-crash"}, {"document_id": 4, "document_type": "incident_notice", "title": "iOS 1.1.1 긴급 수정 패치 완료 안내", "content": "안녕하세요. 판타지 어드벤쳐 운영팀입니다.\n\n9월 28일 18:00(KST), iOS 1.1.0 버전에서 메인 스테이지 1-3 전투 중 앱이 종료되던 현상을 수정한 1.1.1 버전이 배포되었습니다.\n\n확인 결과 특정 전투 연출이 종료되는 과정에서 일부 리소스의 해제 순서가 정상적으로 처리되지 않는 문제가 있었습니다.\n\n수정 사항은 다음과 같습니다.\n\n1. 스테이지 1-3 전투 연출 리소스 처리 순서 수정\n2. 전투 종료 시 메모리 정리 안정성 개선\n3. 비정상 종료 이후 재접속 처리 개선\n\niOS 이용자는 앱스토어에서 1.1.1 버전으로 업데이트해 주시기 바랍니다.\n\n업데이트 이후에도 동일한 문제가 발생하는 경우 고객센터로 문의해 주시기 바랍니다.", "created_at": "2026-09-28 18:10:00+09", "effective_at": "2026-09-28 18:00:00+09", "game_version_id": 3, "platform": "ios", "stage_id": 3, "source_key": "incident-2026-09-28-ios-crash-fixed"}, {"document_id": 5, "document_type": "operation_notice", "title": "신규 캐릭터 및 초반 스테이지 이용 지표 점검 안내", "content": "안녕하세요. 판타지 어드벤쳐 운영팀입니다.\n\n최근 업데이트 이후 신규 캐릭터 아데나의 편성률과 일부 초반 스테이지의 진행 지표를 확인하고 있습니다.\n\n현재 다음 항목을 중심으로 모니터링을 진행하고 있습니다.\n\n- 아데나 보유 및 편성 사용자의 전투 성과\n- 캐릭터 보유 여부에 따른 스테이지 클리어율 차이\n- 메인 스테이지 1-4 반복 도전 횟수\n- 초반 구간 세션 종료 및 재접속 지표\n- 관련 고객센터 문의 추이\n\n데이터 검토 결과에 따라 캐릭터 또는 스테이지 밸런스 조정을 진행할 수 있습니다.\n\n구체적인 변경 사항이 결정되는 경우 별도 패치 노트를 통해 안내하겠습니다.", "created_at": "2026-09-30 17:00:00+09", "effective_at": "2026-09-30 17:00:00+09", "game_version_id": null, "platform": null, "stage_id": 4, "source_key": "operation-2026-09-30-balance-monitoring"}, {"document_id": 6, "document_type": "refund_policy", "title": "유료 상품 결제 및 환불 운영 정책", "content": "판타지 어드벤쳐 유료 상품 결제 및 환불 정책입니다.\n\n환불 사유는 요청의 원인을 뜻하며 다음 코드로 구분합니다.\n- payment_error: 중복 결제, 상품 미지급 등 결제 처리 오류\n- balance_complaint: 아데나 캐릭터 및 관련 상품의 밸런스 불만\n- purchase_regret: 정상 구매 이후 단순 변심 또는 구매 후회\n\n환불 요청이 반드시 승인되는 것은 아니며, 승인 여부는 아래 운영 정책에 따라 개별 검토합니다.\n\n1. 결제 오류\n\n중복 결제, 결제 완료 후 상품 미지급, 승인 오류가 확인되는 경우 결제 기록과 지급 기록을 확인한 후 환불 또는 상품 재지급을 진행할 수 있습니다.\n\n2. 상품 사용 이후 환불\n\n구매한 다이아, 소환권, 성장 재료 또는 패키지 구성품을 이미 사용한 경우 원칙적으로 환불이 제한될 수 있습니다.\n\n3. 캐릭터 및 밸런스 관련 문의\n\n캐릭터 성능이나 게임 밸런스에 대한 불만만으로 모든 결제가 자동 환불되는 것은 아닙니다. 다만 운영상 중대한 오류, 잘못된 상품 설명 또는 서비스 장애가 확인된 경우 개별 결제 내역을 검토할 수 있습니다.\n\n4. 부분 환불\n\n하나의 결제 건에 대해 부분 환불이 가능할 수 있으나, 누적 환불 금액은 원 결제 금액을 초과할 수 없습니다.\n환불 금액은 양수여야 하며, 개별 환불 금액도 원 결제 금액을 초과할 수 없습니다.\n\n5. 문의 시 필요 정보\n\n결제 일시, 상품명, 결제 금액, 주문 번호 및 문제 상황을 고객센터 문의에 포함해야 합니다.\n\n6. 단순 변심 및 구매 후회\n\n정상 구매 이후 단순 변심이나 구매 후회를 사유로 환불을 요청할 수 있습니다. 다만 단순 변심은 자동 승인 사유가 아닙니다. 이미 지급된 상품을 사용했다면 위 상품 사용 이후 환불 원칙에 따라 환불이 제한될 수 있습니다.", "created_at": "2026-09-01 10:00:00+09", "effective_at": "2026-09-01 10:00:00+09", "game_version_id": null, "platform": null, "stage_id": null, "source_key": "policy-payment-refund-v1"}]$rows$::jsonb) r;
    SELECT jsonb_agg(to_jsonb(d) ORDER BY document_id) INTO actual_rows FROM ops.knowledge_documents d;
    IF actual_rows IS DISTINCT FROM before_rows AND actual_rows IS DISTINCT FROM after_rows THEN
        RAISE EXCEPTION 'Unexpected six-document snapshot (missing, duplicate, partial or modified state)';
    END IF;
    IF actual_rows IS NOT DISTINCT FROM before_rows THEN
        UPDATE ops.knowledge_documents d SET content=e.content,created_at=e.created_at,
            effective_at=e.effective_at,source_key=e.source_key
        FROM jsonb_populate_recordset(NULL::ops.knowledge_documents,after_rows) e
        WHERE d.document_id=e.document_id AND d.document_id IN (3,4);
        GET DIAGNOSTICS changed = ROW_COUNT;
        UPDATE ops.knowledge_documents d SET content=e.content
        FROM jsonb_populate_recordset(NULL::ops.knowledge_documents,after_rows) e
        WHERE d.document_id=e.document_id AND d.document_id=6;
        GET DIAGNOSTICS n = ROW_COUNT;
        changed := changed+n;
        IF changed <> 3 THEN RAISE EXCEPTION 'Unexpected UPDATE count'; END IF;
    END IF;
    SELECT jsonb_agg(to_jsonb(d) ORDER BY document_id) INTO actual_rows FROM ops.knowledge_documents d;
    IF actual_rows IS DISTINCT FROM after_rows THEN RAISE EXCEPTION 'Full ten-column postcondition failed'; END IF;
    IF (SELECT jsonb_agg(to_jsonb(v) ORDER BY document_id) FROM ops.v_rag_knowledge_documents v)
        IS DISTINCT FROM after_rows THEN RAISE EXCEPTION 'RAG view postcondition failed'; END IF;
    EXECUTE format('SELECT last_value,is_called FROM %s',seq) INTO seq_after;
    IF seq_before IS DISTINCT FROM seq_after THEN RAISE EXCEPTION 'Identity sequence changed'; END IF;
    RAISE NOTICE 'RAG reconciliation updated % rows',changed;
END
$migration$;
COMMIT;
