"use client";

import { useEffect, useRef } from "react";
import { Compartment, EditorState } from "@codemirror/state";
import {
  EditorView,
  GutterMarker,
  gutter,
  highlightActiveLine,
  highlightActiveLineGutter,
  keymap,
  lineNumbers,
  placeholder,
} from "@codemirror/view";
import { defaultKeymap, history, historyKeymap } from "@codemirror/commands";
import {
  bracketMatching,
  defaultHighlightStyle,
  indentOnInput,
  syntaxHighlighting,
} from "@codemirror/language";
import { python } from "@codemirror/lang-python";
import { javascript } from "@codemirror/lang-javascript";
import { yCollab } from "y-codemirror.next";
import * as Y from "yjs";
import type { WebsocketProvider } from "y-websocket";
import type { Language } from "../lib/room";

/** Paper-and-ink CodeMirror theme: quiet chrome, emerald caret. */
const editorTheme = EditorView.theme({
  "&": {
    backgroundColor: "transparent",
    height: "100%",
  },
  ".cm-content": {
    fontFamily: "var(--font-jetbrains-mono), ui-monospace, monospace",
    fontSize: "13.5px",
    lineHeight: "1.7",
    caretColor: "var(--color-accent)",
    padding: "16px 0",
  },
  ".cm-line": {
    padding: "0 16px",
  },
  ".cm-activeLine": {
    backgroundColor: "var(--color-accent-soft)",
  },
  ".cm-markerGutter": {
    cursor: "pointer",
    minWidth: "18px",
    textAlign: "center",
  },
  ".cm-activeLineGutter": {
    backgroundColor: "transparent",
  },
  ".cm-gutters": {
    backgroundColor: "transparent",
    borderRight: "1px solid var(--color-line)",
    color: "var(--color-ink-faint)",
    fontFamily: "var(--font-jetbrains-mono), ui-monospace, monospace",
    fontSize: "12px",
  },
  ".cm-selectionBackground": {
    backgroundColor: "var(--color-accent-soft) !important",
  },
  "&.cm-focused": {
    outline: "none",
  },
  // Remote collaborator carets and selections (rendered by y-codemirror).
  ".cm-ySelectionCaret": {
    width: "2px",
    marginLeft: "-1px",
  },
  ".cm-ySelectionInfo": {
    fontFamily: "var(--font-family-body), sans-serif",
    fontSize: "11px",
    padding: "1px 6px",
    borderRadius: "4px",
    color: "#fff",
    opacity: "0.9",
  },
});

function languageExtension(language: Language) {
  return language === "python" ? python() : javascript();
}

/** The breakpoint dot shown in the marker gutter (item 8). */
class MarkerDot extends GutterMarker {
  toDOM() {
    const dot = document.createElement("span");
    dot.textContent = "●";
    dot.style.color = "var(--color-accent)";
    dot.style.fontSize = "10px";
    dot.title = "Breakpoint marker";
    return dot;
  }
}
const markerDot = new MarkerDot();

/** Clickable gutter left of the line numbers: click toggles a
 *  breakpoint marker on that line. Markers are the runner's own;
 *  they ride along on Run and tag the recorded steps. */
function markerGutter(markers: number[], onToggleMarker: (line: number) => void) {
  const marked = new Set(markers);
  return gutter({
    class: "cm-markerGutter",
    // Every line needs a clickable element, marked or not.
    renderEmptyElements: true,
    lineMarker: (view, line) =>
      marked.has(view.state.doc.lineAt(line.from).number) ? markerDot : null,
    initialSpacer: () => markerDot,
    domEventHandlers: {
      mousedown: (view, line) => {
        onToggleMarker(view.state.doc.lineAt(line.from).number);
        return true;
      },
    },
  });
}

interface Props {
  doc: Y.Doc;
  awareness: WebsocketProvider["awareness"] | null;
  language: Language;
  markers: number[];
  onToggleMarker: (line: number) => void;
}

/**
 * The shared editor. Text lives in the Yjs doc under the "code" key and
 * syncs through the relay; remote cursors render from awareness states.
 */
export function CollabEditor({ doc, awareness, language, markers, onToggleMarker }: Props) {
  const mountRef = useRef<HTMLDivElement>(null);
  const viewRef = useRef<EditorView | null>(null);
  const langCompartment = useRef(new Compartment());
  const markerCompartment = useRef(new Compartment());

  useEffect(() => {
    if (!mountRef.current || !awareness) return;
    const ytext = doc.getText("code");
    const view = new EditorView({
      state: EditorState.create({
        doc: ytext.toString(),
        extensions: [
          markerCompartment.current.of(markerGutter(markers, onToggleMarker)),
          lineNumbers(),
          highlightActiveLineGutter(),
          highlightActiveLine(),
          history(),
          keymap.of([...defaultKeymap, ...historyKeymap]),
          indentOnInput(),
          bracketMatching(),
          syntaxHighlighting(defaultHighlightStyle, { fallback: true }),
          langCompartment.current.of(languageExtension(language)),
          yCollab(ytext, awareness),
          editorTheme,
          EditorView.lineWrapping,
          placeholder(
            "Paste or write code here. Anyone with the room code edits with you, live.",
          ),
        ],
      }),
      parent: mountRef.current,
    });
    viewRef.current = view;
    return () => {
      view.destroy();
      viewRef.current = null;
    };
    // Mount once per doc+awareness; language switches reconfigure below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doc, awareness]);

  useEffect(() => {
    viewRef.current?.dispatch({
      effects: langCompartment.current.reconfigure(languageExtension(language)),
    });
  }, [language]);

  useEffect(() => {
    viewRef.current?.dispatch({
      effects: markerCompartment.current.reconfigure(
        markerGutter(markers, onToggleMarker),
      ),
    });
  }, [markers, onToggleMarker]);

  return <div ref={mountRef} className="h-full min-h-[420px] text-left" />;
}
