"""Serialized application boundary around the pure Robots and Cubes game core."""

from collections.abc import Callable
from time import time_ns
from typing import Optional
from uuid import uuid4

from robots_and_cubes_calibration.persistence import RuntimeDataError

from robots_and_cubes_config.models import UserSettings

from .checkpoint import decode_round, encode_round, RoundCheckpoint
from .contracts import (
    ExecutionErrorCode,
    ExecutionOutcome,
    ExecutionResult,
    GameSnapshot,
    IntentResult,
    OperationRequest,
    selection_destination,
    SnapshotCube,
)
from .models import GameMode, GridCell
from .round_generator import RoundGenerator
from .state_machine import (
    GameState,
    GameStateMachine,
    InvalidTransition,
    PhysicalProgress,
)


OperationDispatcher = Callable[[OperationRequest], None]
SnapshotListener = Callable[[GameSnapshot], None]
EventWriter = Callable[[str, int, Optional[str], Optional[str], dict], None]


class GameManager:
    """Serialize external intents without giving ROS or motion code game authority."""

    def __init__(
        self,
        settings: UserSettings,
        dispatch_operation: OperationDispatcher,
        configuration_revision: str = 'unversioned',
        calibration_revision: str = '',
        event_writer: Optional[EventWriter] = None,
        preflight: Optional[Callable[[], tuple[bool, str]]] = None,
        checkpoint: RoundCheckpoint | None = None,
        active_calibration: Callable[[], str] | None = None,
    ) -> None:
        """Create an idle manager; construction neither contacts nor commands hardware."""
        self._settings = settings
        self._generator = RoundGenerator(settings)
        self._machine = GameStateMachine()
        self._machine.ready()
        self._dispatch_operation = dispatch_operation
        self._configuration_revision = configuration_revision
        self._active_calibration = active_calibration or (lambda: calibration_revision)
        self._event_writer = event_writer
        self._preflight = preflight
        self._state_version = 0
        self._pending_request_id: Optional[str] = None
        self._receipts: dict[str, tuple[ExecutionErrorCode, str] | None] = {}
        self._listeners: list[SnapshotListener] = []
        self._motion_stage: Optional[str] = None
        self._failure_stage: Optional[str] = None
        self._failure_code = ExecutionErrorCode.NONE
        self._checkpoint = checkpoint
        self._checkpoint_unavailable = False
        self._storage_error = ''
        self._resume_required = False
        if checkpoint is not None:
            self._state_version = time_ns() // 1_000
            try:
                self._restore_checkpoint(checkpoint.load())
            except RuntimeDataError as error:
                self._machine = GameStateMachine()
                self._machine.ready()
                self._pending_request_id = None
                self._failure_stage = None
                self._resume_required = False
                self._checkpoint_unavailable = True
                self._storage_error = str(error)

    @property
    def machine(self) -> GameStateMachine:
        """Expose the pure state machine for read-only inspection and tests."""
        return self._machine

    def add_snapshot_listener(self, listener: SnapshotListener) -> None:
        """Register a publisher or gateway observer for complete snapshots."""
        self._listeners.append(listener)
        listener(self.snapshot())

    def start_calibration(self) -> None:
        """Use the existing calibration state to prevent round starts while capturing."""
        if self._checkpoint_unavailable:
            raise InvalidTransition(self._storage_error)
        self._machine.start_calibration()
        self._advance('calibration_started', None, {})

    def finish_calibration(self) -> None:
        """Return to the normal round workflow when calibration closes."""
        self._machine.finish_operator_workflow()
        self._advance('calibration_finished', None, {})

    def snapshot(self) -> GameSnapshot:
        """Return a complete, self-contained current state snapshot."""
        game_round = self._machine.round
        cubes = () if game_round is None else tuple(
            SnapshotCube(
                cube_id=cube.cube_id,
                kind=cube.kind,
                cell=cube.cell,
                game_coordinate=cube.game_coordinate,
                removed=cube.cube_id in self._machine.removed_cubes,
            )
            for cube in game_round.cubes
        )
        error_summary = self._storage_error or self._machine.last_robot_error or ''
        error_code = self._failure_code if error_summary else ExecutionErrorCode.NONE
        if error_summary and error_code is ExecutionErrorCode.NONE:
            error_code = ExecutionErrorCode.UNKNOWN
        progress = self._machine.physical_progress
        target_visual_kind = (
            None
            if game_round is None
            or game_round.mode not in (
                GameMode.EASY, GameMode.BEGINNER, GameMode.SPATIAL,
                GameMode.CHALLENGE,
            )
            else game_round.cube(game_round.target_cube_id).kind
        )
        target_coordinate = (
            None
            if game_round is None
            or game_round.mode not in (
                GameMode.SPATIAL, GameMode.STANDARD, GameMode.CHALLENGE,
            )
            else game_round.cube(game_round.target_cube_id).game_coordinate
        )
        operation_state = (
            'reconciliation_required'
            if self._machine.state is GameState.ROBOT_ERROR
            and progress >= PhysicalProgress.MAY_HAVE_GRASPED
            else 'executing'
            if self._machine.state is GameState.EXECUTING_SELECTION
            else 'idle'
        )
        return GameSnapshot(
            schema_version=1,
            state_version=self._state_version,
            round_id=None if game_round is None else game_round.round_id,
            mode=None if game_round is None else game_round.mode.value,
            game_state=self._machine.state.value,
            origin_cell=None if game_round is None else game_round.origin_cell,
            rotation_deg=None if game_round is None else int(game_round.rotation),
            handedness=None if game_round is None else game_round.handedness.value,
            target_visual_kind=target_visual_kind,
            target_coordinate=target_coordinate,
            cubes=cubes,
            answer_order=() if game_round is None else game_round.answer_order,
            selected_answer_ids=tuple(sorted(self._machine.selected_answers)),
            disabled_answer_ids=tuple(sorted(self._machine.removed_cubes)),
            attempts_remaining=self._machine.attempts_remaining,
            operation_state=operation_state,
            pending_request_id=self._pending_request_id,
            pending_operation_id=self._machine.pending_operation_id,
            motion_stage=self._motion_stage,
            game_flow_ready=(
                self._machine.state is GameState.WAITING_FOR_CHILD
                and not self._resume_required and not self._storage_error
            ),
            error_code=error_code,
            error_summary=error_summary,
            error_recoverable=bool(error_summary),
            physical_progress=progress,
            pending_cube_id=self._machine.pending_cube_id,
            failure_stage=self._failure_stage,
            resume_required=self._resume_required,
            christmas=game_round is not None and game_round.christmas,
        )

    def generate_round(
        self, request_id: str, mode: GameMode, seed: int | None = None, *, christmas: bool = False,
        allowed_pickups: Callable[[], frozenset[GridCell]] | None = None,
    ) -> IntentResult:
        """Generate one immutable round once for a unique request identifier."""
        duplicate = self._duplicate(request_id)
        if duplicate is not None:
            return duplicate
        if self._machine.state is not GameState.IDLE:
            return self._reject(request_id, ExecutionErrorCode.INVALID_STATE, 'not idle')
        try:
            pickups = allowed_pickups() if allowed_pickups is not None else None
            game_round = self._generator.generate(
                mode, seed, christmas=christmas, allowed_pickups=pickups,
            )
            self._machine.set_round(game_round)
            self._failure_stage = None
            self._advance('round_generated', request_id, {'seed': game_round.random_seed})
            return self._accept(False)
        except (TypeError, ValueError, RuntimeError) as error:
            return self._reject(request_id, ExecutionErrorCode.INVALID_STATE, str(error))

    def request_physical_setup(self, request_id: str, round_id: str) -> IntentResult:
        """Enter the operator setup state for the requested current round."""
        return self._round_transition(
            request_id, round_id, self._machine.request_physical_setup,
            'physical_setup_requested',
        )

    def confirm_physical_setup(self, request_id: str, round_id: str) -> IntentResult:
        """Record setup confirmation; later motion integration supplies preflight."""
        if request_id in self._receipts:
            return self._duplicate(request_id)
        can_retry_setup = (
            self._machine.state is GameState.ROBOT_ERROR
            and self._machine.pending_cube_id is None
        )
        if self._resume_required and self._machine.state in (
            GameState.WAITING_FOR_CHILD, GameState.ROUND_PREFLIGHT
        ):
            rejected = self._duplicate(request_id) or self._check_round(request_id, round_id)
            if rejected is not None:
                return rejected
            valid, error = self._check_preflight()
            if not valid:
                self._machine.last_robot_error = error
                self._failure_code = ExecutionErrorCode.INVALID_STATE
                self._failure_stage = 'PREFLIGHT'
                self._advance('resume_blocked', request_id, {'error': error})
                return self._reject(request_id, ExecutionErrorCode.INVALID_STATE, error)
            self._resume_required = False
            self._machine.last_robot_error = None
            self._failure_stage = None
            if self._machine.state is GameState.ROUND_PREFLIGHT:
                self.complete_preflight(True)
            else:
                self._advance('round_resumed', request_id, {})
            return self._accept(False)
        if can_retry_setup:
            result = self._round_transition(
                request_id, round_id, self._machine.retry_preflight, 'preflight_retried',
            )
        else:
            if self._machine.state is GameState.ROUND_GENERATED:
                setup = self.request_physical_setup(f'{request_id}:setup', round_id)
                if not setup.accepted:
                    return setup
            result = self._round_transition(
                request_id, round_id, self._machine.confirm_physical_setup,
                'physical_setup_confirmed',
            )
        if result.accepted and self._preflight is not None:
            valid, error = self._check_preflight()
            self.complete_preflight(valid, error)
            return self._accept(False) if valid else self._reject(
                request_id, ExecutionErrorCode.INVALID_STATE, error
            )
        return result

    def _check_preflight(self) -> tuple[bool, str]:
        if self._preflight is None:
            return True, ''
        try:
            return self._preflight()
        except (RuntimeError, ValueError, OSError) as error:
            return False, f'Could not check workcell readiness: {error}'

    def complete_preflight(self, valid: bool, error: str = 'PREFLIGHT_FAILED') -> None:
        """Accept a preflight result without issuing a hardware action."""
        self._machine.complete_preflight(valid, error)
        self._failure_code = ExecutionErrorCode.NONE if valid else ExecutionErrorCode.INVALID_STATE
        self._failure_stage = None if valid else 'PREFLIGHT'
        self._advance('preflight_completed', None, {'valid': valid, 'error': error})

    def submit_selection(
        self, request_id: str, round_id: str, cube_id: str
    ) -> IntentResult:
        """Accept one child selection and dispatch at most one physical operation."""
        duplicate = self._duplicate(request_id)
        if duplicate is not None:
            return duplicate
        stale = self._check_round(request_id, round_id)
        if stale is not None:
            return stale
        if not self.snapshot().game_flow_ready:
            return self._reject(
                request_id, ExecutionErrorCode.INVALID_STATE, 'selection is locked'
            )
        operation_id = str(uuid4())
        try:
            self._machine.submit_selection(cube_id, operation_id)
        except (KeyError, ValueError, InvalidTransition) as error:
            return self._reject(request_id, ExecutionErrorCode.INVALID_SELECTION, str(error))
        return self._send_pending(request_id, 'motion_requested')

    def _send_pending(self, request_id: str, event: str) -> IntentResult:
        self._pending_request_id = request_id
        self._motion_stage = 'PLANNING'
        self._failure_stage = None
        operation = self._operation_for_pending(request_id)
        self._advance(event, request_id, {
            'operation_id': operation.operation_id, 'cube_id': operation.cube_id,
        })
        if self._storage_error:
            self.handle_execution_result(ExecutionResult(
                operation.operation_id, ExecutionOutcome.FAILED,
                ExecutionErrorCode.INVALID_STATE, self._storage_error,
            ))
            return self._reject(
                request_id, ExecutionErrorCode.INVALID_STATE, self.snapshot().error_summary
            )
        try:
            self._dispatch_operation(operation)
        except Exception as error:  # A transport exception may occur after dispatch.
            self.handle_execution_result(ExecutionResult(
                operation.operation_id, ExecutionOutcome.FAILED, ExecutionErrorCode.UNKNOWN,
                str(error), PhysicalProgress.UNKNOWN,
            ))
        return self._accept(True)

    def handle_execution_result(self, result: ExecutionResult) -> bool:
        """Commit only successful physical operations; preserve failures for recovery."""
        if (
            self._machine.state is not GameState.EXECUTING_SELECTION
            or result.operation_id != self._machine.pending_operation_id
        ):
            return False
        succeeded = result.outcome is ExecutionOutcome.SUCCEEDED
        self._failure_stage = None if succeeded else self._motion_stage
        self._failure_code = ExecutionErrorCode.NONE if succeeded else result.error_code
        self._motion_stage = None
        error = result.error_summary or (
            'The executor ended the move without diagnostic details.'
            if result.error_code is ExecutionErrorCode.NONE else result.error_code.name
        )
        self._machine.complete_motion(succeeded, error, result.physical_progress)
        if succeeded:
            self._pending_request_id = None
            event = 'motion_completed'
            if self._machine.state is GameState.SUCCESS:
                event = 'success'
            elif self._machine.state is GameState.FAILED:
                event = 'round_failed'
            elif self._machine.state is GameState.WAITING_FOR_CHILD:
                event = 'wrong_answer_committed'
        else:
            event = (
                'cancellation'
                if result.outcome is ExecutionOutcome.CANCELED else 'robot_error'
            )
        self._advance(event, None, {
            'operation_id': result.operation_id,
            'outcome': result.outcome.name,
            'error': None if succeeded else error,
            'stage': self._failure_stage,
        })
        if result.outcome is ExecutionOutcome.CANCELED:
            self._advance('robot_error', None, {
                'operation_id': result.operation_id,
                'outcome': result.outcome.name,
            })
        return True

    def handle_execution_feedback(self, operation_id: str, stage: str) -> bool:
        """Publish stable application motion progress for an active operation only."""
        if (
            operation_id != self._machine.pending_operation_id
            or self._machine.state is not GameState.EXECUTING_SELECTION
        ):
            return False
        self._motion_stage = stage
        self._advance('motion_stage', None, {'operation_id': operation_id, 'stage': stage})
        return True

    def retry_operation(
        self, request_id: str, round_id: str, operation_id: str
    ) -> IntentResult:
        """Re-dispatch only a failed operation known to have no partial effect."""
        duplicate = self._duplicate(request_id)
        if duplicate is not None:
            return duplicate
        stale = self._check_round(request_id, round_id)
        if stale is not None:
            return stale
        if operation_id != self._machine.pending_operation_id:
            return self._reject(
                request_id, ExecutionErrorCode.INVALID_STATE, 'operation is not pending'
            )
        if self._machine.state is not GameState.ROBOT_ERROR:
            return self._reject(
                request_id, ExecutionErrorCode.INVALID_STATE, 'operation is not in recovery'
            )
        ready, error = self._check_preflight()
        if not ready:
            return self._reject(request_id, ExecutionErrorCode.INVALID_STATE, error)
        try:
            self._machine.retry_motion()
        except InvalidTransition as error:
            return self._reject(request_id, ExecutionErrorCode.RECONCILIATION_REQUIRED, str(error))
        self._machine.pending_operation_id = str(uuid4())
        return self._send_pending(request_id, 'retry_recovery')

    def reconcile_retry_safe(
        self, request_id: str, round_id: str, operation_id: str
    ) -> IntentResult:
        """Record operator confirmation before an ambiguous operation may be retried."""
        duplicate = self._duplicate(request_id)
        if duplicate is not None:
            return duplicate
        stale = self._check_round(request_id, round_id)
        if stale is not None:
            return stale
        if operation_id != self._machine.pending_operation_id:
            return self._reject(
                request_id, ExecutionErrorCode.INVALID_STATE, 'operation is not pending'
            )
        try:
            self._machine.confirm_retry_safe_after_reconciliation()
        except InvalidTransition as error:
            return self._reject(request_id, ExecutionErrorCode.RECONCILIATION_REQUIRED, str(error))
        self._advance('operator_reconciliation', request_id, {'operation_id': operation_id})
        return self._accept(False)

    def abort_round(self, request_id: str, round_id: str) -> IntentResult:
        """Abort an active round without treating this as a robot-home command."""
        duplicate = self._duplicate(request_id)
        if duplicate is not None:
            return duplicate
        stale = self._check_round(request_id, round_id)
        if stale is not None:
            return stale
        if self._machine.state is GameState.EXECUTING_SELECTION:
            return self._reject(
                request_id, ExecutionErrorCode.INVALID_STATE,
                'The robot operation is active. Wait for its result before ending the round.',
            )
        if self._machine.physical_progress >= PhysicalProgress.MAY_HAVE_GRASPED:
            return self._reject(
                request_id, ExecutionErrorCode.RECONCILIATION_REQUIRED,
                'Inspect the robot and cube before ending this round.',
            )
        try:
            self._machine.begin_abort()
            self._machine.finish_abort()
        except InvalidTransition as error:
            return self._reject(request_id, ExecutionErrorCode.INVALID_STATE, str(error))
        self._pending_request_id = None
        self._motion_stage = None
        self._resume_required = False
        self._failure_stage = None
        self._advance('operator_abort', request_id, {})
        return self._accept(False)

    def reconcile_non_retryable(
        self, request_id: str, round_id: str, operation_id: str, resolution: str
    ) -> IntentResult:
        """
        Record a held/placed cube and close a round needing physical recovery.

        The Phase 5 mock deliberately has no recovery motion.  A confirmation that
        a cube is held, transported, or placed must never permit a blind re-pick.
        """
        duplicate = self._duplicate(request_id)
        if duplicate is not None:
            return duplicate
        stale = self._check_round(request_id, round_id)
        if stale is not None:
            return stale
        if operation_id != self._machine.pending_operation_id:
            return self._reject(
                request_id, ExecutionErrorCode.INVALID_STATE, 'operation is not pending'
            )
        if self._machine.state is not GameState.ROBOT_ERROR:
            return self._reject(
                request_id, ExecutionErrorCode.INVALID_STATE, 'operation is not in recovery'
            )
        self._advance('operator_reconciliation', request_id, {
            'operation_id': operation_id, 'resolution': resolution,
        })
        self._machine.begin_abort()
        self._machine.finish_abort()
        self._pending_request_id = None
        self._motion_stage = None
        self._resume_required = False
        self._failure_stage = None
        self._advance(
            'operator_abort_after_reconciliation', request_id, {'resolution': resolution}
        )
        return self._accept(False)

    def _operation_for_pending(self, request_id: str) -> OperationRequest:
        game_round = self._machine.round
        cube_id = self._machine.pending_cube_id
        operation_id = self._machine.pending_operation_id
        assert game_round is not None and cube_id is not None and operation_id is not None
        cube = game_round.cube(cube_id)
        destination_id, destination_policy = selection_destination(
            self._settings, game_round, cube_id,
        )
        return OperationRequest(
            request_id=request_id,
            operation_id=operation_id,
            round_id=game_round.round_id,
            cube_id=cube_id,
            cell=cube.cell,
            destination_id=destination_id,
            destination_policy=destination_policy,
            configuration_revision=self._configuration_revision,
            calibration_revision=self._active_calibration(),
        )

    def _round_transition(
        self,
        request_id: str,
        round_id: str,
        transition: Callable[[], None],
        event: str,
    ) -> IntentResult:
        duplicate = self._duplicate(request_id)
        if duplicate is not None:
            return duplicate
        stale = self._check_round(request_id, round_id)
        if stale is not None:
            return stale
        try:
            transition()
        except InvalidTransition as error:
            return self._reject(request_id, ExecutionErrorCode.INVALID_STATE, str(error))
        self._advance(event, request_id, {})
        return self._accept(False)

    def _check_round(self, request_id: str, round_id: str) -> IntentResult | None:
        game_round = self._machine.round
        if game_round is None or round_id != game_round.round_id:
            return self._reject(
                request_id, ExecutionErrorCode.STALE_ROUND, 'stale round id'
            )
        return None

    def _duplicate(self, request_id: str) -> IntentResult | None:
        if self._checkpoint_unavailable:
            return self._reject(request_id, ExecutionErrorCode.INVALID_STATE, self._storage_error)
        if not request_id:
            return self._reject(
                request_id, ExecutionErrorCode.INVALID_STATE, 'request id is required'
            )
        if request_id in self._receipts:
            rejected = self._receipts[request_id]
            if rejected is None:
                return IntentResult(True, False, ExecutionErrorCode.NONE, '', self.snapshot())
            return IntentResult(False, False, *rejected, self.snapshot())
        self._receipts[request_id] = None
        return None

    def _accept(self, requires_motion: bool) -> IntentResult:
        if self._storage_error:
            return IntentResult(
                False, False, ExecutionErrorCode.INVALID_STATE, self._storage_error,
                self.snapshot(),
            )
        return IntentResult(True, requires_motion, ExecutionErrorCode.NONE, '', self.snapshot())

    def _reject(
        self, request_id: str, code: ExecutionErrorCode, summary: str
    ) -> IntentResult:
        if request_id:
            self._receipts[request_id] = (code, summary)
        return IntentResult(False, False, code, summary, self.snapshot())

    def _advance(self, event: str, request_id: Optional[str], payload: dict) -> None:
        self._state_version += 1
        if self._checkpoint is not None and event != 'motion_stage':
            try:
                self._save_checkpoint()
                self._storage_error = ''
            except (OSError, RuntimeDataError) as error:
                self._storage_error = f'Could not save round progress: {error}'
                if self._machine.state is GameState.WAITING_FOR_CHILD:
                    self._resume_required = True
        snapshot = self.snapshot()
        if self._event_writer is not None:
            self._event_writer(
                event, snapshot.state_version, snapshot.round_id, request_id, payload
            )
        for listener in self._listeners:
            listener(snapshot)

    def _save_checkpoint(self) -> None:
        game_round = self._machine.round
        self._checkpoint.save({
            'version': self._state_version,
            'configuration_revision': self._configuration_revision,
            'round': None if game_round is None else encode_round(game_round),
            'state': self._machine.state.value,
            'attempts_remaining': self._machine.attempts_remaining,
            'completed_selections': sorted(self._machine.selected_answers),
            'pending_cube_id': self._machine.pending_cube_id,
            'pending_operation_id': self._machine.pending_operation_id,
            'pending_request_id': self._pending_request_id,
            'physical_progress': int(self._machine.physical_progress),
            'error_code': int(self._failure_code),
            'error_summary': self._machine.last_robot_error,
            'failure_stage': self._failure_stage,
        })

    def _restore_checkpoint(self, data: dict) -> None:
        if not data:
            return
        try:
            self._state_version = max(self._state_version, data['version'] + 1)
            if data['round'] is None:
                return
            if data['configuration_revision'] != self._configuration_revision:
                raise ValueError('the game configuration changed since this round was saved')
            game_round = decode_round(data['round'])
            cells = [cube.cell for cube in game_round.cubes]
            if game_round.origin_cell is not None:
                cells.append(game_round.origin_cell)
            board = self._settings.board
            if any(not (0 <= cell.column < board.columns and 0 <= cell.row < board.rows)
                   for cell in cells):
                raise ValueError('the saved layout contains a cell outside the board')
            state = GameState(data['state'])
            completed = set(data['completed_selections'])
            pending = data['pending_cube_id']
            operations_present = bool(data['pending_operation_id'] and data['pending_request_id'])
            attempts = data['attempts_remaining']
            if (
                not completed <= set(game_round.answer_order)
                or not 0 <= attempts <= game_round.attempts
                or (pending is not None and (
                    pending not in game_round.answer_order or pending in completed
                    or state not in (GameState.EXECUTING_SELECTION, GameState.ROBOT_ERROR)
                ))
                or operations_present != (pending is not None)
                or (state is GameState.EXECUTING_SELECTION and pending is None)
                or state not in {
                    GameState.ROUND_GENERATED, GameState.WAITING_FOR_PHYSICAL_SETUP,
                    GameState.ROUND_PREFLIGHT, GameState.WAITING_FOR_CHILD,
                    GameState.EXECUTING_SELECTION, GameState.ROBOT_ERROR,
                    GameState.SUCCESS, GameState.FAILED,
                }
            ):
                raise ValueError('inconsistent saved round progress')

            self._machine.set_round(game_round)
            self._machine.state = state
            self._machine.attempts_remaining = attempts
            self._machine.selected_answers = completed
            self._machine.removed_cubes = set(completed)
            self._machine.pending_cube_id = pending
            self._machine.pending_operation_id = data['pending_operation_id']
            self._machine.physical_progress = PhysicalProgress(data['physical_progress'])
            self._machine.last_robot_error = data['error_summary']
            self._pending_request_id = data['pending_request_id']
            self._failure_stage = data['failure_stage']
            self._failure_code = ExecutionErrorCode(data['error_code'])
            self._resume_required = state in (
                GameState.WAITING_FOR_CHILD, GameState.ROUND_PREFLIGHT,
            )
            if state is GameState.EXECUTING_SELECTION:
                self._machine.complete_motion(
                    False,
                    'The application restarted during a move. Verify that the robot has '
                    'stopped and inspect the cube before resuming the saved round.',
                    PhysicalProgress.UNKNOWN,
                )
                self._failure_code = ExecutionErrorCode.RECONCILIATION_REQUIRED
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeDataError(
                f'Cannot restore round checkpoint {self._checkpoint.path}: {error}'
            ) from error
