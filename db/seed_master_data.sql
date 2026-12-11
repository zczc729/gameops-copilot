BEGIN;

-- ============================================================
-- GameOps Copilot Master Data Seed v0.1
--
-- 실행 전제:
--   db/schema.sql 실행 완료
--
-- 포함 데이터:
--   1. 캐릭터 8명
--   2. 메인 스테이지 10개
--   3. iOS / Android 게임 버전
--   4. 판매 상품
--   5. 계정 레벨 100개
--
-- 포함하지 않는 데이터:
--   - 사용자
--   - 사건 주입 규칙
--   - Ground Truth
--   - 세션 및 전투 로그
-- ============================================================


-- ============================================================
-- 1. 캐릭터 기준 데이터
-- ============================================================

INSERT INTO ops.characters (
    character_id,
    character_code,
    name,
    rarity,
    role,
    released_at,
    is_pickup,
    is_active
)
VALUES
    (
        1,
        'ARON',
        '아론',
        3,
        'attack',
        '2026-01-10 10:00:00+09',
        FALSE,
        TRUE
    ),
    (
        2,
        'BRAM',
        '브람',
        4,
        'defense',
        '2026-01-10 10:00:00+09',
        FALSE,
        TRUE
    ),
    (
        3,
        'SERIN',
        '세린',
        4,
        'support',
        '2026-01-10 10:00:00+09',
        FALSE,
        TRUE
    ),
    (
        4,
        'KAIL',
        '카일',
        4,
        'attack',
        '2026-02-12 10:00:00+09',
        FALSE,
        TRUE
    ),
    (
        5,
        'ELIA',
        '엘리아',
        5,
        'support',
        '2026-03-20 10:00:00+09',
        FALSE,
        TRUE
    ),
    (
        6,
        'VARGON',
        '바르곤',
        5,
        'defense',
        '2026-04-17 10:00:00+09',
        FALSE,
        TRUE
    ),
    (
        7,
        'LIANA',
        '리아나',
        5,
        'attack',
        '2026-06-05 10:00:00+09',
        FALSE,
        TRUE
    ),
    (
        8,
        'ADENA',
        '아데나',
        5,
        'attack',
        '2026-09-26 10:00:00+09',
        TRUE,
        TRUE
    )
ON CONFLICT (character_id)
DO UPDATE SET
    character_code = EXCLUDED.character_code,
    name = EXCLUDED.name,
    rarity = EXCLUDED.rarity,
    role = EXCLUDED.role,
    released_at = EXCLUDED.released_at,
    is_pickup = EXCLUDED.is_pickup,
    is_active = EXCLUDED.is_active;


-- ============================================================
-- 2. 스테이지 기준 데이터
-- ============================================================

INSERT INTO ops.stages (
    stage_id,
    stage_code,
    stage_order,
    base_recommended_power,
    first_clear_gold,
    repeat_clear_gold,
    first_clear_material,
    repeat_clear_material,
    account_exp,
    retry_stamina_cost,
    is_active
)
VALUES
    (
        1,
        '1-1',
        1,
        700,
        3000,
        600,
        120,
        25,
        100,
        20,
        TRUE
    ),
    (
        2,
        '1-2',
        2,
        850,
        3500,
        700,
        140,
        30,
        120,
        20,
        TRUE
    ),
    (
        3,
        '1-3',
        3,
        1000,
        4000,
        800,
        160,
        35,
        140,
        20,
        TRUE
    ),
    (
        4,
        '1-4',
        4,
        1200,
        5000,
        900,
        200,
        40,
        170,
        20,
        TRUE
    ),
    (
        5,
        '1-5',
        5,
        1450,
        6000,
        1050,
        240,
        50,
        200,
        20,
        TRUE
    ),
    (
        6,
        '1-6',
        6,
        1750,
        7000,
        1200,
        280,
        60,
        240,
        20,
        TRUE
    ),
    (
        7,
        '1-7',
        7,
        2100,
        8500,
        1400,
        340,
        70,
        280,
        20,
        TRUE
    ),
    (
        8,
        '1-8',
        8,
        2500,
        10000,
        1650,
        400,
        85,
        330,
        20,
        TRUE
    ),
    (
        9,
        '1-9',
        9,
        3000,
        12000,
        1900,
        480,
        100,
        390,
        20,
        TRUE
    ),
    (
        10,
        '1-10',
        10,
        3600,
        15000,
        2300,
        600,
        125,
        470,
        20,
        TRUE
    )
ON CONFLICT (stage_id)
DO UPDATE SET
    stage_code = EXCLUDED.stage_code,
    stage_order = EXCLUDED.stage_order,
    base_recommended_power = EXCLUDED.base_recommended_power,
    first_clear_gold = EXCLUDED.first_clear_gold,
    repeat_clear_gold = EXCLUDED.repeat_clear_gold,
    first_clear_material = EXCLUDED.first_clear_material,
    repeat_clear_material = EXCLUDED.repeat_clear_material,
    account_exp = EXCLUDED.account_exp,
    retry_stamina_cost = EXCLUDED.retry_stamina_cost,
    is_active = EXCLUDED.is_active;


-- ============================================================
-- 3. 게임 버전 기준 데이터
-- ============================================================

-- 관측 기간:
--   2026-09-25 ~ 2026-10-01
--
-- iOS 장애 버전:
--   iOS 1.1.0
--
-- 장애 발생:
--   2026-09-26 10:00 KST
--
-- 긴급 수정 버전:
--   iOS 1.1.1
--   2026-09-28 18:00 KST
--   장애 기간은 시작 포함·종료 제외인 56시간이다.

INSERT INTO ops.game_versions (
    game_version_id,
    platform,
    version_name,
    released_at,
    retired_at,
    release_channel
)
VALUES
    (
        1,
        'ios',
        '1.0.0',
        '2026-01-28 00:00:00+09',
        '2026-09-26 10:00:00+09',
        'production'
    ),
    (
        2,
        'ios',
        '1.1.0',
        '2026-09-26 10:00:00+09',
        '2026-09-28 18:00:00+09',
        'production'
    ),
    (
        3,
        'ios',
        '1.1.1',
        '2026-09-28 18:00:00+09',
        NULL,
        'production'
    ),
    (
        4,
        'android',
        '1.0.0',
        '2026-01-28 00:00:00+09',
        '2026-09-29 10:00:00+09',
        'production'
    ),
    (
        5,
        'android',
        '1.1.0',
        '2026-09-29 10:00:00+09',
        NULL,
        'production'
    )
ON CONFLICT (game_version_id)
DO UPDATE SET
    platform = EXCLUDED.platform,
    version_name = EXCLUDED.version_name,
    released_at = EXCLUDED.released_at,
    retired_at = EXCLUDED.retired_at,
    release_channel = EXCLUDED.release_channel;


-- ============================================================
-- 4. 판매 상품 기준 데이터
-- ============================================================

INSERT INTO ops.products (
    product_id,
    product_code,
    name,
    product_type,
    price_krw,
    grant_diamonds,
    grant_gold,
    grant_material,
    grant_tickets,
    is_repeatable,
    is_active
)
VALUES
    (
        1,
        'MONTHLY_PASS',
        '모험가 월정액',
        'monthly_pass',
        9900,
        300,
        0,
        0,
        0,
        FALSE,
        TRUE
    ),
    (
        2,
        'STARTER_PACK',
        '초보자 성장 패키지',
        'starter_pack',
        4900,
        100,
        100000,
        1200,
        10,
        FALSE,
        TRUE
    ),
    (
        3,
        'DIAMOND_SMALL',
        '다이아 120개',
        'diamond',
        1200,
        120,
        0,
        0,
        0,
        TRUE,
        TRUE
    ),
    (
        4,
        'DIAMOND_MEDIUM',
        '다이아 1,300개',
        'diamond',
        11900,
        1300,
        0,
        0,
        0,
        TRUE,
        TRUE
    ),
    (
        5,
        'ADENA_GACHA_PACK',
        '아데나 픽업 소환 패키지',
        'gacha_pack',
        33000,
        500,
        0,
        0,
        30,
        TRUE,
        TRUE
    )
ON CONFLICT (product_id)
DO UPDATE SET
    product_code = EXCLUDED.product_code,
    name = EXCLUDED.name,
    product_type = EXCLUDED.product_type,
    price_krw = EXCLUDED.price_krw,
    grant_diamonds = EXCLUDED.grant_diamonds,
    grant_gold = EXCLUDED.grant_gold,
    grant_material = EXCLUDED.grant_material,
    grant_tickets = EXCLUDED.grant_tickets,
    is_repeatable = EXCLUDED.is_repeatable,
    is_active = EXCLUDED.is_active;


-- ============================================================
-- 5. 계정 레벨 기준 데이터
-- ============================================================

INSERT INTO ops.account_levels (
    account_level,
    required_total_exp
)
VALUES
    (1, 0),
    (2, 100),
    (3, 400),
    (4, 900),
    (5, 1600),
    (6, 2500),
    (7, 3600),
    (8, 4900),
    (9, 6400),
    (10, 8100),
    (11, 10000),
    (12, 12100),
    (13, 14400),
    (14, 16900),
    (15, 19600),
    (16, 22500),
    (17, 25600),
    (18, 28900),
    (19, 32400),
    (20, 36100),
    (21, 40000),
    (22, 44100),
    (23, 48400),
    (24, 52900),
    (25, 57600),
    (26, 62500),
    (27, 67600),
    (28, 72900),
    (29, 78400),
    (30, 84100),
    (31, 90000),
    (32, 96100),
    (33, 102400),
    (34, 108900),
    (35, 115600),
    (36, 122500),
    (37, 129600),
    (38, 136900),
    (39, 144400),
    (40, 152100),
    (41, 160000),
    (42, 168100),
    (43, 176400),
    (44, 184900),
    (45, 193600),
    (46, 202500),
    (47, 211600),
    (48, 220900),
    (49, 230400),
    (50, 240100),
    (51, 250000),
    (52, 260100),
    (53, 270400),
    (54, 280900),
    (55, 291600),
    (56, 302500),
    (57, 313600),
    (58, 324900),
    (59, 336400),
    (60, 348100),
    (61, 360000),
    (62, 372100),
    (63, 384400),
    (64, 396900),
    (65, 409600),
    (66, 422500),
    (67, 435600),
    (68, 448900),
    (69, 462400),
    (70, 476100),
    (71, 490000),
    (72, 504100),
    (73, 518400),
    (74, 532900),
    (75, 547600),
    (76, 562500),
    (77, 577600),
    (78, 592900),
    (79, 608400),
    (80, 624100),
    (81, 640000),
    (82, 656100),
    (83, 672400),
    (84, 688900),
    (85, 705600),
    (86, 722500),
    (87, 739600),
    (88, 756900),
    (89, 774400),
    (90, 792100),
    (91, 810000),
    (92, 828100),
    (93, 846400),
    (94, 864900),
    (95, 883600),
    (96, 902500),
    (97, 921600),
    (98, 940900),
    (99, 960400),
    (100, 980100)
ON CONFLICT (account_level)
DO UPDATE SET
    required_total_exp = EXCLUDED.required_total_exp;


-- ============================================================
-- 6. Identity Sequence 동기화
-- ============================================================

SELECT SETVAL(
    PG_GET_SERIAL_SEQUENCE(
        'ops.characters',
        'character_id'
    ),
    (
        SELECT MAX(character_id)
        FROM ops.characters
    ),
    TRUE
);

SELECT SETVAL(
    PG_GET_SERIAL_SEQUENCE(
        'ops.stages',
        'stage_id'
    ),
    (
        SELECT MAX(stage_id)
        FROM ops.stages
    ),
    TRUE
);

SELECT SETVAL(
    PG_GET_SERIAL_SEQUENCE(
        'ops.game_versions',
        'game_version_id'
    ),
    (
        SELECT MAX(game_version_id)
        FROM ops.game_versions
    ),
    TRUE
);

SELECT SETVAL(
    PG_GET_SERIAL_SEQUENCE(
        'ops.products',
        'product_id'
    ),
    (
        SELECT MAX(product_id)
        FROM ops.products
    ),
    TRUE
);


-- ============================================================
-- 7. 기본 데이터 검증
-- ============================================================

DO $$
DECLARE
    character_count           INTEGER;
    stage_count               INTEGER;
    version_count             INTEGER;
    product_count             INTEGER;
    account_level_count       INTEGER;
    min_account_level         SMALLINT;
    max_account_level         SMALLINT;
    level_1_required_exp      INTEGER;
    non_increasing_exp_count  INTEGER;
    adena_count               INTEGER;
BEGIN
    SELECT COUNT(*)
    INTO character_count
    FROM ops.characters;

    SELECT COUNT(*)
    INTO stage_count
    FROM ops.stages;

    SELECT COUNT(*)
    INTO version_count
    FROM ops.game_versions;

    SELECT COUNT(*)
    INTO product_count
    FROM ops.products;

    SELECT
        COUNT(*),
        MIN(account_level),
        MAX(account_level)
    INTO
        account_level_count,
        min_account_level,
        max_account_level
    FROM ops.account_levels;

    SELECT required_total_exp
    INTO level_1_required_exp
    FROM ops.account_levels
    WHERE account_level = 1;

    SELECT COUNT(*)
    INTO non_increasing_exp_count
    FROM (
        SELECT
            required_total_exp,
            LAG(required_total_exp) OVER (
                ORDER BY account_level
            ) AS previous_required_total_exp
        FROM ops.account_levels
    ) AS account_level_progression
    WHERE previous_required_total_exp IS NOT NULL
      AND required_total_exp <= previous_required_total_exp;

    SELECT COUNT(*)
    INTO adena_count
    FROM ops.characters
    WHERE character_code = 'ADENA'
      AND rarity = 5
      AND role = 'attack'
      AND is_pickup = TRUE;

    IF character_count < 8 THEN
        RAISE EXCEPTION
            'Expected at least 8 characters, found %.',
            character_count;
    END IF;

    IF stage_count < 10 THEN
        RAISE EXCEPTION
            'Expected at least 10 stages, found %.',
            stage_count;
    END IF;

    IF version_count < 5 THEN
        RAISE EXCEPTION
            'Expected at least 5 game versions, found %.',
            version_count;
    END IF;

    IF product_count < 5 THEN
        RAISE EXCEPTION
            'Expected at least 5 products, found %.',
            product_count;
    END IF;

    IF account_level_count <> 100 THEN
        RAISE EXCEPTION
            'Expected exactly 100 account levels, found %.',
            account_level_count;
    END IF;

    IF min_account_level <> 1 OR max_account_level <> 100 THEN
        RAISE EXCEPTION
            'Expected account level range 1 to 100, found % to %.',
            min_account_level,
            max_account_level;
    END IF;

    IF level_1_required_exp <> 0 THEN
        RAISE EXCEPTION
            'Expected account level 1 required_total_exp to be 0, found %.',
            level_1_required_exp;
    END IF;

    IF non_increasing_exp_count <> 0 THEN
        RAISE EXCEPTION
            'Expected required_total_exp to strictly increase by account level, found % invalid transitions.',
            non_increasing_exp_count;
    END IF;

    IF adena_count <> 1 THEN
        RAISE EXCEPTION
            'Expected exactly one active 5-star attack pickup ADENA, found %.',
            adena_count;
    END IF;
END;
$$;


COMMIT;


-- ============================================================
-- 8. 실행 후 확인용 조회
-- ============================================================

SELECT
    character_id,
    character_code,
    name,
    rarity,
    role,
    is_pickup,
    released_at
FROM ops.characters
ORDER BY character_id;


SELECT
    stage_id,
    stage_code,
    stage_order,
    base_recommended_power,
    retry_stamina_cost
FROM ops.stages
ORDER BY stage_order;


SELECT
    game_version_id,
    platform,
    version_name,
    released_at,
    retired_at
FROM ops.game_versions
ORDER BY platform, released_at;


SELECT
    product_id,
    product_code,
    name,
    product_type,
    price_krw,
    grant_diamonds,
    grant_gold,
    grant_material,
    grant_tickets
FROM ops.products
ORDER BY product_id;


SELECT
    account_level,
    required_total_exp
FROM ops.account_levels
ORDER BY account_level;
