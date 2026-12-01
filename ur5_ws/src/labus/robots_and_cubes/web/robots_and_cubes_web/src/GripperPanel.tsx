import { useEffect, useState } from 'react';

import { api, requestId } from './api';

type GripperStatus = {
  fresh: boolean;
  connected: boolean;
  activated: boolean;
  ready: boolean;
  fault_code: number;
  diagnostic: string;
  busy: boolean;
  can_activate: boolean;
  can_move: boolean;
  blocked_reason: string;
  command_message: string;
  command_failed: boolean;
};

type Command = 'activate' | 'open' | 'close';

export function GripperPanel({ disabled }: { disabled: boolean }) {
  const [status, setStatus] = useState<GripperStatus | null>(null);
  const [statusError, setStatusError] = useState('');
  const [commandError, setCommandError] = useState('');
  const [sending, setSending] = useState(false);

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const refresh = async () => {
      try {
        const latest = await api<GripperStatus>('/api/gripper', undefined, true);
        if (active) {
          setStatus(latest);
          setStatusError('');
        }
      } catch (error) {
        if (active) {
          setStatus(null);
          setStatusError(error instanceof Error ? error.message : 'Gripper status unavailable.');
        }
      } finally {
        if (active) timer = setTimeout(() => void refresh(), 750);
      }
    };
    void refresh();
    return () => { active = false; clearTimeout(timer); };
  }, []);

  const runCommand = async (command: Command) => {
    setSending(true);
    setCommandError('');
    try {
      const result = await api<{ accepted: boolean; message: string }>(
        '/api/gripper/command', { command, request_id: requestId() }, true,
      );
      if (!result.accepted) {
        setCommandError(result.message || 'The gripper command was rejected.');
      }
      setStatus(await api<GripperStatus>('/api/gripper', undefined, true));
    } catch (error) {
      setCommandError(error instanceof Error ? error.message : 'Could not send the gripper command.');
    } finally {
      setSending(false);
    }
  };

  let connection = 'Waiting for status';
  let activation = 'Unknown';
  if (status?.fresh) {
    connection = status.connected ? 'Connected' : 'Disconnected';
    if (status.connected) {
      activation = status.ready ? 'Ready' : status.activated ? 'Activated' : 'Inactive';
    }
  }
  const locked = disabled || sending || status?.busy;
  return <section className="panel gripper-panel" aria-label="Robotiq 3F gripper">
    <h2>Gripper</h2>
    <dl className="gripper-status">
      <div><dt>Connection</dt><dd>{connection}</dd></div>
      <div><dt>Activation</dt><dd>{activation}</dd></div>
      <div><dt>Fault</dt><dd>{status?.fresh && status.connected
        ? `0x${status.fault_code.toString(16).padStart(2, '0').toUpperCase()}` : '—'}</dd></div>
    </dl>
    {(statusError || status?.diagnostic) && <p>{statusError || status?.diagnostic}</p>}
    {status?.blocked_reason && <p>{status.blocked_reason}</p>}
    <div className="actions">
      <button type="button" disabled={locked || !status?.can_activate}
        onClick={() => void runCommand('activate')}>Activate</button>
      <button type="button" disabled={locked || !status?.can_move}
        onClick={() => void runCommand('open')}>Open</button>
      <button type="button" disabled={locked || !status?.can_move}
        onClick={() => void runCommand('close')}>Close</button>
    </div>
    <p className="gripper-note">Keep fingers and objects clear before sending a command.</p>
    {commandError ? <p className="notice" role="alert">{commandError}</p> :
      status?.command_message && <p className={status.command_failed ? 'notice' : undefined}
        role="status">{status.command_message}</p>}
  </section>;
}
