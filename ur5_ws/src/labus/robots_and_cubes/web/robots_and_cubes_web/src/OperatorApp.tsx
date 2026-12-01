import { useEffect, useState, type FormEvent } from 'react';

import {
  api, getOperatorCalibration, getOperatorState, getOperatorTeaching, requestId,
  setOperatorToken, stateSocket, verifyOperatorSession,
} from './api';
import { Board } from './Board';
import { GripperPanel } from './GripperPanel';
import christmasCopy from './christmas.json';
import { newerSnapshot } from './intent';
import type { CalibrationStatus, IntentResponse, Snapshot, TaughtPosition } from './types';

const passwordKey = 'robots-and-cubes.operator-password';
const christmasKey = 'robots-and-cubes.christmas';
const modes = ['easy', 'beginner', 'spatial', 'standard', 'challenge'];
const pickupCheckState = { waiting: 1, checking: 2, error: 4 };
const stateLabels: Record<string, string> = {
  IDLE: 'Ready to generate a round',
  ROUND_GENERATED: 'Place the cubes',
  WAITING_FOR_PHYSICAL_SETUP: 'Place the cubes',
  ROUND_PREFLIGHT: 'Checking the setup',
  WAITING_FOR_CHILD: 'Waiting for the child',
  EXECUTING_SELECTION: 'Robot moving',
  SUCCESS: 'Round won',
  FAILED: 'Round complete',
  ROBOT_ERROR: 'Operator attention needed',
  CALIBRATION: 'Calibrating the board',
  TEACHING_POSITION: 'Teaching positions',
};
const stages: Record<string, string> = {
  preflight: 'checking the setup',
  planning: 'planning the move',
  moving_to_pregrasp: 'approaching the cube',
  descending: 'lowering to the cube',
  grasping: 'closing the gripper',
  lifting: 'lifting the cube',
  moving_to_destination: 'moving to the drop location',
  releasing: 'releasing the cube',
  retreating: 'leaving the drop location',
};

type Post = (path: string, fields?: object) => Promise<boolean>;

export function OperatorApp() {
  const [password, setPassword] = useState('');
  const [remember, setRemember] = useState(true);
  const [authorized, setAuthorized] = useState(false);
  const [synthetic, setSynthetic] = useState(false);
  const [connected, setConnected] = useState(false);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [faultDetails, setFaultDetails] = useState<Snapshot | null>(null);
  const [mode, setMode] = useState('standard');
  const [christmas, setChristmas] = useState(() => sessionStorage.getItem(christmasKey) === 'true');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [calibration, setCalibration] = useState<CalibrationStatus | null>(null);
  const [calibrationError, setCalibrationError] = useState('');
  const [teaching, setTeaching] = useState<TaughtPosition[] | null>(null);
  const [teachingError, setTeachingError] = useState('');

  useEffect(() => {
    const saved = sessionStorage.getItem(passwordKey);
    if (!saved) return;
    let active = true;
    setOperatorToken(saved);
    void verifyOperatorSession().then((session) => {
      if (!active) return;
      setAuthorized(session.authorized);
      setSynthetic(!!session.synthetic_mock);
    }, () => {
      if (!active) return;
      setOperatorToken('');
      sessionStorage.removeItem(passwordKey);
    });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (!authorized) return;
    return stateSocket((incoming) => {
      setConnected(true);
      setSnapshot((current) => newerSnapshot(current, incoming));
    }, () => setConnected(false));
  }, [authorized]);

  const calibrating = snapshot?.game_state === 'CALIBRATION';
  useEffect(() => {
    if (!authorized || !connected) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const refreshCalibration = () => {
      void getOperatorCalibration().then((value) => {
        if (active) {
          setCalibration(value);
          setCalibrationError('');
        }
      }, (error: Error) => {
        if (active) setCalibrationError(error.message);
      }).finally(() => {
        if (active && !calibrating && !synthetic) timer = setTimeout(refreshCalibration, 1000);
      });
    };
    refreshCalibration();
    void getOperatorTeaching().then((positions) => {
      if (active) {
        setTeaching(positions);
        setTeachingError('');
      }
    }, (error: Error) => {
      if (active) setTeachingError(error.message);
    });
    return () => { active = false; clearTimeout(timer); };
  }, [authorized, connected, calibrating, synthetic]);

  const faultVersion = snapshot?.recoverable_error ? snapshot.version : undefined;
  useEffect(() => {
    if (!authorized || faultVersion === undefined) return;
    let active = true;
    void getOperatorState().then((state) => {
      if (active) setFaultDetails(state);
    }, () => {});
    return () => { active = false; };
  }, [authorized, faultVersion]);

  const authenticate = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setBusy(true);
    setOperatorToken(password);
    try {
      const session = await verifyOperatorSession();
      if (remember) sessionStorage.setItem(passwordKey, password);
      else sessionStorage.removeItem(passwordKey);
      setAuthorized(session.authorized);
      setSynthetic(!!session.synthetic_mock);
      setPassword('');
      setNotice('');
    } catch (error) {
      setOperatorToken('');
      setNotice(error instanceof Error ? error.message : 'Could not sign in.');
    } finally {
      setBusy(false);
    }
  };

  const signOut = () => {
    setOperatorToken('');
    sessionStorage.removeItem(passwordKey);
    setConnected(false);
    setSnapshot(null);
    setFaultDetails(null);
    setNotice('');
    setAuthorized(false);
  };

  const post: Post = async (path, fields = {}) => {
    setBusy(true);
    setNotice('');
    try {
      const result = await api<IntentResponse>(path, { request_id: requestId(), ...fields }, true);
      if (result.snapshot) {
        const updated = result.snapshot;
        setSnapshot((current) => newerSnapshot(current, updated));
        if (updated.recoverable_error) setFaultDetails(updated);
      }
      if (result.status) {
        setCalibration(result.status);
        setCalibrationError('');
      }
      if (!result.accepted) {
        setNotice(result.error?.summary || 'The application rejected the request.');
        return false;
      }
      if (path === '/api/teaching/accept' || path === '/api/teaching/delete') {
        setTeaching(await getOperatorTeaching());
      }
      return true;
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'Could not contact the application.');
      return false;
    } finally {
      setBusy(false);
    }
  };

  if (!authorized) return <main className="operator operator-login">
    <form className="panel" onSubmit={(event) => void authenticate(event)}>
      <h1>Robots and Cubes</h1>
      <label htmlFor="operator-password">Operator password</label>
      <input id="operator-password" type="password" autoComplete="current-password"
        value={password} onChange={(event) => setPassword(event.target.value)} required />
      <label className="check"><input type="checkbox" checked={remember}
        onChange={(event) => setRemember(event.target.checked)} /> Keep me signed in on this tab</label>
      <button className="primary" type="submit" disabled={busy}>Sign in</button>
      {notice && <p className="notice" role="alert">{notice}</p>}
    </form>
  </main>;

  const state = snapshot?.game_state;
  const idle = state === 'IDLE';
  const canConfirm = state === 'ROUND_GENERATED' || state === 'WAITING_FOR_PHYSICAL_SETUP';
  const moving = state === 'EXECUTING_SELECTION';
  const canEnd = snapshot?.round_id && !moving && snapshot.operation.state !== 'reconciliation_required';
  const blocked = busy || !connected;
  const pickup = calibration?.pickup_check;
  const pickupChecking = pickup?.state === pickupCheckState.checking;
  const pickupPending = pickupChecking || pickup?.state === pickupCheckState.waiting;
  const pickupFailed = pickup?.state === pickupCheckState.error;
  const detailedError = faultDetails?.version === snapshot?.version
    ? faultDetails?.recoverable_error : undefined;

  const festive = snapshot?.christmas || (idle && christmas);
  return <main className={festive ? 'operator operator-christmas' : 'operator'}>
    <header className="operator-header">
      <h1>Robots and Cubes <small>Operator</small></h1>
      <button type="button" onClick={signOut}>Sign out</button>
    </header>
    {synthetic && <p className="notice">Synthetic mock mode</p>}
    {!connected && <p className="notice" role="status">Connecting to the game manager…</p>}
    {notice && <p className="notice" role="alert">{notice}</p>}
    {snapshot && <>
      <div className="operator-round">
        <section className="panel round-controls">
          <h2>{stateLabels[state ?? ''] ?? 'Round setup'}</h2>
          {!calibrating && pickup && pickupPending && <div className="pickup-check" role="status">
            <p>{pickupChecking ? 'Checking board reachability' : pickup.detail || 'Starting board check…'}
              {pickupChecking && pickup.total > 0 && ` · ${pickup.completed} of ${pickup.total}`}</p>
            <progress aria-label="Board reachability check" max={pickup.total || undefined}
              value={pickup.total ? pickup.completed : undefined} />
          </div>}
          {!calibrating && pickupFailed && <p className="notice" role="alert">{pickup?.detail}</p>}
          {snapshot.mode && snapshot.round_id && <p className="mode-name">
            {snapshot.mode} mode{snapshot.christmas && <> · <span lang="hr">{christmasCopy.toggle}</span></>}
          </p>}
          {idle && <div className="actions">
            <label>Game mode <select value={mode} onChange={(event) => setMode(event.target.value)}>
              {modes.map((item) => <option value={item} key={item}>{item}</option>)}
            </select></label>
            <label className="christmas-toggle" lang="hr">
              <input type="checkbox" role="switch" checked={christmas} disabled={blocked}
                onChange={(event) => {
                  const enabled = event.target.checked;
                  setChristmas(enabled);
                  sessionStorage.setItem(christmasKey, String(enabled));
                }} />
              {christmasCopy.toggle}
            </label>
            <button type="button" className="primary" disabled={blocked || pickupPending || pickupFailed}
              onClick={() => void post('/api/rounds', { mode, christmas })}>Generate round</button>
          </div>}
          {canConfirm && snapshot.christmas && <p lang="hr">{christmasCopy.setup}</p>}
          {canConfirm && <p>Match the cubes to the board, then clear the work area.</p>}
          <div className="actions">
            {canConfirm && <button className="primary" type="button"
              disabled={blocked || pickupPending || pickupFailed}
              onClick={() => void post('/api/rounds/confirm-setup', { round_id: snapshot.round_id })}>
              Confirm pieces
            </button>}
            {canEnd && <button type="button" disabled={blocked}
              onClick={() => void post('/api/rounds/abort', { round_id: snapshot.round_id })}>
              End round
            </button>}
          </div>
          {moving && snapshot.motion_stage && <p>{stages[snapshot.motion_stage]}</p>}
          {(snapshot.recoverable_error || snapshot.resume_required) && <Recovery
            key={snapshot.operation.id ?? snapshot.round_id} snapshot={snapshot}
            summary={detailedError?.summary || snapshot.recoverable_error?.summary}
            disabled={blocked} post={post} />}
        </section>
        {snapshot.round_id && <Board snapshot={snapshot} selectedCubeId={snapshot.operation.cube_id} />}
      </div>
      {!synthetic && <GripperPanel disabled={blocked} />}
      <section className="panel settings">
        <Calibration board={snapshot.board} status={calibration} error={calibrationError} idle={idle}
          calibrating={calibrating} disabled={blocked} post={post} />
        <Teaching positions={teaching} error={teachingError} disabled={blocked || !idle} post={post} />
      </section>
    </>}
  </main>;
}

function Recovery({ snapshot, summary, disabled, post }: {
  snapshot: Snapshot; summary?: string; disabled: boolean; post: Post;
}) {
  const [inspected, setInspected] = useState(false);
  const error = snapshot.recoverable_error;
  const pending = snapshot.cubes.find((cube) => cube.id === snapshot.operation.cube_id);
  const needsReconciliation = snapshot.operation.state === 'reconciliation_required';
  const selectionFailed = snapshot.game_state === 'ROBOT_ERROR' && !!snapshot.operation.id;
  const preflightFailed = error?.stage === 'preflight' && !selectionFailed;
  const progress = error?.physical_progress;
  const stage = error?.stage ? stages[error.stage] : undefined;
  const diagnosis = error?.code === 12 ? 'Gripper fault'
    : error?.code === 10 ? 'Robot path could not be planned'
      : error?.code === 11 ? 'Motion executor fault' : 'Round paused';
  const resume = async () => {
    const round = { round_id: snapshot.round_id };
    if (!selectionFailed) {
      await post('/api/rounds/confirm-setup', round);
      return;
    }
    const operation = { ...round, operation_id: snapshot.operation.id };
    if (needsReconciliation && !await post('/api/operations/reconcile', {
      ...operation, resolution: 'retry_safe',
    })) return;
    await post('/api/operations/retry', operation);
  };

  return <div className="fault">
    <h3>{diagnosis}</h3>
    {pending && <p>{pending.visual_kind} cube at column {pending.column + 1}, row {pending.row + 1}
      {stage && <> · {stage}</>}</p>}
    {summary && <p role="alert">{summary}</p>}
    {error?.code === 12 && <p>Check the Robotiq connection, fault status, and jaws.</p>}
    {error?.code === 10 && <p>Check the indicated cell, obstacles, and board calibration.</p>}
    {error?.code === 11 && <p>Check the pick-and-place executor and the robot pendant.</p>}
    {progress === 2 && <p>The gripper may be holding the cube.</p>}
    {progress === 3 && <p>The cube may have moved from its board position.</p>}
    {progress === 4 && <p>The cube may already be at the drop location.</p>}
    {progress === 5 && <p>The robot and cube positions need to be verified.</p>}
    {error && <details><summary>Show details</summary>
      <p>Error {error.code}{stage && <> · {stage}</>}</p>
      {snapshot.operation.id && <p>Operation <code>{snapshot.operation.id}</code></p>}
    </details>}
    {(selectionFailed || snapshot.resume_required) && <label className="check">
      <input type="checkbox" checked={inspected} disabled={disabled}
        onChange={(event) => setInspected(event.target.checked)} />
      The robot is idle and the physical setup matches the board shown.
    </label>}
    {selectionFailed && <p>Return the selected cube to the highlighted cell before resuming.</p>}
    {(selectionFailed || snapshot.resume_required || preflightFailed) && <div className="actions">
      <button className="primary" type="button"
        disabled={disabled || ((selectionFailed || snapshot.resume_required) && !inspected)}
        onClick={() => void resume()}>{preflightFailed ? 'Check setup again' : 'Resume round'}</button>
      {needsReconciliation && <button type="button" disabled={disabled}
        onClick={() => {
          if (window.confirm('Confirm that the robot has stopped and you have inspected the cube.')) {
            void post('/api/operations/reconcile', {
              round_id: snapshot.round_id, operation_id: snapshot.operation.id,
              resolution: 'abort_required',
            });
          }
        }}>End after inspection</button>}
    </div>}
  </div>;
}

const calibrationPoints = [
  { id: 'P0', description: 'Origin' },
  { id: 'PX', description: '+X corner' },
  { id: 'PY', description: '+Y corner' },
  { id: 'PXY', description: 'Opposite corner (optional)' },
] as const;
const calibrationAxes = ['X', 'Y', 'Z'] as const;

function Calibration({ board, status, error, idle, calibrating, disabled, post }: {
  board: Snapshot['board'];
  status: CalibrationStatus | null; error: string; idle: boolean; calibrating: boolean;
  disabled: boolean; post: Post;
}) {
  const captured = status?.captured_points ?? [];

  return <div>
    <h2>Calibration</h2>
    {status?.active_valid && <p>Loaded calibration <code>{status.calibration_id}</code></p>}
    {status?.reason && <p className="notice">{status.reason}</p>}
    {error && <p className="notice">{error}</p>}
    <figure className="calibration-diagram">
      <figcaption>Board from above. Match the diagram to the board’s marked corners.</figcaption>
      <div className="calibration-map">
        <div className="calibration-grid" style={{
          aspectRatio: `${board.columns} / ${board.rows}`,
          backgroundSize: `${100 / board.columns}% ${100 / board.rows}%`,
        }} aria-hidden="true">
          <span className="calibration-axis axis-x">+X →</span>
          <span className="calibration-axis axis-y">↑ +Y</span>
        </div>
        {calibrationPoints.map(({ id, description }) => (
          <div className={`calibration-point calibration-point-${id}${captured.includes(id) ? ' captured' : ''}`}
            key={id}>
            <strong>{id}</strong>
            <span>{description}</span>
            {captured.includes(id) && <span className="calibration-captured">✓ Captured</span>}
          </div>
        ))}
      </div>
    </figure>
    {!calibrating && <button type="button" disabled={disabled || !idle || !status}
      onClick={() => void post('/api/calibration/start')}>Recalibrate</button>}
    {calibrating && status && <CalibrationDraft
      key={status.pen_offset_m.join(',')} status={status} disabled={disabled} post={post} />}
  </div>;
}

function CalibrationDraft({ status, disabled, post }: {
  status: CalibrationStatus; disabled: boolean; post: Post;
}) {
  const savedMm = status.pen_offset_m.map((value) => Number((value * 1000).toFixed(6)));
  const [offsetInputs, setOffsetInputs] = useState(() => savedMm.map(String));
  const offsetMm = offsetInputs.map((value) => value === '' ? NaN : Number(value));
  const offsetChanged = offsetMm.some((value, index) => value !== savedMm[index]);
  const validated = status.state === 5;
  const captured = status.captured_points;
  const allCaptured = calibrationPoints.every(({ id }) => id === 'PXY' || captured.includes(id));

  const saveOffset = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (disabled || !offsetChanged || !offsetMm.every(Number.isFinite)) return;
    void post('/api/calibration/pen-offset', {
      pen_offset_m: offsetMm.map((value) => value / 1000),
    });
  };

  return <>
    <p>Enter the pen-tip offset from <code>tool0</code> in millimetres.</p>
    <form className="calibration-entry" onSubmit={saveOffset}>
      {calibrationAxes.map((axis, index) => <label key={axis}>{axis} (mm)
        <input name={axis} type="number" step="any" required disabled={disabled}
          value={offsetInputs[index]} onChange={(event) => {
            const value = event.target.value;
            setOffsetInputs((current) => current.map((input, i) => i === index ? value : input));
          }} />
      </label>)}
      <button type="submit"
        disabled={disabled || !offsetChanged || !offsetMm.every(Number.isFinite)}>Apply offset</button>
      {offsetChanged && <button type="button" disabled={disabled}
        onClick={() => setOffsetInputs(savedMm.map(String))}>Discard edits</button>}
    </form>
    {captured.length > 0 && <p>Changing the offset clears the draft’s captured corners.</p>}
    <p>Put the pen on each marker, then capture its measured position.</p>
    <div className="actions">
      {calibrationPoints.map(({ id }) => <button key={id} type="button"
        disabled={disabled || validated || offsetChanged}
        onClick={() => void post('/api/calibration/capture', { point_name: id })}>
        {captured.includes(id) ? `Recapture ${id}` : `Capture ${id}`}
      </button>)}
    </div>
    <div className="actions">
      <button type="button" disabled={disabled || !allCaptured || validated || offsetChanged}
        onClick={() => void post('/api/calibration/validate')}>Validate grid</button>
      <button type="button" className="primary" disabled={disabled || !validated || offsetChanged}
        onClick={() => void post('/api/calibration/accept')}>Accept calibration</button>
      <button type="button" disabled={disabled}
        onClick={() => void post('/api/calibration/cancel')}>Cancel draft</button>
    </div>
  </>;
}

const teachingPositions = [
  {
    name: 'home', label: 'Home position', kind: 'joint_state', destinationType: '',
    description: 'The arm’s parked pose at the start or end of play.',
  },
  {
    name: 'safe', label: 'Clearance position', kind: 'joint_state', destinationType: '',
    description: 'An arm pose with the gripper clear of the board and drop-off areas.',
  },
  {
    name: 'green_reward', label: 'Correct answer (reward drop-off)',
    kind: 'cartesian_destination', destinationType: 'reward',
    description: 'The gripper’s release pose for the correctly selected cube.',
  },
  {
    name: 'red_1', label: 'Incorrect answer (single-cube spot)',
    kind: 'cartesian_destination', destinationType: 'red_slot',
    description: 'The release pose at a fixed spot that holds one incorrect cube.',
  },
  {
    name: 'red_bin', label: 'Incorrect answer (collection bin)',
    kind: 'cartesian_destination', destinationType: 'red_bin',
    description: 'The release pose over a bin or tray that can hold several incorrect cubes.',
  },
];

function Teaching({ positions, error, disabled, post }: {
  positions: TaughtPosition[] | null; error: string; disabled: boolean; post: Post;
}) {
  const [name, setName] = useState('home');
  const selected = teachingPositions.find((position) => position.name === name) ?? teachingPositions[0];
  return <details>
    <summary>Teach robot positions</summary>
    {error && <p className="notice">{error}</p>}
    {positions && positions.length > 0 && <p>Saved positions {positions.map((position) => (
      teachingPositions.find((entry) => entry.name === position.name)?.label ?? position.name
    )).join(' · ')}</p>}
    <label>Position <select value={selected.name} onChange={(event) => setName(event.target.value)}>
      {teachingPositions.map((position) => <option value={position.name} key={position.name}>
        {position.label}
      </option>)}
    </select></label>
    <p>{selected.description}</p>
    <div className="actions">
      <button type="button" disabled={disabled || !positions}
        onClick={() => void post('/api/teaching/capture', {
          name: selected.name, kind: selected.kind, destination_type: selected.destinationType,
        })}>Capture candidate</button>
      <button type="button" disabled={disabled || !positions}
        onClick={() => void post('/api/teaching/accept', { name: selected.name })}>Accept position</button>
      <button type="button" disabled={disabled || !positions?.some((position) => position.name === selected.name)}
        onClick={() => void post('/api/teaching/delete', { name: selected.name })}>Delete position</button>
    </div>
  </details>;
}
