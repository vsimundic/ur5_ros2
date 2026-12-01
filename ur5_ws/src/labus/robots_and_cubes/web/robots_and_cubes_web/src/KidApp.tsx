import { useEffect, useRef, useState } from 'react';

import { api, getChildText, getState, requestId, stateSocket } from './api';
import { Board } from './Board';
import { ChristmasMotif } from './ChristmasMotif';
import christmasCopy from './christmas.json';
import { childText } from './childText';
import {
  answerCubes, displayCoordinate, heartCount, inputLocked, relativeLocation, usesCellSelection,
} from './gameView';
import { newerSnapshot, selectionIntent, type PendingSelection } from './intent';
import type { ChildText, Cube, IntentResponse, Snapshot, VisualKind } from './types';

const shapeSymbols: Record<VisualKind, string> = {
  green: '★', blue: '●', red: '♥', black: '▲', white: '☾',
};
const christmasPrompts: Record<string, string> = christmasCopy.prompts;
type TargetPiece = { visual_kind: VisualKind; symbol: string };

export function KidApp() {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [text, setText] = useState<ChildText | null>(null);
  const [connected, setConnected] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [notice, setNotice] = useState(false);
  const [networkError, setNetworkError] = useState(false);
  const pendingSelection = useRef<PendingSelection | null>(null);
  const sending = useRef(false);

  useEffect(() => {
    let mounted = true;
    void getChildText().then((copy) => {
      if (mounted) setText(copy);
    }, () => {
      if (mounted) setNetworkError(true);
    });
    const close = stateSocket((incoming) => {
      setConnected(true);
      setSnapshot((current) => newerSnapshot(current, incoming));
      setNotice(false);
    }, () => setConnected(false));
    return () => { mounted = false; close(); };
  }, []);

  if (networkError) return <main className="kid kid-loading">
    <p role="status">Igra se trenutačno ne može učitati.</p>
    <button type="button" onClick={() => location.reload()}>Učitaj ponovno</button>
  </main>;
  if (!snapshot || !text) return <main className="kid kid-loading">
    <p role="status">{text ? childText(text, 'common', 'loading') : 'Učitavanje igre…'}</p>
  </main>;

  const locked = !connected || inputLocked(snapshot, submitting);
  const cellSelection = usesCellSelection(snapshot.mode);
  const targetKind = snapshot.target_visual_kind;
  const targetPiece = targetKind ? { visual_kind: targetKind, symbol: shapeSymbols[targetKind] } : null;
  const moving = snapshot.game_state === 'EXECUTING_SELECTION' || submitting;
  const waiting = !connected || !!snapshot.recoverable_error || snapshot.resume_required;
  const result = snapshot.game_state === 'SUCCESS' || snapshot.game_state === 'FAILED';
  const showWrongHint = !locked && snapshot.disabled_answer_ids.length > 0;
  let instruction = childText(text, 'common', 'setting_up');
  if (waiting || notice) instruction = childText(text, 'error', 'placeholder');
  else if (moving) instruction = childText(text, 'motion', 'waiting');
  else if (!locked && snapshot.mode) {
    instruction = (snapshot.christmas && christmasPrompts[snapshot.mode])
      || childText(text, snapshot.mode, 'instruction');
  }

  const submit = async (cubeId: string) => {
    if (locked || sending.current || !snapshot.round_id) return;
    const intent = selectionIntent(pendingSelection.current, cubeId, requestId);
    pendingSelection.current = intent;
    sending.current = true;
    setSubmitting(true);
    setNotice(false);
    try {
      const response = await api<IntentResponse>('/api/rounds/selections', {
        request_id: intent.requestId, round_id: snapshot.round_id, cube_id: cubeId,
      });
      if (response.snapshot) setSnapshot((current) => newerSnapshot(current, response.snapshot!));
      setNotice(!response.accepted);
      pendingSelection.current = null;
    } catch {
      setNotice(true);
      try {
        const current = await getState();
        setSnapshot((previous) => newerSnapshot(previous, current));
      } catch {
        // Keep the last board on screen while the connection recovers.
      }
    } finally {
      sending.current = false;
      setSubmitting(false);
    }
  };

  return <main className={snapshot.christmas ? 'kid kid-christmas' : 'kid'}>
    <header className="kid-header">
      <h1>{snapshot.christmas ? christmasCopy.title : text.title as string}</h1>
      {snapshot.round_id && <div className="lives"
        aria-label={`${childText(text, 'common', 'attempts')}: ${heartCount(snapshot)}`}>
        <span>{childText(text, 'common', 'attempts')}</span>
        <span className="hearts" aria-hidden="true">{Array.from(
          { length: heartCount(snapshot) }, (_, index) => <span key={index}>♥</span>,
        )}</span>
      </div>}
    </header>
    <div className="kid-game">
      {result ? <Result text={text} success={snapshot.game_state === 'SUCCESS'}
        snapshot={snapshot} target={targetPiece}/> :
        <section className="question" aria-live="polite">
          <h2>{instruction}</h2>
          {!locked && <Task text={text} snapshot={snapshot} target={targetPiece}/>}
          {showWrongHint && <p className="wrong-hint">{childText(text, 'wrong', 'one_left')}</p>}
        </section>}
      <Board
        snapshot={snapshot}
        interactive={cellSelection}
        disabled={locked}
        selectedCubeId={snapshot.operation.cube_id ?? (submitting ? pendingSelection.current?.cubeId : null)}
        cubeLabel={(cube) => {
          if (snapshot.mode === 'easy') return childText(text, 'colours', cube.visual_kind);
          return snapshot.christmas
            ? christmasCopy.motifs[cube.visual_kind].name
            : childText(text, 'shapes', cube.visual_kind);
        }}
        onCubeSelect={(cubeId) => void submit(cubeId)}
      />
      <div className="kid-controls">
        {!result && snapshot.round_id && !cellSelection && <>
          {(snapshot.mode === 'standard' || snapshot.mode === 'challenge') &&
            <p className="coordinate-label">{childText(text, 'common', 'coordinate')}</p>}
          <div className="answers">
            {answerCubes(snapshot).map((cube) => <Answer
              key={cube.id} cube={cube} mode={snapshot.mode}
              christmas={snapshot.christmas}
              disabled={locked || snapshot.disabled_answer_ids.includes(cube.id)}
              text={text} onClick={() => void submit(cube.id)}
            />)}
          </div>
        </>}
        {!locked && cellSelection && <p className="action-prompt">{childText(text, 'common', 'choose_cell')}</p>}
      </div>
    </div>
  </main>;
}

function Task({ text, snapshot, target }: { text: ChildText; snapshot: Snapshot; target: TargetPiece | null }) {
  if (snapshot.christmas && target && (snapshot.mode === 'beginner' || snapshot.mode === 'challenge')) {
    return <p className="target-piece christmas-target">
      {christmasCopy.target}
      <span className={`christmas-chip ${target.visual_kind}`}>
        <ChristmasMotif colour={target.visual_kind} />
      </span>
      <strong>{christmasCopy.motifs[target.visual_kind].name}</strong>
    </p>;
  }
  if ((snapshot.mode === 'easy' || snapshot.mode === 'beginner' || snapshot.mode === 'challenge') && target) {
    return <p className="target-piece">
      {childText(text, snapshot.mode, 'target_prefix')}{' '}
      {snapshot.mode === 'easy'
        ? <strong>{childText(text, 'colours', target.visual_kind)}</strong>
        : snapshot.mode === 'beginner'
          ? <strong>{childText(text, 'shapes', target.visual_kind)}</strong>
        : <strong className={snapshot.mode === 'challenge' ? `shape-target ${target.visual_kind}` : 'shape-target'}>{target.symbol}</strong>}
    </p>;
  }
  if (snapshot.mode === 'spatial' && snapshot.target_coordinate) {
    return <p className="target-location">
      {childText(text, 'spatial', 'target_prefix')} <strong>{relativeLocation(snapshot.target_coordinate, text)}</strong>
    </p>;
  }
  return null;
}

function Answer({ cube, mode, christmas, disabled, text, onClick }: {
  cube: Cube; mode: string | null; christmas?: boolean; disabled: boolean; text: ChildText; onClick: () => void;
}) {
  if (mode === 'standard' || mode === 'challenge') {
    return <button className="coordinate-answer" type="button" disabled={disabled} onClick={onClick}>
      <strong>{displayCoordinate(cube.game_coordinate)}</strong>
    </button>;
  }
  if (christmas) {
    return <button className="christmas-answer" type="button" disabled={disabled} onClick={onClick}>
      <span className={`christmas-chip ${cube.visual_kind}`}>
        <ChristmasMotif colour={cube.visual_kind} />
      </span>
      <span>{christmasCopy.motifs[cube.visual_kind].name}</span>
    </button>;
  }
  const label = mode === 'easy' ? childText(text, 'colours', cube.visual_kind) : cube.symbol;
  return <button type="button" disabled={disabled} onClick={onClick} className={mode === 'easy' ? `answer-colour ${cube.visual_kind}` : ''}>
    <strong aria-label={childText(text, 'shapes', cube.visual_kind)}>{label}</strong>
  </button>;
}

function Result({ text, snapshot, target, success }: {
  text: ChildText; snapshot: Snapshot; target: TargetPiece | null; success: boolean;
}) {
  if (success) return <section className="result success" role="status">
    <div className="result-icon" aria-hidden="true">★</div>
    <h2>{childText(text, 'success', 'title')}</h2>
    <p>{snapshot.christmas ? christmasCopy.success : childText(text, 'success', 'text')}</p>
  </section>;

  let answer = '';
  if (snapshot.mode === 'standard' || snapshot.mode === 'challenge') {
    if (snapshot.target_coordinate) answer = displayCoordinate(snapshot.target_coordinate);
  } else if (target) {
    if (snapshot.mode === 'easy') answer = childText(text, 'colours', target.visual_kind);
    else if (snapshot.christmas) answer = christmasCopy.motifs[target.visual_kind].name;
    else if (snapshot.mode === 'beginner') answer = childText(text, 'shapes', target.visual_kind);
    else answer = target.symbol;
  }
  return <section className="result failure" role="status">
    <h2>{childText(text, 'failure', 'title')}</h2>
    <p className="loss-message">{childText(text, 'failure', 'lost')}</p>
    {answer && <p>{childText(text, 'failure', 'answer_prefix')} {answer}</p>}
  </section>;
}
