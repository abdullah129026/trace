"use client";

import { use, useEffect, useState } from "react";
import Link from "next/link";
import { Button } from "@astryxdesign/core/Button";
import { TraceVisualizer } from "../../../components/TraceVisualizer";
import type { FullTrace } from "../../../lib/trace";
import {
  TRACE_ID_RE,
  fetchTrace,
  playbackLink,
} from "../../../lib/room";

/** Playback mode: a finished trace, step for step, without joining the
 *  live room. Read only by construction: no editor, no Run button, no
 *  room socket. An unknown or expired id gets the standard not-found
 *  state instead of a blank page. */
export default function PlaybackPage({
  params,
}: {
  params: Promise<{ traceId: string }>;
}) {
  const { traceId } = use(params);
  const valid = TRACE_ID_RE.test(traceId);
  const [trace, setTrace] = useState<FullTrace | null>(null);
  const [missing, setMissing] = useState(false);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    document.title = "Trace · Playback";
  }, []);

  useEffect(() => {
    if (!valid) return;
    let live = true;
    fetchTrace(traceId)
      .then((t) => {
        if (live) setTrace(t);
      })
      .catch((err: unknown) => {
        if (!live) return;
        // The backend's standard error shape names a missing trace.
        if (err instanceof Error && err.message.includes("no trace with id")) {
          setMissing(true);
        } else {
          setFailed(true);
        }
      });
    return () => {
      live = false;
    };
  }, [traceId, valid, attempt]);

  const copyPlaybackLink = async () => {
    try {
      await navigator.clipboard.writeText(playbackLink(traceId));
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // Clipboard unavailable; the URL itself is visible to copy by hand.
    }
  };

  if (!valid) {
    return (
      <main className="mx-auto max-w-xl px-6 py-24 text-center">
        <p className="font-mono text-sm text-ink-faint">playback link</p>
        <h1 className="mt-2 text-2xl font-semibold tracking-tight">
          That link does not look right
        </h1>
        <p className="mt-3 text-ink-soft">
          Playback links end in a 32-character trace id, like the one the
          room shares after a run.
        </p>
        <Link href="/" className="mt-6 inline-block text-accent underline underline-offset-4">
          Back to the entrance
        </Link>
      </main>
    );
  }

  if (missing) {
    return (
      <main className="mx-auto max-w-xl px-6 py-24 text-center">
        <p className="font-mono text-sm text-ink-faint">{traceId}</p>
        <h1 className="mt-2 text-2xl font-semibold tracking-tight">
          No trace with this id
        </h1>
        <p className="mt-3 text-ink-soft">
          It may have expired when the server restarted. Run the code again
          in its room to get a fresh playback link.
        </p>
        <Link href="/" className="mt-6 inline-block text-accent underline underline-offset-4">
          Back to the entrance
        </Link>
      </main>
    );
  }

  if (failed) {
    return (
      <main className="mx-auto max-w-xl px-6 py-24 text-center">
        <p className="font-mono text-sm text-ink-faint">playback link</p>
        <h1 className="mt-2 text-2xl font-semibold tracking-tight">
          Could not load the trace
        </h1>
        <p className="mt-3 text-ink-soft">
          The backend did not answer. It may still be waking up.
        </p>
        <div className="mt-6">
          <Button
            label="Try again"
            variant="primary"
            onClick={() => {
              setFailed(false);
              setAttempt((a) => a + 1);
            }}
          />
        </div>
      </main>
    );
  }

  if (!trace) {
    return (
      <main className="mx-auto max-w-xl px-6 py-24 text-center">
        <p className="text-sm text-ink-faint">Loading the trace…</p>
      </main>
    );
  }

  return (
    <div className="flex min-h-screen flex-col">
      <header className="border-b border-line">
        <div className="mx-auto flex max-w-6xl items-center gap-4 px-6 py-3">
          <Link href="/" className="text-lg font-semibold tracking-tight">
            Trace
          </Link>
          <span className="text-xs text-ink-faint">Playback · read only</span>
          <div className="ml-auto">
            <Button
              label={copied ? "Link copied" : "Copy playback link"}
              size="sm"
              variant="secondary"
              tooltip="Copy this playback link"
              onClick={copyPlaybackLink}
            />
          </div>
        </div>
      </header>

      <main className="mx-auto w-full max-w-6xl px-6 py-6">
        <TraceVisualizer trace={trace} traceId={traceId} />
      </main>
    </div>
  );
}
