-- Existing databases only. Does not modify refund rows or triggers.
-- Run with psql -X -v ON_ERROR_STOP=1 -d <explicit-target> -f <this-file>.
BEGIN;

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

ALTER TABLE ops.refunds
    DROP CONSTRAINT ck_refunds_reason,
    ADD CONSTRAINT ck_refunds_reason
        CHECK (reason IN ('payment_error', 'balance_complaint', 'purchase_regret'));

COMMIT;
