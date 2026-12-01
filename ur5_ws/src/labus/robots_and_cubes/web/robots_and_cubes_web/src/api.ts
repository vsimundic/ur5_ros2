import type { CalibrationStatus, ChildText, Snapshot, TaughtPosition } from './types';

export function requestId(): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
    byte.toString(16).padStart(2, '0')).join('');
}

let operatorToken = '';
export function setOperatorToken(token: string) { operatorToken = token; }

export async function api<T>(path: string, body?: unknown, operator = false): Promise<T> {
  const headers: Record<string, string> = body === undefined ? {} : { 'Content-Type': 'application/json' };
  if (operator && operatorToken) headers.Authorization = `Operator ${encodeURIComponent(operatorToken)}`;
  const response = await fetch(path, body === undefined
    ? { headers, cache: 'no-store' }
    : { method: 'POST', headers, body: JSON.stringify(body) });
  if (!response.ok) {
    const error = await response.json().catch(() => undefined) as { detail?: unknown } | undefined;
    throw new Error(typeof error?.detail === 'string' ? error.detail : response.statusText);
  }
  return response.json() as Promise<T>;
}

export const getState = () => api<Snapshot>('/api/state');
export const getOperatorState = () => api<Snapshot>('/api/operator/state', undefined, true);
export const getChildText = () => api<ChildText>('/api/kid/text');
export const verifyOperatorSession = () =>
  api<{ authorized: boolean; synthetic_mock?: boolean }>('/api/operator/session', undefined, true);
export const getOperatorCalibration = () => api<CalibrationStatus>('/api/calibration', undefined, true);
export const getOperatorTeaching = () => api<TaughtPosition[]>('/api/teaching', undefined, true);

export function stateSocket(
  onSnapshot: (snapshot: Snapshot) => void,
  onDisconnected: () => void,
): () => void {
  let socket: WebSocket;
  let retry: ReturnType<typeof setTimeout>;
  let closed = false;
  function connect() {
    socket = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/ws`);
    socket.onmessage = (event) => {
      if (closed) return;
      const payload = JSON.parse(event.data) as { type: string; snapshot: Snapshot };
      if (payload.type === 'snapshot') onSnapshot(payload.snapshot);
    };
    socket.onclose = () => {
      if (closed) return;
      onDisconnected();
      retry = setTimeout(connect, 1000);
    };
  }
  connect();
  return () => {
    closed = true;
    clearTimeout(retry);
    socket.close();
  };
}
