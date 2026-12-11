-- Existing databases: apply before importing the updated reflected db_tables.
-- DDL only: no backfill, wallet updates or trigger changes.
-- psql -X -v ON_ERROR_STOP=1 -d <explicit-target> -f <this-file>
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

CREATE TABLE ops.historical_payment_grant_snapshots (
    payment_id             BIGINT NOT NULL,
    analysis_start_at      TIMESTAMPTZ NOT NULL,
    grant_diamonds         INTEGER NOT NULL,
    grant_gold             INTEGER NOT NULL,
    grant_material         INTEGER NOT NULL,
    grant_tickets          INTEGER NOT NULL,

    CONSTRAINT pk_historical_payment_grant_snapshots
        PRIMARY KEY (payment_id),

    CONSTRAINT fk_historical_payment_grant_snapshots_payment
        FOREIGN KEY (payment_id)
        REFERENCES ops.payments (payment_id),

    CONSTRAINT ck_historical_payment_grant_snapshots_grants
        CHECK (
            grant_diamonds >= 0
            AND grant_gold >= 0
            AND grant_material >= 0
            AND grant_tickets >= 0
        )
);

COMMENT ON TABLE ops.historical_payment_grant_snapshots IS
'분석 시작 전 성공 결제의 당시 상품 지급 구성. payment_id당 최대 1행. 현재 잔액의 경제 원장이 아니며 payment_grant를 생성하지 않는다. Payment와 같은 외부 transaction에 원자적으로 저장한다.';
COMMENT ON COLUMN ops.historical_payment_grant_snapshots.analysis_start_at IS
'과거 이력을 구분하는 분석 시작 경계. 저장 함수가 payments.paid_at < analysis_start_at 및 succeeded를 검사한다.';
COMMENT ON COLUMN ops.historical_payment_grant_snapshots.grant_material IS
'당시 상품의 growth_material 지급량. 현재 지갑에 반영하지 않는다.';
COMMENT ON COLUMN ops.historical_payment_grant_snapshots.grant_tickets IS
'당시 상품의 gacha_ticket 지급량. 현재 지갑에 반영하지 않는다.';


COMMIT;
