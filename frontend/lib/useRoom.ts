"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import * as Y from "yjs";
import { WebsocketProvider } from "y-websocket";
import {
  API_BASE,
  CURSOR_COLORS,
  Language,
  ROOM_CODE_RE,
  fetchJson,
  fetchRoom,
  fetchTrace,
  getDisplayName,
  wsBase,
} from "./room";
import { toggleMarker } from "./trace";
import type { FullTrace } from "./trace";

export interface Member {
  clientId: number;
  name: string;
  color: string;
  self: boolean;
}

type Awareness = WebsocketProvider["awareness"];

const HEX_COLOR_RE = /^#[0-9a-f]{6}([0-9a-f]{2})?$/i;
const FALLBACK_COLOR = "#64748b";
const MAX_NAME_LENGTH = 40;

/** Remote awareness is attacker-controlled: any room member can set
 * their user state with a custom Yjs client, and y-codemirror
 * interpolates color/colorLight straight into style attributes.
 * Only plain hex colors may reach the editor or the member list. */
export function safeColor(value: unknown, fallback = FALLBACK_COLOR): string {
  return typeof value === "string" && HEX_COLOR_RE.test(value)
    ? value
    : fallback;
}

function sanitizeRemoteAwareness(aw: Awareness): void {
  aw.getStates().forEach((state, clientId) => {
    if (clientId === aw.clientID) return;
    const user = (state as {
      user?: { name?: unknown; color?: unknown; colorLight?: unknown };
    } | undefined)?.user;
    if (!user) return;
    // Mutating the local copy of a remote state does not rebroadcast.
    user.color = safeColor(user.color);
    user.colorLight = safeColor(user.colorLight, `${user.color}44`);
    if (typeof user.name === "string") {
      user.name = user.name.slice(0, MAX_NAME_LENGTH);
    }
  });
}

function collectMembers(aw: Awareness): Member[] {
  const out: Member[] = [];
  aw.getStates().forEach((state, clientId) => {
    const user = (state as { user?: { name?: string; color?: string } } | undefined)?.user;
    if (!user) return;
    out.push({
      clientId,
      name: (user.name ?? "Anonymous").slice(0, MAX_NAME_LENGTH),
      color: safeColor(user.color),
      self: clientId === aw.clientID,
    });
  });
  out.sort((a, b) => Number(b.self) - Number(a.self) || a.name.localeCompare(b.name));
  return out;
}

/**
 * Owns everything a room page needs: the shared Yjs doc, the editing relay
 * connection, presence, the room event socket (members + finished traces),
 * the shared language, and the run action.
 */
export function useRoom(code: string) {
  const [doc] = useState(() => new Y.Doc());
  const [awareness, setAwareness] = useState<Awareness | null>(null);
  const [yConnected, setYConnected] = useState(false);
  const [eventsConnected, setEventsConnected] = useState(false);
  const [members, setMembers] = useState<Member[]>([]);
  const [memberCount, setMemberCount] = useState(0);
  const [language, setLanguageState] = useState<Language>("python");
  const [roomMissing, setRoomMissing] = useState(false);

  // Breakpoint markers (item 8) are per-user: they ride along on this
  // client's runs, they are not shared through the room doc.
  const [markers, setMarkers] = useState<number[]>([]);
  const onToggleMarker = useCallback((line: number) => {
    setMarkers((prev) => toggleMarker(prev, line));
  }, []);
  const [runState, setRunState] = useState<"idle" | "running">("idle");
  const [runError, setRunError] = useState<string | null>(null);
  const [trace, setTrace] = useState<FullTrace | null>(null);
  const [traceId, setTraceId] = useState<string | null>(null);
  const seenTraceIds = useRef(new Set<string>());

  const loadTrace = useCallback(async (traceId: string) => {
    if (seenTraceIds.current.has(traceId)) return;
    seenTraceIds.current.add(traceId);
    try {
      setTrace(await fetchTrace(traceId));
      setTraceId(traceId);
    } catch {
      // A trace id we cannot load is not worth breaking the room over;
      // the next run replaces it.
    }
  }, []);

  // Editing relay + presence + shared language.
  useEffect(() => {
    // An invalid code never reaches a room: the page renders the
    // invalid-code screen instead, so open no connections for it.
    if (!ROOM_CODE_RE.test(code)) return;
    const provider = new WebsocketProvider(`${wsBase()}/yjs`, code, doc);
    const name = getDisplayName();
    const color = CURSOR_COLORS[provider.awareness.clientID % CURSOR_COLORS.length];
    provider.awareness.setLocalStateField("user", {
      name,
      color,
      colorLight: `${color}44`,
    });
    // Registered before setAwareness mounts the editor, so this runs
    // ahead of the y-codemirror plugin's own awareness handler.
    const onSanitize = () => sanitizeRemoteAwareness(provider.awareness);
    provider.awareness.on("change", onSanitize);
    sanitizeRemoteAwareness(provider.awareness);
    setAwareness(provider.awareness);

    const onStatus = ({ status }: { status: string }) => setYConnected(status === "connected");
    const onAwareness = () => setMembers(collectMembers(provider.awareness));
    provider.on("status", onStatus);
    provider.awareness.on("change", onAwareness);
    onAwareness();

    const meta = doc.getMap("meta");
    const applyLanguage = () => {
      const l = meta.get("language");
      if (l === "python" || l === "javascript") setLanguageState(l);
    };
    applyLanguage();
    meta.observe(applyLanguage);

    return () => {
      meta.unobserve(applyLanguage);
      provider.awareness.off("change", onAwareness);
      provider.awareness.off("change", onSanitize);
      provider.off("status", onStatus);
      provider.destroy();
      setAwareness(null);
    };
  }, [code, doc]);

  // Room event socket: member counts and finished-trace broadcasts.
  // Reconnects with a flat 2s backoff; the relay provider above reconnects itself.
  useEffect(() => {
    let ws: WebSocket | null = null;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const onMessage = (ev: MessageEvent) => {
      let msg: { type: string; members?: number; last_trace_id?: string | null; trace_id?: string };
      try {
        msg = JSON.parse(ev.data);
      } catch {
        return;
      }
      if (msg.type === "hello") {
        setMemberCount(msg.members ?? 0);
        if (msg.last_trace_id) void loadTrace(msg.last_trace_id);
      } else if (msg.type === "member_joined" || msg.type === "member_left") {
        setMemberCount(msg.members ?? 0);
      } else if (msg.type === "trace" && msg.trace_id) {
        void loadTrace(msg.trace_id);
      }
    };

    const connect = () => {
      if (stopped) return;
      ws = new WebSocket(`${wsBase()}/rooms/${code}/events`);
      ws.onopen = () => setEventsConnected(true);
      ws.onmessage = onMessage;
      ws.onerror = () => ws?.close();
      ws.onclose = () => {
        setEventsConnected(false);
        if (!stopped) timer = setTimeout(connect, 2000);
      };
    };

    // Check the room first so a bad code shows "not found" instead of a
    // forever-reconnecting socket. Invalid codes open nothing at all.
    if (!ROOM_CODE_RE.test(code)) return;
    fetchRoom(code)
      .then(() => connect())
      .catch(() => setRoomMissing(true));

    return () => {
      stopped = true;
      clearTimeout(timer);
      ws?.close();
    };
  }, [code, loadTrace]);

  const setLanguage = useCallback(
    (l: Language) => {
      doc.getMap("meta").set("language", l);
    },
    [doc],
  );

  const run = useCallback(async () => {
    const source = doc.getText("code").toString();
    if (!source.trim()) {
      setRunError("Write or paste some code first, then run it.");
      return;
    }
    setRunState("running");
    setRunError(null);
    try {
      const { res, body } = await fetchJson(`${API_BASE}/execute`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        // Markers past the (possibly shrunk) source would 422 the run.
        body: JSON.stringify({
          source,
          language,
          room_id: code,
          markers: markers.filter(
            (line) => line <= source.split("\n").length,
          ),
        }),
      });
      if (!res.ok) {
        setRunError(body?.error?.message ?? "The run failed. Try again.");
        return;
      }
      seenTraceIds.current.add(body.trace_id);
      // POST /execute already returns the full trace; no second fetch.
      setTrace(body.trace as FullTrace);
      setTraceId(body.trace_id as string);
    } catch (err) {
      setRunError(
        err instanceof Error
          ? err.message
          : "Could not reach the API. Check your connection and try again.",
      );
    } finally {
      setRunState("idle");
    }
  }, [code, doc, language, markers]);

  const connected = yConnected && eventsConnected;

  return {
    doc,
    awareness,
    yConnected,
    eventsConnected,
    connected,
    members,
    memberCount,
    language,
    setLanguage,
    roomMissing,
    markers,
    onToggleMarker,
    run,
    runState,
    runError,
    trace,
    traceId,
  };
}
