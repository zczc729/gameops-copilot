-- Run after db/schema.sql with psql -X -v ON_ERROR_STOP=1 -f tests/sql/stage_attempt_stamina.sql.
-- All fixtures and assertions run in one transaction, then roll back.
BEGIN;

INSERT INTO ops.account_levels (account_level, required_total_exp)
VALUES (1, 0)
ON CONFLICT DO NOTHING;

INSERT INTO ops.stages (
    stage_id, stage_code, stage_order, base_recommended_power, retry_stamina_cost
)
VALUES
    (-32001, 'sql_stamina_a', 32001, 100, 20),
    (-32002, 'sql_stamina_b', 32002, 100, 20);

INSERT INTO ops.game_versions (
    game_version_id, platform, version_name, released_at
)
VALUES (-32001, 'ios', 'sql_stamina_test', '2025-01-01 00:00+00');

INSERT INTO ops.users (user_id, signup_at, platform, current_stage_id)
VALUES
    (-32001, '2025-01-01 00:00+00', 'ios', -32001),
    (-32002, '2025-01-01 00:00+00', 'ios', -32001);

INSERT INTO ops.sessions (
    session_id, user_id, game_version_id, platform, started_at
)
VALUES
    (-32001, -32001, -32001, 'ios', '2026-09-01 00:00+00'),
    (-32002, -32002, -32001, 'ios', '2026-09-01 00:00+00');

CREATE FUNCTION pg_temp.expect_stage_stamina(
    p_id BIGINT,
    p_session_id BIGINT,
    p_stage_id INTEGER,
    p_attempted_at TIMESTAMPTZ,
    p_result TEXT,
    p_first BOOLEAN,
    p_number INTEGER,
    p_stamina INTEGER,
    p_allowed BOOLEAN
)
RETURNS VOID
LANGUAGE plpgsql
AS $$
DECLARE
    error_message TEXT;
BEGIN
    BEGIN
        INSERT INTO ops.stage_attempts (
            stage_attempt_id, session_id, stage_id, attempted_at, ended_at,
            result, user_power_snapshot, recommended_power_snapshot,
            is_first_attempt, attempt_number, stamina_spent
        )
        VALUES (
            p_id, p_session_id, p_stage_id, p_attempted_at,
            p_attempted_at + INTERVAL '1 minute', p_result, 100, 100,
            p_first, p_number, p_stamina
        );
    EXCEPTION WHEN raise_exception THEN
        GET STACKED DIAGNOSTICS error_message = MESSAGE_TEXT;
        IF p_allowed OR error_message NOT LIKE
            'Stage attempt on stage % must spend % stamina, received %.' THEN
            RAISE;
        END IF;
        RETURN;
    END;

    IF NOT p_allowed THEN
        RAISE EXCEPTION 'Attempt % unexpectedly accepted stamina %.',
            p_id, p_stamina;
    END IF;
END;
$$;

CREATE FUNCTION pg_temp.expect_stamina_update_rejection(p_command TEXT)
RETURNS VOID
LANGUAGE plpgsql
AS $$
DECLARE
    error_message TEXT;
BEGIN
    BEGIN
        EXECUTE p_command;
    EXCEPTION WHEN raise_exception THEN
        GET STACKED DIAGNOSTICS error_message = MESSAGE_TEXT;
        IF error_message NOT LIKE
            'Stage attempt on stage % must spend % stamina, received %.' THEN
            RAISE;
        END IF;
        RETURN;
    END;

    RAISE EXCEPTION 'UPDATE unexpectedly accepted: %', p_command;
END;
$$;

DO $$
BEGIN
    -- The same transaction contains chronological historical inserts.
    PERFORM pg_temp.expect_stage_stamina(-32001, -32001, -32001, '2026-09-01 00:00+00', 'loss', TRUE, 1, 0, TRUE);
    PERFORM pg_temp.expect_stage_stamina(-32002, -32001, -32001, '2026-09-01 01:00+00', 'loss', FALSE, 2, 0, TRUE);
    PERFORM pg_temp.expect_stage_stamina(-32003, -32001, -32001, '2026-09-01 02:00+00', 'interrupted', FALSE, 3, 0, TRUE);
    PERFORM pg_temp.expect_stage_stamina(-32004, -32001, -32001, '2026-09-01 03:00+00', 'win', FALSE, 4, 0, TRUE);
    PERFORM pg_temp.expect_stage_stamina(-32005, -32001, -32001, '2026-09-01 04:00+00', 'win', FALSE, 5, 20, TRUE);
    PERFORM pg_temp.expect_stage_stamina(-32006, -32001, -32001, '2026-09-01 05:00+00', 'loss', FALSE, 6, 20, TRUE);
    PERFORM pg_temp.expect_stage_stamina(-32007, -32001, -32001, '2026-09-01 06:00+00', 'interrupted', FALSE, 7, 0, TRUE);

    -- Clear history belongs to a particular user and stage.
    PERFORM pg_temp.expect_stage_stamina(-32008, -32002, -32001, '2026-09-01 07:00+00', 'loss', TRUE, 1, 0, TRUE);
    PERFORM pg_temp.expect_stage_stamina(-32009, -32001, -32002, '2026-09-01 07:00+00', 'win', TRUE, 1, 0, TRUE);
    PERFORM pg_temp.expect_stage_stamina(-32010, -32001, -32002, '2026-09-01 08:00+00', 'loss', FALSE, 2, 20, TRUE);

    PERFORM pg_temp.expect_stage_stamina(-32011, -32002, -32001, '2026-09-01 08:00+00', 'loss', FALSE, 2, 20, FALSE);
    PERFORM pg_temp.expect_stage_stamina(-32012, -32001, -32001, '2026-09-01 08:00+00', 'win', FALSE, 8, 0, FALSE);
    PERFORM pg_temp.expect_stage_stamina(-32013, -32001, -32001, '2026-09-01 08:00+00', 'loss', FALSE, 8, 0, FALSE);
    PERFORM pg_temp.expect_stage_stamina(-32014, -32001, -32001, '2026-09-01 08:00+00', 'interrupted', FALSE, 8, 20, FALSE);
    -- A future clear cannot charge an earlier historical attempt.
    PERFORM pg_temp.expect_stage_stamina(-32015, -32001, -32001, '2026-09-01 02:30+00', 'loss', FALSE, 4, 20, FALSE);

    -- Changes to the result, owner session, or start time must be rechecked.
    PERFORM pg_temp.expect_stamina_update_rejection(
        'UPDATE ops.stage_attempts SET result = ''loss'' WHERE stage_attempt_id = -32007'
    );
    PERFORM pg_temp.expect_stamina_update_rejection(
        'UPDATE ops.stage_attempts SET session_id = -32002 WHERE stage_attempt_id = -32006'
    );
    PERFORM pg_temp.expect_stamina_update_rejection(
        'UPDATE ops.stage_attempts SET attempted_at = ''2026-09-01 02:30+00'' WHERE stage_attempt_id = -32006'
    );
END;
$$;

ROLLBACK;
