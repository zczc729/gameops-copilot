"""Generate exactly 100 users / 7 days in a new disposable DB and audit aggregates.

No application DB imports occur before the shared isolated database bootstrap.
--hold accepts `audit` to reload the query file, and `exit` to drop this run's DB.
Query files contain named SELECT statements; only bounded aggregate results belong
in them. Existing databases are never selected, initialized, or cleaned up.
"""
import argparse
from contextlib import ExitStack
from datetime import datetime
import hashlib
import json
import logging
import os
from pathlib import Path
import sys
import time
import traceback

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))


def observe_incident_a(service, cleanup, result):
    """Observe returned facts only; never alter a decision, timestamp, wallet or RNG."""
    from collections import Counter
    from datetime import timedelta
    from src.generators.incident_a_generator import combine_incident_a_login_probability
    pending = {}
    telemetry = result['incident_a_execution'] = dict(actions={}, cs_trials={}, logins={}, natural_ends={})
    exits = result['session_end_execution'] = dict(loss_choices=[], ends=[], sessions=[])
    actions, trials = Counter(), Counter()
    observe = service._observe_analysis_incident_a
    finish = service._finish_stage_attempt_step
    generate = service._generate_daily_analysis_sessions
    end = service._settle_analysis_natural_end
    execute = service._execute_analysis_session

    def affected(context, record):
        return service._is_stage_difficulty_incident_target(record['stage_id'], record['attempted_at'],
            context.platform, context.game_version_id, context.difficulty_incident_rule)

    def observe_step(context, state, session, storage, step):
        checked = state.difficulty_cs_checked
        value = observe(context,state,session,storage,step)
        if value is not None:
            profile = context.user_profile.player_type
            pending[id(storage.cursor)] = (profile,storage.cursor.consecutive_loss_count+1,value['long_stay'])
            if not checked and state.difficulty_cs_checked:
                trials[profile] += 1
                telemetry['cs_trials'] = dict(trials)
        return value

    def finish_step(context, cursor, **kwargs):
        step = cursor.pending_attempt
        value = finish(context,cursor,**kwargs)
        if step is not None and step.attempt_record['result'] == 'loss':
            record = step.attempt_record
            exits['loss_choices'].append(dict(session_id=context.session_id, player_type=context.player_type,
                stage_id=record['stage_id'], ended_at=record['ended_at'], incident_a=affected(context,record),
                action=cursor.last_post_loss_action))
        info = pending.pop(id(cursor),None)
        if info is not None:
            key = '|'.join(map(str,(*info,cursor.last_post_loss_action)))
            actions[key] += 1
            telemetry['actions'] = dict(actions)
        return value

    def generate_day(context, state, day, reconnections):
        base = float(context.user_profile.login_probability)
        crash = state.next_day_login_probabilities.get(day,base)
        penalties = state.difficulty_day_penalties.get(day-timedelta(days=1),{})
        probability = combine_incident_a_login_probability(base,crash,penalties)
        records = generate(context,state,day,reconnections)
        decision = state.d1_decisions.get(day) or state.general_login_decisions.get(day)
        if decision is not None:
            probability = decision.probability
        key = '|'.join((context.user_profile.player_type,','.join(sorted(penalties)) or 'none',
                        str(round(crash,6)),str(round(probability,6))))
        entry = telemetry['logins'].setdefault(key,dict(days=0,planned_login_days=0))
        entry['days'] += 1
        entry['planned_login_days'] += bool(records)
        return records

    def settle_end(context,state,runtime,session,at):
        from sqlalchemy import text
        planned = (session.record['ended_at']-session.record['started_at']).total_seconds()
        elapsed = (at-session.record['started_at']).total_seconds()
        record = runtime.stage_cursor.result.stage_attempt_records[-1]
        incident = affected(runtime.stage_storage.context, record)
        def saved_prefix():
            return [dict(row) for row in context.connection.execute(text('''
                SELECT resource_transaction_id,resource_type,amount_delta,balance_after,
                    transaction_type,occurred_at FROM ops.resource_transactions
                WHERE session_id=:sid AND occurred_at<=:at ORDER BY resource_transaction_id
            '''),dict(sid=session.session_id,at=at)).mappings()]
        before = saved_prefix()
        value = end(context,state,runtime,session,at)
        after = saved_prefix()
        cancelled = runtime.timeline_cursor.plan.cancelled_payments
        exits['ends'].append(dict(user_id=context.user_profile.user_id, session_id=session.session_id,
            player_type=context.user_profile.player_type, stage_id=record['stage_id'], ended_at=at,
            incident_a=incident, planned_seconds=planned, actual_seconds=elapsed,
            prefix_before=before, prefix_after=after,
            cancelled_payments=[dict(sequence=p.payment_sequence,paid_at=p.paid_at) for p in cancelled]))
        if incident:
            entry = telemetry['natural_ends'].setdefault(context.user_profile.player_type,
                dict(sessions=0,planned_seconds=0,actual_seconds=0))
            entry['sessions'] += 1
            entry['planned_seconds'] += planned
            entry['actual_seconds'] += elapsed
        return value

    def execute_session(context, state, session):
        planned = (session.record['ended_at']-session.record['started_at']).total_seconds()
        value = execute(context, state, session)
        exits['sessions'].append(dict(user_id=context.user_profile.user_id, session_id=session.session_id,
            player_type=context.user_profile.player_type, started_at=session.record['started_at'],
            ended_at=session.record['ended_at'], end_reason=session.record['end_reason'],
            planned_seconds=planned, actual_seconds=(session.record['ended_at']-session.record['started_at']).total_seconds()))
        return value

    for name,old,new in (
        ('_observe_analysis_incident_a',observe,observe_step),
        ('_finish_stage_attempt_step',finish,finish_step),
        ('_generate_daily_analysis_sessions',generate,generate_day),
        ('_settle_analysis_natural_end',end,settle_end),
        ('_execute_analysis_session',execute,execute_session),
    ):
        setattr(service,name,new)
        cleanup.callback(setattr,service,name,old)


def observe_d1(cleanup, result):
    """Record actual D1 service returns, including bootstrap, without extra draws."""
    from dataclasses import asdict
    from src.services import data_generation_service as owner, d1_bootstrap_service as bootstrap
    decisions = result['d1_execution'] = []
    for module, phase in ((bootstrap, 'before_analysis'), (owner, 'analysis')):
        original = module.decide_d1_login_with_connection
        def wrap(*args, _original=original, _phase=phase, **kwargs):
            value = _original(*args, **kwargs)
            decisions.append(dict(phase=_phase, **asdict(value)))
            return value
        setattr(module, 'decide_d1_login_with_connection', wrap)
        cleanup.callback(setattr, module, 'decide_d1_login_with_connection', original)


def observe_diamond_gacha(service, cleanup, result):
    """Observe existing receipts/decisions, never supply results or consume owner RNG."""
    from dataclasses import asdict
    from src.services import diamond_gacha_service as diamond
    from src.generators.diamond_gacha_generator import diamond_gacha_rng, has_diamond_gacha_candidates
    from src.repositories.user_character_repository import fetch_user_character_state
    from src.generation_config import DIAMOND_GACHA_PROBABILITIES, GAME_TIMEZONE
    from sqlalchemy import text
    telemetry = result['diamond_gacha_execution'] = dict(opportunities=[], trials=[], decisions=[])
    original, trial = service._try_analysis_diamond_gacha, diamond.should_use_diamond_gacha
    active = [None]

    def draw(player_type, random_seed, day):
        expected_draw = diamond_gacha_rng(random_seed,day,'decision').random()
        value = trial(player_type,random_seed,day)
        telemetry['trials'].append(dict(user_id=active[0],day=day,player_type=player_type,
            probability=DIAMOND_GACHA_PROBABILITIES[player_type],draw=expected_draw,selected=value,
            expected_outcome_matches=value==(expected_draw<DIAMOND_GACHA_PROBABILITIES[player_type])))
        return value

    def opportunity(context, state, session):
        at = session.diamond_gacha_at
        day = at.astimezone(GAME_TIMEZONE).date() if at is not None else None
        before = context.rng.getstate()
        cached = day in state.diamond_gacha_decisions
        row = dict(user_id=context.user_profile.user_id,session_id=session.session_id,
            scheduled_at=at,ended_at=session.record['ended_at'],end_reason=session.record['end_reason'],cached=cached)
        valid = (at is not None and session.record['end_reason']=='logout' and at==session.record['ended_at']
            and service._event_is_in_analysis_period(context,at)
            and service._mission_session_time_range(session,day) is not None)
        row['valid_opportunity'] = valid
        if valid and not cached:
            row['diamond_balance'] = context.connection.execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type='diamond'"),dict(uid=context.user_profile.user_id)).scalar_one_or_none() or 0
            row['candidate_eligible'] = has_diamond_gacha_candidates(context.characters_by_id,
                fetch_user_character_state(context.connection,context.user_profile.user_id)[0],at)
        active[0] = context.user_profile.user_id
        try:
            value = original(context,state,session)
        finally:
            active[0] = None
        row['owner_rng_unchanged'] = before==context.rng.getstate()
        row['new_decision'] = not cached and day in state.diamond_gacha_decisions
        if row['new_decision']:
            telemetry['decisions'].append(asdict(state.diamond_gacha_decisions[day]))
        telemetry['opportunities'].append(row)
        return value

    for module,name,old,new in ((service,'_try_analysis_diamond_gacha',original,opportunity),
                               (diamond,'should_use_diamond_gacha',trial,draw)):
        setattr(module,name,new)
        cleanup.callback(setattr,module,name,old)


def observe_free_gacha(service, cleanup, result):
    """Read actual post-paid candidate state and free receipts; never supply a draw."""
    from dataclasses import asdict
    from src.services import free_gacha_service as free
    from src.generators.free_gacha_generator import free_gacha_rng, has_free_gacha_candidates
    from src.repositories.user_character_repository import fetch_user_character_state
    from src.generation_config import FREE_GACHA_PROBABILITIES, GAME_TIMEZONE
    from sqlalchemy import text
    telemetry = result['free_gacha_execution'] = dict(opportunities=[], trials=[], decisions=[])
    original, trial = service._try_analysis_free_gacha, free.should_use_free_gacha
    active = [None]

    def draw(player_type, random_seed, day):
        expected = free_gacha_rng(random_seed,day,'decision').random()
        value = trial(player_type,random_seed,day)
        telemetry['trials'].append(dict(user_id=active[0],day=day,player_type=player_type,
            probability=FREE_GACHA_PROBABILITIES[player_type],draw=expected,selected=value,
            expected_outcome_matches=value==(expected<FREE_GACHA_PROBABILITIES[player_type])))
        return value

    def opportunity(context, state, session):
        at = session.free_gacha_at
        day = at.astimezone(GAME_TIMEZONE).date() if at is not None else None
        before = context.rng.getstate()
        cached = day in state.free_gacha_decisions
        row = dict(user_id=context.user_profile.user_id,session_id=session.session_id,
            random_seed=context.user_profile.random_seed,scheduled_at=at,
            ended_at=session.record['ended_at'],end_reason=session.record['end_reason'],cached=cached)
        valid = (at is not None and session.record['end_reason']=='logout' and at==session.record['ended_at']
            and service._event_is_in_analysis_period(context,at)
            and service._mission_session_time_range(session,day) is not None)
        row['valid_opportunity'] = valid
        connection, uid = context.connection, context.user_profile.user_id
        def wallets():
            return dict(connection.execute(text('SELECT resource_type,balance FROM ops.user_resources WHERE user_id=:uid'),dict(uid=uid)).all())
        def ledger_count():
            return connection.execute(text('SELECT count(*) FROM ops.resource_transactions WHERE user_id=:uid'),dict(uid=uid)).scalar_one()
        wallet_before, count_before = wallets(), ledger_count()
        row['wallets_before'] = wallet_before
        if valid and not cached:
            levels, powers, _, _ = fetch_user_character_state(connection,uid)
            row['candidate_eligible'] = has_free_gacha_candidates(context.characters_by_id,levels,at)
            row['levels_before'], row['powers_before'] = levels, powers
            row['user_power_before'] = connection.execute(text('SELECT current_power FROM ops.users WHERE user_id=:uid'),dict(uid=uid)).scalar_one()
        runtime = state.economic_runtime
        row['economy_finalized'] = (runtime is None or runtime.active_session is not session
            or (runtime.input_closed and runtime.timeline_cursor.phase.value=='finalized'
                and (runtime.same_time_batch is None or runtime.same_time_batch.finished)))
        active[0] = uid
        try:
            value = original(context,state,session)
        finally:
            active[0] = None
        row['owner_rng_unchanged'] = before==context.rng.getstate()
        row['wallets_unchanged'] = wallet_before==wallets()
        row['ledger_rows_unchanged'] = count_before==ledger_count()
        row['new_decision'] = not cached and day in state.free_gacha_decisions
        if row['new_decision']:
            telemetry['decisions'].append(asdict(state.free_gacha_decisions[day]))
        telemetry['opportunities'].append(row)
        return value

    for module,name,old,new in ((service,'_try_analysis_free_gacha',original,opportunity),
                               (free,'should_use_free_gacha',trial,draw)):
        setattr(module,name,new)
        cleanup.callback(setattr,module,name,old)


def observe_general_login(service, cleanup, result):
    """Observe real general decisions and the original login draw, without consuming RNG."""
    from dataclasses import asdict
    from random import Random as AuditRandom
    from src.generators import session_generator
    from src.generators.d1_generator import d1_date
    telemetry = result['general_login_execution'] = dict(decisions={}, calls={}, trials={}, skipped={}, d1_dates=[])
    original = service._generate_daily_analysis_sessions
    login = session_generator.should_login
    active = [None]

    def trial(probability, rng):
        key = active[0]
        if key is None:
            return login(probability, rng)
        clone = AuditRandom(42)
        clone.setstate(rng.getstate())
        draw = clone.random()
        value = login(probability, rng)
        telemetry['trials'].setdefault(key, []).append(dict(probability=probability,
            draw=draw, is_login=value, one_draw_state_matches=rng.getstate()==clone.getstate(),
            outcome_matches=value==(draw<probability)))
        return value

    def generate(context, state, day, reconnections):
        key = f'{context.user_profile.user_id}|{day}'
        telemetry['calls'][key] = telemetry['calls'].get(key, 0)+1
        previous, active[0] = active[0], key
        try:
            records = original(context, state, day, reconnections)
        finally:
            active[0] = previous
        decision = state.general_login_decisions.get(day)
        if decision is not None:
            telemetry['decisions'][key] = dict(**asdict(decision),
                planned_starts=[s.record['started_at'] for s in records])
        elif context.signup_at is not None and day == d1_date(context.signup_at):
            if key not in telemetry['d1_dates']:
                telemetry['d1_dates'].append(key)
        else:
            telemetry['skipped'][key] = 'crash_stopped_date' if day in state.stopped_dates else 'unclassified'
        return records

    service._generate_daily_analysis_sessions = generate
    session_generator.should_login = trial
    cleanup.callback(setattr, service, '_generate_daily_analysis_sessions', original)
    cleanup.callback(setattr, session_generator, 'should_login', login)


def observe_incident_c(cleanup, result):
    """Observe actual gacha/party/bonus calls without extra draws or decision changes."""
    from src.generators import gacha_generator as gacha, stage_attempt_generator as stage
    from src.services import stage_attempt_service as storage
    from src.services import data_generation_service as owner
    from src.generation_config import GACHA_GROUP_WEIGHTS
    from random import Random as AuditRandom
    telemetry = result['incident_c_execution'] = dict(gacha={}, party={}, bonus={}, cs_trials=[])
    telemetry['gacha_candidates'] = {}
    telemetry['legacy_rng_comparison'] = {}
    pick, party, bonus = gacha.select_gacha_character_id, storage.generate_stage_session_party, stage.apply_adena_win_probability_bonus
    observe = owner._observe_analysis_incident_c

    def select(candidate_character_ids, characters_by_id, rng):
        before = rng.getstate()
        selected = pick(candidate_character_ids, characters_by_id, rng)
        members = {}
        for c in candidate_character_ids:
            group = f'pickup_{characters_by_id[c].rarity}' if characters_by_id[c].is_pickup else f'rarity_{characters_by_id[c].rarity}'
            members.setdefault(group, []).append(c)
        groups = list(members)
        weights = gacha.determine_gacha_group_weights(groups)
        probability = weights[groups.index('pickup_5')]/sum(weights) if 'pickup_5' in groups else 0
        candidate_key = '|'.join(groups)
        candidate = telemetry['gacha_candidates'].setdefault(candidate_key, dict(draws=0, adena_pulls=0,
            probabilities={g:w/sum(weights) for g,w in zip(groups,weights)}))
        candidate['draws'] += 1
        candidate['adena_pulls'] += characters_by_id[selected].character_code == 'ADENA'
        # Replay only the old group/character selector on a clone of this exact
        # pre-draw state. The real user RNG and stored result are never replaced.
        legacy = AuditRandom(42)
        legacy.setstate(before)
        legacy_group = legacy.choices(groups,weights=[GACHA_GROUP_WEIGHTS[g] for g in groups],k=1)[0]
        legacy_character = legacy.choice(members[legacy_group])
        changed = 'pickup_5' in groups and len(groups)<len(GACHA_GROUP_WEIGHTS)
        comparison = telemetry['legacy_rng_comparison'].setdefault('redistributed' if changed else 'unchanged',
            dict(draws=0, same_character=0, same_rng_state=0))
        comparison['draws'] += 1
        comparison['same_character'] += selected == legacy_character
        comparison['same_rng_state'] += rng.getstate() == legacy.getstate()
        key = str(round(probability, 9))
        entry = telemetry['gacha'].setdefault(key, dict(draws=0, adena_pulls=0))
        entry['draws'] += 1
        entry['adena_pulls'] += characters_by_id[selected].character_code == 'ADENA'
        return selected

    def select_party(**kwargs):
        value = party(**kwargs)
        eligible = {c for c in kwargs['owned_character_ids']
                    if kwargs['acquired_at_by_character_id'][c] <= kwargs['session_started_at']}
        adena = kwargs['adena_character_id']
        mode = 'not_owned' if adena not in eligible else 'forced_three' if len(eligible) == 3 else 'probability'
        key = kwargs['player_type']+'|'+mode
        entry = telemetry['party'].setdefault(key, dict(selections=0, adena=0))
        entry['selections'] += 1
        entry['adena'] += value[2]
        return value

    def apply_bonus(base_probability, has_adena):
        value = bonus(base_probability, has_adena)
        key = 'adena' if has_adena else 'normal'
        entry = telemetry['bonus'].setdefault(key, dict(battles=0, capped=0, errors=0, total_bonus=0))
        expected = min(.95, base_probability + .15) if has_adena else base_probability
        entry['battles'] += 1
        entry['capped'] += has_adena and base_probability + .15 > .95
        entry['errors'] += abs(value-expected) > 1e-12
        entry['total_bonus'] += value-base_probability
        return value

    def observe_cs(context, state, session, records, index):
        checked = state.balance_cs_checked
        value = observe(context,state,session,records,index)
        if not checked and state.balance_cs_checked:
            telemetry['cs_trials'].append(dict(user_id=context.user_profile.user_id,
                player_type=context.user_profile.player_type,stage_attempt_id=records.stage_attempt_ids[index],
                at=records.prepared.result.stage_attempt_records[index]['ended_at'],
                cs_ticket_id=state.balance_cs_ticket_id))
        return value

    for module, name, old, new in (
        (gacha,'select_gacha_character_id',pick,select),
        (storage,'generate_stage_session_party',party,select_party),
        (stage,'apply_adena_win_probability_bonus',bonus,apply_bonus),
        (owner,'_observe_analysis_incident_c',observe,observe_cs),
    ):
        setattr(module,name,new)
        cleanup.callback(setattr,module,name,old)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--queries', type=Path, required=True)
    parser.add_argument('--hold', action='store_true')
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    from dotenv import dotenv_values
    from pytest_db_safety import bootstrap_database, select_database
    if select_database(os.environ, dotenv_values(PROJECT / '.env')) is not None:
        raise RuntimeError('This audit requires automatic DB creation; remove the explicit isolated DB selection.')
    with ExitStack() as cleanup:
        database = bootstrap_database(cleanup)
        from sqlalchemy import text
        from src.database import engine
        from src.services import data_generation_service as service
        result = {'database': database, 'seed': 42, 'users': 100, 'days': 7,
                  'started_at': datetime.now().astimezone().isoformat()}
        def save():
            args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str) + '\n')
        with engine.connect() as conn:
            result['environment'] = dict(conn.execute(text("SELECT version() AS postgres, current_setting('TimeZone') AS timezone, current_database() AS database")).mappings().one())
        result['python'] = sys.version
        result['source_sha256'] = {str(p.relative_to(PROJECT)): hashlib.sha256(p.read_bytes()).hexdigest()
                                   for base in ('src', 'db') for p in sorted((PROJECT/base).rglob('*'))
                                   if p.is_file() and '__pycache__' not in p.parts}
        def seed_fingerprints():
            tables = ('ops.account_levels', 'ops.characters', 'ops.stages',
                      'ops.game_versions', 'ops.products', 'ops.knowledge_documents',
                      'simulation.incident_rules', 'evaluation.incident_ground_truth')
            with engine.connect() as conn:
                conn.exec_driver_sql('SET TRANSACTION READ ONLY')
                return {table: list(conn.execute(text(
                    "SELECT count(*),md5(string_agg(to_jsonb(t)::text,'' ORDER BY to_jsonb(t)::text)) FROM "
                    + table + ' t')).one()) for table in tables}
        result['seed_before'] = seed_fingerprints()
        class WarningSummary(logging.Handler):
            def emit(self, record):
                message = record.getMessage()
                warnings = result.setdefault('generation_warnings', {})
                warnings[message] = warnings.get(message, 0) + 1
        logger = logging.getLogger('src.services.data_generation_service')
        warning_summary = WarningSummary(level=logging.WARNING)
        logger.addHandler(warning_summary)
        cleanup.callback(logger.removeHandler, warning_summary)
        started = time.monotonic()
        observe_d1(cleanup, result)
        observe_diamond_gacha(service, cleanup, result)
        observe_free_gacha(service, cleanup, result)
        observe_incident_c(cleanup, result)
        # Signature-independent error context is captured from traceback locals below.
        try:
            users = service.generate_initial_data(seed=42)
            assert len(users) == 100
            mission_plans = {}
            decide_mission = getattr(service, 'plan_mission_decision', None)
            if decide_mission is not None:
                def observe_mission(player_type, seed, day):
                    decision = decide_mission(player_type, seed, day)
                    key = '|'.join(map(str,(player_type,decision.outcome,decision.reward_gold,
                                           decision.reward_material,decision.account_exp)))
                    mission_plans[key] = mission_plans.get(key,0)+1
                    return decision
                service.plan_mission_decision = observe_mission
                cleanup.callback(setattr,service,'plan_mission_decision',decide_mission)
            observe_general_login(service,cleanup,result)
            if hasattr(service,'_observe_analysis_incident_a'):
                observe_incident_a(service,cleanup,result)
            result['required_payments'] = service.generate_and_save_analysis_batch(users, batch_seed=42)
            result['mission_plan_distribution'] = mission_plans
            opening = ','.join(f'({u.user_id},{u.account_exp_total},{u.account_level})' for u in users)
            # Only generator-owned integer fields enter VALUES; never raw input or a DSN.
            with engine.connect() as conn:
                conn.exec_driver_sql('SET TRANSACTION READ ONLY')
                result['mission_exp_audit'] = dict(conn.execute(text("""
                    WITH opening(user_id,exp,level) AS (VALUES """+opening+"""),
                    s AS (SELECT se.user_id,sum(st.account_exp) xp FROM ops.stage_attempts a
                        JOIN ops.sessions se USING(session_id) JOIN ops.stages st USING(stage_id)
                        WHERE a.result='win' AND a.attempted_at>='2026-09-25 00:00+09' GROUP BY 1),
                    m AS (SELECT user_id,sum(account_exp) xp FROM ops.daily_mission_events WHERE status='completed' GROUP BY 1)
                    SELECT count(*) users,
                        count(*) FILTER(WHERE u.account_exp_total<>o.exp+coalesce(s.xp,0)+coalesce(m.xp,0)) exp_mismatches,
                        count(*) FILTER(WHERE u.account_level<>(SELECT max(account_level) FROM ops.account_levels l WHERE l.required_total_exp<=u.account_exp_total)) level_mismatches,
                        count(*) FILTER(WHERE u.account_level>o.level) leveled_up_users,
                        count(*) FILTER(WHERE u.account_level>(SELECT max(account_level) FROM ops.account_levels l WHERE l.required_total_exp<=o.exp+coalesce(s.xp,0))) mission_crossed_level_users,
                        coalesce(sum(m.xp),0) mission_exp
                    FROM opening o JOIN ops.users u USING(user_id) LEFT JOIN s USING(user_id) LEFT JOIN m USING(user_id)
                """)).mappings().one())
            result['batch_success'] = True
        except Exception as error:
            result['batch_success'] = False
            result['error'] = traceback.format_exc()
            frames = []
            cause, visited = error, set()
            while cause is not None and id(cause) not in visited:
                visited.add(id(cause))
                tb = cause.__traceback__
                while tb:
                    frame = tb.tb_frame
                    positions = {}
                    for key in ('processing_date', 'current_date', 'attempt_index', 'candidate_at',
                                'as_of', 'reason', 'failed_or_uncertain_user_id'):
                        if key in frame.f_locals:
                            positions[key] = str(frame.f_locals[key])
                    for key in ('context', 'user_profile', 'user'):
                        value = frame.f_locals.get(key)
                        profile = getattr(value, 'user_profile', value)
                        if hasattr(profile, 'user_id'):
                            positions['user_id'] = profile.user_id
                    session = frame.f_locals.get('session')
                    if hasattr(session, 'record'):
                        positions['session'] = session.record
                    if positions:
                        frames.append({'exception': type(cause).__name__,
                                       'function': frame.f_code.co_name, 'line': tb.tb_lineno, **positions})
                    tb = tb.tb_next
                cause = cause.__cause__ or cause.__context__
            result['error_positions'] = frames
            print(result['error'], flush=True)
        result['elapsed_seconds'] = round(time.monotonic() - started, 3)
        result['seed_after'] = seed_fingerprints()
        result['seed_unchanged'] = result['seed_before'] == result['seed_after']
        save()
        def audit():
            queries = json.loads(args.queries.read_text())
            summaries = {}
            for name, query in queries.items():
                try:
                    with engine.connect() as conn:
                        conn.exec_driver_sql('SET TRANSACTION READ ONLY')
                        conn.exec_driver_sql("SET LOCAL TIME ZONE 'Asia/Seoul'")
                        conn.exec_driver_sql("SET LOCAL statement_timeout = '30s'")
                        rows = conn.execute(text(query)).mappings().fetchmany(101)
                        if len(rows) > 100:
                            raise ValueError('Audit output exceeds 100 rows; aggregate the query')
                        summaries[name] = [dict(row) for row in rows]
                except Exception:
                    summaries[name] = {'query_error': traceback.format_exc()}
            result['audit'] = summaries
            result['audit_queries_succeeded'] = not any(isinstance(v, dict) and 'query_error' in v
                                                        for v in summaries.values())
            result['audit_sql_sha256'] = hashlib.sha256(args.queries.read_bytes()).hexdigest()
            save()
            print('Audit saved: ' + str(args.output), flush=True)
        audit()
        print('Batch success=' + str(result['batch_success']) + '; seconds=' + str(result['elapsed_seconds']), flush=True)
        if args.hold:
            print('Holding only this new DB. Commands: audit / exit', flush=True)
            for line in sys.stdin:
                if line.strip() == 'exit':
                    break
                if line.strip() == 'audit':
                    audit()
    result['database_dropped'] = True
    save()
    return 0 if result['batch_success'] and result['audit_queries_succeeded'] else 1


if __name__ == '__main__':
    sys.exit(main())
