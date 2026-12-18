/** Pure helpers for the execution visualizer. No React, no DOM, so the
 *  logic can be checked without rendering: step clamping, snapshot
 *  formatting (text only, trace values are untrusted), and graph layout.
 *  The trace is data; the scrubber is an index. */

export interface TraceStep {
  i: number;
  line: number;
  event: "line" | "call" | "return" | "exception";
  stack: string[];
  locals: Record<string, unknown>;
  stdout_so_far: string;
  /** True when this step's line carried a breakpoint marker (item 8). */
  marker?: boolean;
}

export interface FullTrace {
  version: number;
  language: string;
  room_id: string;
  source_lines: string[];
  /** 1-based lines the runner marked before the run (item 8). */
  markers?: number[];
  steps: TraceStep[];
  result: {
    status: "ok" | "error" | "truncated";
    steps_captured: number;
    truncated: boolean;
    error: string | null;
  };
}

export function clampStep(index: number, stepCount: number): number {
  if (stepCount <= 0) return 0;
  if (index < 0) return 0;
  if (index >= stepCount) return stepCount - 1;
  return index;
}

/** Render one snapshot value as plain text. Truncation markers stay
 *  visible and honest; nothing is rendered as HTML anywhere upstream. */
export function formatSnapshot(value: unknown): string {
  if (value === null) return "None";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  if (Array.isArray(value)) {
    return `[${value.map(formatSnapshot).join(", ")}]`;
  }
  if (typeof value === "object") {
    const obj = value as Record<string, unknown>;
    if (typeof obj["repr"] === "string" && ("args" in obj || "kwargs" in obj)) {
      // functools.partial snapshot (schema v2): bound call arguments.
      const args = Array.isArray(obj["args"]) ? obj["args"].map(formatSnapshot) : [];
      const kwargs =
        obj["kwargs"] && typeof obj["kwargs"] === "object"
          ? Object.entries(obj["kwargs"] as Record<string, unknown>).map(
              ([k, v]) => `${k}=${formatSnapshot(v)}`,
            )
          : [];
      const cut = obj["__trace_truncated__"] === true ? " truncated" : "";
      return `${obj["repr"]}(${[...args, ...kwargs].join(", ")})${cut}`;
    }
    if (obj["__trace_truncated__"] === true) {
      const typeName = typeof obj["type"] === "string" ? obj["type"] : "value";
      if (obj["preview"] !== undefined) {
        // Container/instance summary cut by the caps: the preview that
        // was kept stays visible, the marker says it is partial.
        const len = "length" in obj ? ` len=${obj["length"]}` : "";
        return `<${typeName}${len} ${formatSnapshot(obj["preview"])} truncated>`;
      }
      const preview = obj["value"];
      // The snapshot keeps up to the tracer's char cap; the panel shows
      // a readable head of it, the marker carries the honesty.
      const head =
        typeof preview === "string" && preview.length > 120
          ? `${preview.slice(0, 120)}…`
          : preview;
      const shown = preview === undefined ? "" : `: ${formatSnapshot(head)}`;
      return `<${typeName} truncated${shown}>`;
    }
    if (typeof obj["type"] === "string" && "length" in obj) {
      // Container/instance summary: type, length, shallow preview.
      const preview = obj["preview"];
      const shown = preview === undefined ? "" : ` ${formatSnapshot(preview)}`;
      return `<${obj["type"]} len=${obj["length"]}${shown}>`;
    }
    if (typeof obj["repr"] === "string") return obj["repr"];
    const entries = Object.entries(obj).map(
      ([k, v]) => `${k}: ${formatSnapshot(v)}`,
    );
    return `{${entries.join(", ")}}`;
  }
  return String(value);
}

/** Lay the execution graph out: x is time (step order), y is the source
 *  line. Loops show up as the path revisiting a row; calls and returns
 *  are just steps like any other, the event label carries the meaning. */
export function graphPoints(
  steps: TraceStep[],
  width: number,
  height: number,
): { x: number; y: number }[] {
  if (steps.length === 0) return [];
  const lines = steps.map((s) => s.line);
  const minLine = Math.min(...lines);
  const maxLine = Math.max(...lines);
  const span = Math.max(maxLine - minLine, 1);
  const padX = 12;
  const padY = 14;
  const innerW = Math.max(width - padX * 2, 1);
  const innerH = Math.max(height - padY * 2, 1);
  return steps.map((s, idx) => ({
    x: padX + (steps.length === 1 ? innerW / 2 : (idx / (steps.length - 1)) * innerW),
    y: padY + ((s.line - minLine) / span) * innerH,
  }));
}

/** Base step length in ms; playback speed divides it. */
export const BASE_STEP_MS = 700;

export function stepIntervalMs(speed: number): number {
  return Math.max(Math.round(BASE_STEP_MS / speed), 50);
}

/** Toggle one 1-based marker line; result stays sorted, capped at the
 *  backend's 100-marker limit. */
export function toggleMarker(markers: number[], line: number): number[] {
  if (markers.includes(line)) return markers.filter((m) => m !== line);
  if (markers.length >= 100) return markers;
  return [...markers, line].sort((a, b) => a - b);
}

/** Step indexes tagged as marker hits, in trace order. */
export function markerSteps(steps: TraceStep[]): number[] {
  const out: number[] = [];
  steps.forEach((s, i) => {
    if (s.marker) out.push(i);
  });
  return out;
}

/** Next (dir=1) or previous (dir=-1) marker step strictly past the
 *  current step, or null when there is none that way. No wrap: the
 *  ends of the trace are real ends. */
export function jumpToMarker(
  steps: TraceStep[],
  current: number,
  dir: 1 | -1,
): number | null {
  const hits = markerSteps(steps);
  if (dir === 1) return hits.find((i) => i > current) ?? null;
  const before = hits.filter((i) => i < current);
  return before.length > 0 ? before[before.length - 1] : null;
}
