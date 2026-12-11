-- Synthetic sessions and stage attempts for the disposable PostgreSQL test container.
BEGIN;
INSERT INTO ops.users (user_id, signup_at, platform, current_stage_id)
VALUES (1, '2026-01-01 UTC', 'ios', (SELECT min(stage_id) FROM ops.stages));
INSERT INTO ops.sessions
    (session_id, user_id, game_version_id, platform, started_at, ended_at, end_reason)
SELECT id, 1, (SELECT min(game_version_id) FROM ops.game_versions WHERE platform = 'ios'),
       'ios', '2026-10-01 UTC', '2026-10-01 UTC'::timestamptz + elapsed,
       CASE WHEN elapsed IS NOT NULL THEN 'completed' END
FROM (VALUES (1, '3780 seconds'::interval), (2, '7200 seconds'), (3, '0.6 seconds'),
             (4, '1 second'), (5, NULL), (6, '1234567890123.123456 seconds')) AS t(id, elapsed);
INSERT INTO ops.user_characters
    (user_character_id, user_id, character_id, acquired_at, acquisition_source)
SELECT character_id, 1, character_id, '2026-10-01 UTC', 'tutorial'
FROM ops.characters ORDER BY character_id LIMIT 3;
INSERT INTO ops.stage_attempts
    (stage_attempt_id, session_id, stage_id, attempted_at, ended_at, result,
     user_power_snapshot, recommended_power_snapshot, is_first_attempt, attempt_number)
SELECT i, 1, (SELECT min(stage_id) FROM ops.stages),
       '2026-10-01 UTC'::timestamptz + i * interval '1 second',
       '2026-10-01 UTC'::timestamptz + i * interval '1 second',
       'loss', CASE i WHEN 1 THEN 75 WHEN 2 THEN 150 ELSE 80 END, 100, i = 1, i
FROM generate_series(1, 501) AS i;
INSERT INTO ops.stage_party_members
    (stage_attempt_id, slot_number, user_character_id, character_power_snapshot)
SELECT sa.stage_attempt_id, row_number() OVER (PARTITION BY sa.stage_attempt_id ORDER BY uc.user_character_id),
       uc.user_character_id, 25
FROM ops.stage_attempts sa CROSS JOIN ops.user_characters uc;
COMMIT;
