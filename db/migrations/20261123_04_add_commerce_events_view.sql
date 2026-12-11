-- Existing databases only. Run against an explicitly reviewed target.
-- psql -X -v ON_ERROR_STOP=1 -d <explicit-target> -f <this-file>
-- Reader grants are managed separately.
BEGIN;

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

CREATE OR REPLACE VIEW ops.v_commerce_events AS
SELECT
    'payment'::TEXT AS event_type,
    p.payment_id,
    NULL::BIGINT AS refund_id,
    p.user_id,
    pr.product_code,
    p.amount_krw,
    p.status,
    NULL::VARCHAR(30) AS refund_reason,
    p.paid_at AS event_at,
    (p.paid_at AT TIME ZONE 'Asia/Seoul')::DATE AS event_day_kst,
    NULL::TIMESTAMPTZ AS refund_completed_at,
    NULL::DATE AS refund_completed_day_kst
FROM ops.payments p
JOIN ops.products pr
  ON pr.product_id = p.product_id
UNION ALL
SELECT
    'refund'::TEXT,
    p.payment_id,
    r.refund_id,
    p.user_id,
    pr.product_code,
    r.amount_krw,
    r.status,
    r.reason,
    r.requested_at,
    (r.requested_at AT TIME ZONE 'Asia/Seoul')::DATE,
    r.completed_at,
    (r.completed_at AT TIME ZONE 'Asia/Seoul')::DATE
FROM ops.refunds r
JOIN ops.payments p
  ON p.payment_id = r.payment_id
JOIN ops.products pr
  ON pr.product_id = p.product_id;

COMMENT ON VIEW ops.v_commerce_events IS
'결제 1건 또는 환불 1건당 한 행. 성공 결제액은 payment/succeeded, 실제 환불액은 refund/completed 행에서 각각 집계한다.';

COMMENT ON COLUMN ops.v_commerce_events.payment_id IS
'원 결제 ID. 여러 부분 환불이 같은 payment_id를 참조할 수 있다.';

COMMENT ON COLUMN ops.v_commerce_events.refund_id IS
'환불 건의 고유 ID. 결제 행에서는 NULL이다.';

COMMENT ON COLUMN ops.v_commerce_events.amount_krw IS
'결제 행은 원 결제 금액, 환불 행은 해당 환불 건의 금액이다. 합산할 때 event_type과 status를 지정한다.';

COMMENT ON COLUMN ops.v_commerce_events.status IS
'각 이벤트의 원본 상태. 결제는 succeeded/failed/cancelled, 환불은 requested/approved/rejected/completed다.';

COMMENT ON COLUMN ops.v_commerce_events.refund_reason IS
'원본 환불 사유 코드. 결제 행에서는 NULL이다.';

COMMENT ON COLUMN ops.v_commerce_events.event_at IS
'결제 행은 paid_at, 환불 행은 requested_at이다.';

COMMENT ON COLUMN ops.v_commerce_events.event_day_kst IS
'event_at의 Asia/Seoul 기준 달력 날짜다.';

COMMENT ON COLUMN ops.v_commerce_events.refund_completed_at IS
'완료 환불의 기간 집계에 사용하는 원본 completed_at. 결제와 미완료 환불 행에서는 NULL이다.';

COMMENT ON COLUMN ops.v_commerce_events.refund_completed_day_kst IS
'refund_completed_at의 Asia/Seoul 기준 달력 날짜. 완료 시각이 없으면 NULL이다.';

-- 기본 또는 기존 ACL이 신규 뷰를 노출하면 전체 트랜잭션을 중단한다.
DO $commerce_guard$
DECLARE
    commerce_view regclass := 'ops.v_commerce_events'::regclass;
BEGIN
    IF EXISTS (
        SELECT FROM pg_roles r
        WHERE r.rolname IN ('gameops_sql_reader', 'gameops_rag_reader')
          AND has_any_column_privilege(r.oid, commerce_view, 'SELECT')
    ) OR EXISTS (
        SELECT
        FROM (
            SELECT relacl AS acl FROM pg_class WHERE oid = commerce_view
            UNION ALL
            SELECT attacl FROM pg_attribute WHERE attrelid = commerce_view
        ) AS privileges
        CROSS JOIN LATERAL aclexplode(privileges.acl) AS a
        WHERE a.grantee = 0 AND a.privilege_type = 'SELECT'
    ) THEN
        RAISE EXCEPTION 'ops.v_commerce_events: unexpected Reader or PUBLIC SELECT; review default and existing ACLs';
    END IF;
END
$commerce_guard$;

COMMIT;