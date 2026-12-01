export type VisualKind = 'red' | 'green' | 'blue' | 'black' | 'white';
export type Coordinate = { x: number; y: number };

export type Cube = {
  id: string;
  visual_kind: VisualKind;
  symbol: string;
  column: number;
  row: number;
  game_coordinate: Coordinate;
  removed: boolean;
};

export type ReportedError = {
  code: number;
  summary: string;
  physical_progress: number;
  stage?: string | null;
};

export type Snapshot = {
  version: number;
  round_id: string | null;
  mode: string | null;
  christmas?: boolean;
  game_state: string;
  board: { rows: number; columns: number };
  origin: { column: number; row: number; rotation_deg: number; handedness: string } | null;
  target_visual_kind: VisualKind | null;
  target_coordinate: Coordinate | null;
  cubes: Cube[];
  answer_order: string[];
  selected_answer_ids: string[];
  disabled_answer_ids: string[];
  attempts_remaining: number;
  readiness: { game_flow_ready: boolean };
  motion_stage: string | null;
  operation: {
    state: string;
    request_id: string | null;
    id: string | null;
    cube_id?: string | null;
  };
  recoverable_error: ReportedError | null;
  resume_required?: boolean;
};

export type CalibrationStatus = {
  state: number;
  active_valid: boolean;
  calibration_id: string | null;
  reason: string | null;
  captured_points: string[];
  pen_offset_m: [number, number, number];
  pickup_check?: { state: number; completed: number; total: number; detail: string };
};

export type TaughtPosition = { name: string };
export type IntentResponse = {
  accepted: boolean;
  snapshot?: Snapshot;
  status?: CalibrationStatus;
  error?: ReportedError | null;
};

export type ChildText = Record<string, string | Record<string, string>>;
