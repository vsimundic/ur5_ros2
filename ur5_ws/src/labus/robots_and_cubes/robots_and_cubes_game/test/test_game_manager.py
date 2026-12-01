"""Hardware-free coverage for the serialized application boundary."""

import pytest

from robots_and_cubes_calibration.persistence import RuntimeDataError
from robots_and_cubes_game.checkpoint import RoundCheckpoint
from robots_and_cubes_game.contracts import (
    ExecutionErrorCode,
    ExecutionOutcome,
    ExecutionResult,
)
from robots_and_cubes_game.game_manager import GameManager
from robots_and_cubes_game.models import GameMode
from robots_and_cubes_game.state_machine import GameState, PhysicalProgress


class Recorder:
    """Record application action dispatches without implementing an executor."""

    def __init__(self):
        self.operations = []

    def __call__(self, operation):
        self.operations.append(operation)


def _manager(settings):
    recorder = Recorder()
    manager = GameManager(settings, recorder, 'config-a', 'calibration-a')
    return manager, recorder


def _waiting_manager(settings, mode=GameMode.STANDARD, seed=8):
    manager, recorder = _manager(settings)
    generated = manager.generate_round('generate-1', mode, seed)
    assert generated.accepted
    setup = manager.confirm_physical_setup('setup-1', generated.snapshot.round_id)
    assert setup.accepted
    manager.complete_preflight(True)
    return manager, recorder


def _cube_id(manager, correct):
    return next(
        cube.cube_id for cube in manager.machine.round.cubes
        if manager.machine.round.is_correct(cube.cube_id) is correct
    )


def _succeed(manager, recorder):
    operation = recorder.operations[-1]
    assert manager.handle_execution_result(ExecutionResult(
        operation.operation_id, ExecutionOutcome.SUCCEEDED,
    ))


def test_correct_first_attempt_dispatches_once_and_completes(settings):
    manager, recorder = _waiting_manager(settings)
    result = manager.submit_selection(
        'select-1', manager.machine.round.round_id, _cube_id(manager, True)
    )
    assert result.accepted and result.requires_motion
    assert manager.machine.state is GameState.EXECUTING_SELECTION
    _succeed(manager, recorder)
    assert manager.machine.state is GameState.SUCCESS
    assert manager.snapshot().state_version == 6


def test_wrong_then_correct_commits_attempt_only_after_success(settings):
    manager, recorder = _waiting_manager(settings)
    manager.submit_selection('wrong-1', manager.machine.round.round_id, _cube_id(manager, False))
    _succeed(manager, recorder)
    assert manager.machine.attempts_remaining == 1
    manager.submit_selection('right-1', manager.machine.round.round_id, _cube_id(manager, True))
    _succeed(manager, recorder)
    assert manager.machine.state is GameState.SUCCESS


def test_all_attempts_wrong_reaches_failed(settings):
    manager, recorder = _waiting_manager(settings)
    wrong = [
        cube.cube_id for cube in manager.machine.round.cubes
        if not manager.machine.round.is_correct(cube.cube_id)
    ]
    for index, cube_id in enumerate(wrong[:manager.machine.attempts_remaining]):
        manager.submit_selection(f'wrong-{index}', manager.machine.round.round_id, cube_id)
        _succeed(manager, recorder)
    assert manager.machine.state is GameState.FAILED


def test_easy_wrong_colour_dispatches_and_consumes_a_completed_attempt(settings):
    manager, recorder = _waiting_manager(settings, GameMode.EASY)
    result = manager.submit_selection(
        'red-tap', manager.machine.round.round_id, _cube_id(manager, False)
    )
    assert result.accepted and result.requires_motion
    _succeed(manager, recorder)
    assert manager.machine.attempts_remaining == 1


def test_beginner_uses_the_randomly_selected_shape_target(settings):
    manager, recorder = _waiting_manager(settings, GameMode.BEGINNER, 7)
    target = manager.machine.round.target_cube_id
    assert target is not None
    assert manager.snapshot().target_visual_kind == manager.machine.round.cube(target).kind
    manager.submit_selection('target', manager.machine.round.round_id, target)
    _succeed(manager, recorder)
    assert manager.machine.state is GameState.SUCCESS


def test_challenge_exposes_the_randomly_selected_shape_target(settings):
    manager, _ = _waiting_manager(settings, GameMode.CHALLENGE, 7)
    target = manager.machine.round.target_cube_id
    assert manager.snapshot().target_visual_kind == manager.machine.round.cube(target).kind
    assert manager.snapshot().target_coordinate == manager.machine.round.cube(
        target
    ).game_coordinate


def test_beginner_correct_destination_is_explicit_and_not_derived_from_color(settings):
    manager, recorder = _waiting_manager(settings, GameMode.BEGINNER, 7)
    target = manager.machine.round.target_cube_id
    manager.submit_selection('target-destination', manager.machine.round.round_id, target)
    operation = recorder.operations[-1]
    assert operation.destination_id == 'green_reward'
    assert operation.destination_policy == 'BEGINNER_CORRECT'


def test_motion_failure_and_cancellation_preserve_attempts(settings):
    manager, recorder = _waiting_manager(settings)
    manager.submit_selection('fail', manager.machine.round.round_id, _cube_id(manager, False))
    operation = recorder.operations[-1]
    manager.handle_execution_result(ExecutionResult(
        operation.operation_id, ExecutionOutcome.FAILED,
        ExecutionErrorCode.PLANNING_FAILED,
    ))
    assert manager.machine.attempts_remaining == 2
    retry = manager.retry_operation(
        'retry', manager.machine.round.round_id, operation.operation_id
    )
    assert retry.accepted
    operation = recorder.operations[-1]
    manager.handle_execution_result(ExecutionResult(
        operation.operation_id, ExecutionOutcome.CANCELED,
        ExecutionErrorCode.CANCELED,
    ))
    assert manager.machine.attempts_remaining == 2
    assert manager.machine.state is GameState.ROBOT_ERROR


def test_cancellation_logs_terminal_and_recoverable_events(settings):
    events = []
    recorder = Recorder()
    manager = GameManager(settings, recorder, event_writer=lambda *event: events.append(event))
    generated = manager.generate_round('generate-cancel', GameMode.STANDARD, 8)
    manager.confirm_physical_setup('setup-cancel', generated.snapshot.round_id)
    manager.complete_preflight(True)
    manager.submit_selection('cancel', generated.snapshot.round_id, _cube_id(manager, True))
    operation = recorder.operations[-1]
    manager.handle_execution_result(ExecutionResult(
        operation.operation_id, ExecutionOutcome.CANCELED, ExecutionErrorCode.CANCELED,
    ))
    assert [event[0] for event in events][-2:] == ['cancellation', 'robot_error']


def test_duplicate_stale_and_second_selection_are_safe(settings):
    manager, recorder = _waiting_manager(settings)
    cube_id = _cube_id(manager, True)
    first = manager.submit_selection('once', manager.machine.round.round_id, cube_id)
    duplicate = manager.submit_selection('once', manager.machine.round.round_id, cube_id)
    second = manager.submit_selection('twice', manager.machine.round.round_id, cube_id)
    stale = manager.submit_selection('stale', 'old-round', cube_id)
    assert first.accepted and duplicate.accepted
    assert len(recorder.operations) == 1
    assert not second.accepted and second.error_code is ExecutionErrorCode.INVALID_STATE
    assert not stale.accepted


def test_latest_snapshot_listener_and_versions_reconnect(settings):
    manager, _ = _manager(settings)
    received = []
    manager.add_snapshot_listener(received.append)
    generated = manager.generate_round('generate', GameMode.STANDARD, 4)
    assert received[0].state_version == 0
    assert received[-1].state_version == generated.snapshot.state_version == 1
    assert manager.snapshot() == received[-1]


def test_partial_result_requires_reconciliation_before_retry(settings):
    manager, recorder = _waiting_manager(settings)
    manager.submit_selection('partial', manager.machine.round.round_id, _cube_id(manager, False))
    operation = recorder.operations[-1]
    manager.handle_execution_result(ExecutionResult(
        operation.operation_id, ExecutionOutcome.FAILED,
        ExecutionErrorCode.EXECUTION_FAILED, 'lost contact',
        PhysicalProgress.MAY_HAVE_GRASPED,
    ))
    rejected = manager.retry_operation(
        'unsafe-retry', manager.machine.round.round_id, operation.operation_id
    )
    assert not rejected.accepted
    assert rejected.error_code is ExecutionErrorCode.RECONCILIATION_REQUIRED
    reconciled = manager.reconcile_retry_safe(
        'reconciled', manager.machine.round.round_id, operation.operation_id
    )
    assert reconciled.accepted
    assert manager.retry_operation(
        'safe-retry', manager.machine.round.round_id, operation.operation_id
    ).accepted


@pytest.mark.parametrize(
    'progress,resolution',
    [
        (PhysicalProgress.MAY_HAVE_GRASPED, 'held_or_transported'),
        (PhysicalProgress.MAY_HAVE_TRANSPORTED, 'held_or_transported'),
        (PhysicalProgress.MAY_HAVE_RELEASED, 'at_destination'),
    ],
)
def test_ambiguous_progress_can_be_resolved_without_permitting_blind_retry(
    settings, progress, resolution
):
    manager, recorder = _waiting_manager(settings)
    manager.submit_selection('ambiguous', manager.machine.round.round_id, _cube_id(manager, False))
    operation = recorder.operations[-1]
    manager.handle_execution_result(ExecutionResult(
        operation.operation_id, ExecutionOutcome.FAILED,
        ExecutionErrorCode.EXECUTION_FAILED, 'mock ambiguity', progress,
    ))
    result = manager.reconcile_non_retryable(
        'reconcile', manager.machine.round.round_id, operation.operation_id, resolution
    )
    assert result.accepted
    assert manager.machine.state is GameState.IDLE


def test_motion_feedback_advances_reconstructable_snapshot(settings):
    manager, recorder = _waiting_manager(settings)
    manager.submit_selection('feedback', manager.machine.round.round_id, _cube_id(manager, True))
    operation = recorder.operations[-1]
    before = manager.snapshot().state_version
    assert manager.handle_execution_feedback(operation.operation_id, 'GRASPING')
    assert manager.snapshot().motion_stage == 'GRASPING'
    assert manager.snapshot().state_version == before + 1


def test_abort_returns_idle_and_preserves_no_hidden_operation(settings):
    manager, _ = _waiting_manager(settings)
    result = manager.abort_round('abort', manager.machine.round.round_id)
    assert result.accepted
    assert manager.machine.state is GameState.IDLE
    assert manager.snapshot().round_id is None


def test_saved_round_recovers_pending_selection_after_restart(settings, tmp_path):
    checkpoint = RoundCheckpoint(tmp_path / 'round.yaml')
    recorder = Recorder()
    manager = GameManager(settings, recorder, checkpoint=checkpoint)
    round_id = manager.generate_round('generate', GameMode.CHALLENGE, 7).snapshot.round_id
    manager.confirm_physical_setup('setup', round_id)
    manager.complete_preflight(True)
    wrong = _cube_id(manager, False)
    manager.submit_selection('wrong', round_id, wrong)
    _succeed(manager, recorder)
    target = _cube_id(manager, True)
    manager.submit_selection('right', round_id, target)
    original = recorder.operations[-1]
    saved_round = manager.machine.round
    assert not manager.abort_round('abort-active', round_id).accepted

    restarted_recorder = Recorder()
    restored = GameManager(settings, restarted_recorder, checkpoint=checkpoint)
    snapshot = restored.snapshot()
    assert not restarted_recorder.operations
    assert restored.machine.round == saved_round
    assert snapshot.attempts_remaining == 1
    assert snapshot.disabled_answer_ids == (wrong,)
    assert snapshot.pending_cube_id == target
    assert snapshot.physical_progress is PhysicalProgress.UNKNOWN
    assert not restored.retry_operation('too-early', round_id, original.operation_id).accepted

    assert restored.reconcile_retry_safe('inspect', round_id, original.operation_id).accepted
    assert restored.retry_operation('resume', round_id, original.operation_id).accepted
    retry = restarted_recorder.operations[-1]
    assert retry.operation_id != original.operation_id
    assert retry.cube_id == original.cube_id
    assert not restored.handle_execution_result(
        ExecutionResult(original.operation_id, ExecutionOutcome.SUCCEEDED)
    )
    _succeed(restored, restarted_recorder)
    assert restored.machine.state is GameState.SUCCESS


def test_saved_idle_move_phase_requires_operator_confirmation(settings, tmp_path):
    checkpoint = RoundCheckpoint(tmp_path / 'round.yaml')
    manager = GameManager(settings, Recorder(), checkpoint=checkpoint)
    round_id = manager.generate_round('generate', GameMode.SPATIAL, 7).snapshot.round_id
    manager.confirm_physical_setup('setup', round_id)
    manager.complete_preflight(True)

    restored = GameManager(settings, Recorder(), checkpoint=checkpoint)
    assert restored.snapshot().resume_required
    assert not restored.snapshot().game_flow_ready
    assert not restored.submit_selection('early', round_id, _cube_id(restored, True)).accepted
    assert restored.confirm_physical_setup('resume', round_id).accepted
    assert restored.snapshot().game_flow_ready


def test_selection_is_not_dispatched_if_checkpoint_cannot_be_saved(settings, tmp_path, monkeypatch):
    checkpoint = RoundCheckpoint(tmp_path / 'round.yaml')
    recorder = Recorder()
    manager = GameManager(settings, recorder, checkpoint=checkpoint)
    round_id = manager.generate_round('generate', GameMode.EASY, 7).snapshot.round_id
    manager.confirm_physical_setup('setup', round_id)
    manager.complete_preflight(True)

    def fail(_data):
        raise RuntimeDataError('disk is full')

    monkeypatch.setattr(checkpoint, 'save', fail)
    rejected = manager.submit_selection('select', round_id, _cube_id(manager, True))
    assert not rejected.accepted
    assert 'disk is full' in rejected.error_summary
    assert manager.machine.state is GameState.ROBOT_ERROR
    assert not recorder.operations


def test_motion_fault_keeps_the_executor_error_and_stage(settings):
    manager, recorder = _waiting_manager(settings)
    manager.submit_selection('select', manager.machine.round.round_id, _cube_id(manager, True))
    operation_id = recorder.operations[-1].operation_id
    manager.handle_execution_feedback(operation_id, 'GRASPING')
    manager.handle_execution_result(ExecutionResult(
        operation_id, ExecutionOutcome.FAILED, ExecutionErrorCode.GRIPPER_FAILED,
        'The Robotiq driver lost its connection.',
        PhysicalProgress.MAY_HAVE_GRASPED,
    ))
    snapshot = manager.snapshot()
    assert snapshot.failure_stage == 'GRASPING'
    assert snapshot.error_code is ExecutionErrorCode.GRIPPER_FAILED
    assert snapshot.error_summary == 'The Robotiq driver lost its connection.'


def test_incompatible_checkpoint_is_reported_without_replacing_it(settings, tmp_path):
    checkpoint = RoundCheckpoint(tmp_path / 'round.yaml')
    original = GameManager(settings, Recorder(), 'original', checkpoint=checkpoint)
    original.generate_round('generate', GameMode.EASY, 7)
    saved_data = checkpoint.load()

    recorder = Recorder()
    restored = GameManager(settings, recorder, 'changed', checkpoint=checkpoint)
    rejected = restored.generate_round('new', GameMode.EASY, 8)
    assert not rejected.accepted
    assert 'configuration changed' in rejected.error_summary
    assert checkpoint.load() == saved_data
    assert not recorder.operations


def test_christmas_round_preserves_game_rules_and_restores_theme(settings, tmp_path):
    checkpoint = RoundCheckpoint(tmp_path / 'round.yaml')
    manager = GameManager(settings, Recorder(), checkpoint=checkpoint)
    themed = manager.generate_round('christmas', GameMode.CHALLENGE, 7, christmas=True)
    normal, _ = _waiting_manager(settings, GameMode.CHALLENGE, 7)
    original = normal.snapshot()
    assert themed.snapshot.christmas
    assert themed.snapshot.round_id != original.round_id
    assert themed.snapshot.cubes == original.cubes
    assert themed.snapshot.target_coordinate == original.target_coordinate
    assert themed.snapshot.target_visual_kind == original.target_visual_kind
    assert GameManager(settings, Recorder(), checkpoint=checkpoint).snapshot().christmas

    legacy = checkpoint.load()
    del legacy['round']['christmas']
    checkpoint.save(legacy)
    assert not GameManager(settings, Recorder(), checkpoint=checkpoint).snapshot().christmas
