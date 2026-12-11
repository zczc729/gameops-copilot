"""Test-only split driver; initialization always runs through the real service.

The sentinel is raised outside the actual advance helper, before its try/except.
It does not fail the Cursor or its PostgreSQL transaction. No production
validation, event collection, sorting or Cursor construction is reproduced here.
"""
from copy import deepcopy

import pytest

from src.services import analysis_session_timeline_service as service


PHASE = service._AnalysisTimelinePhase
PUBLIC_SAVE = service.save_analysis_session_timeline_with_connection
MODES = ("before-first", "after-one", "after-three", "every-event", "before-finalize")


class _BeforeFirstAdvance(Exception):
    """Hand the public driver's initialized objects back to the test."""


class SplitTimeline:
    def __init__(self, connection, records, payments=(), missions=(), on_pause=None):
        captured = []

        def intercept(actual_connection, actual_records, cursor):
            captured.append((actual_connection, actual_records, cursor))
            raise _BeforeFirstAdvance

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(service, "_advance_analysis_timeline_once", intercept)
            with pytest.raises(_BeforeFirstAdvance):
                PUBLIC_SAVE(connection, records, payments, missions)

        assert len(captured) == 1
        self.connection, self.records, self.cursor = captured[0]
        assert self.connection is connection and self.records is records
        cursor = self.cursor
        assert cursor.phase is PHASE.READY and cursor.next_event_index == 0
        assert cursor.payments == cursor.missions == [] and cursor.finalized_result is None
        assert cursor.plan.events == sorted(cursor.plan.events, key=lambda item: item[:3])
        self.execution_objects = connection, records, cursor
        self.aliases = (cursor.plan, cursor.plan.events, cursor.payments, cursor.missions)
        self.events = tuple(cursor.plan.events)
        self.original_plan = deepcopy(cursor.plan)
        self.on_pause = on_pause
        self.pauses = []
        self.steps = []
        self.advance_results = []

    def assert_references(self):
        cursor = self.cursor
        assert all(actual is original for actual, original in zip(
            (self.connection, self.records, cursor), self.execution_objects))
        assert all(actual is original for actual, original in zip(
            (cursor.plan, cursor.plan.events, cursor.payments, cursor.missions), self.aliases))
        assert len(cursor.plan.events) == len(self.events)
        assert all(actual is original for actual, original in zip(cursor.plan.events, self.events))
        assert cursor.plan == self.original_plan

    def pause(self):
        cursor = self.cursor
        assert cursor.phase in (PHASE.READY, PHASE.DRAINED)
        before = deepcopy(cursor)
        payment_refs, mission_refs = tuple(cursor.payments), tuple(cursor.missions)
        retained = self.connection, self.records, cursor
        if self.on_pause is not None:
            self.on_pause(self)
        self.assert_references()
        assert cursor == before
        assert all(actual is original for actual, original in zip(
            retained, (self.connection, self.records, cursor)))
        assert all(actual is original for actual, original in zip(cursor.payments, payment_refs))
        assert all(actual is original for actual, original in zip(cursor.missions, mission_refs))
        self.pauses.append((cursor.next_event_index, cursor.phase))
        return retained

    def advance(self, count=None):
        calls = 0
        cursor = self.cursor
        while cursor.phase is PHASE.READY and (count is None or calls < count):
            index = cursor.next_event_index
            kind = cursor.plan.events[index][3] if index < len(cursor.plan.events) else None
            payments, missions = tuple(cursor.payments), tuple(cursor.missions)
            try:
                returned = service._advance_analysis_timeline_once(self.connection, self.records, cursor)
            except Exception:
                assert cursor.phase is PHASE.FAILED and cursor.next_event_index == index
                assert tuple(cursor.payments) == payments and tuple(cursor.missions) == missions
                self.assert_references()
                raise
            assert cursor.next_event_index == index + int(kind is not None)
            assert len(cursor.payments) == len(payments) + int(kind == "payment")
            assert len(cursor.missions) == len(missions) + int(kind == "mission")
            assert all(actual is original for actual, original in zip(cursor.payments, payments))
            assert all(actual is original for actual, original in zip(cursor.missions, missions))
            assert cursor.phase is (PHASE.DRAINED if cursor.next_event_index == len(cursor.plan.events) else PHASE.READY)
            if kind == "payment":
                assert returned is cursor.payments[-1]
                assert returned.prepared is cursor.plan.events[index][4]
            else:
                assert returned is None
            self.assert_references()
            self.steps.append((index, kind, cursor.next_event_index, cursor.phase))
            self.advance_results.append(returned)
            calls += 1
        return calls

    def drain(self, mode):
        assert mode in MODES
        if mode == "before-first":
            self.pause()
            self.advance()
        elif mode in ("after-one", "after-three"):
            self.advance(1 if mode == "after-one" else 3)
            self.pause()
            self.advance()
        elif mode == "every-event":
            while self.cursor.phase is PHASE.READY:
                self.advance(1)
                self.pause()
        else:
            self.advance()
            self.pause()
        assert self.cursor.phase is PHASE.DRAINED
        assert self.cursor.next_event_index == len(self.cursor.plan.events)

    def finalize(self):
        returned = service._finalize_analysis_timeline(self.connection, self.records, self.cursor)
        assert self.cursor.phase is PHASE.FINALIZED and self.cursor.finalized_result is returned
        self.assert_references()
        return returned
