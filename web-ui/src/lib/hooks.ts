import { useMutation, useQuery, useQueryClient, type QueryKey } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { toast } from "sonner";
import { type Done, get, post } from "./api";
import type { Nav, Session } from "./types";
import { typing } from "./utils";

export function useSession() {
  return useQuery({ queryKey: ["session"], queryFn: () => get<Session>("/session"), staleTime: Infinity });
}

/** Sidebar counters and the agent's state: every 4 s while something runs, else every 20 s. */
export function useNav() {
  return useQuery({
    queryKey: ["nav"],
    queryFn: () => get<Nav>("/nav"),
    refetchInterval: (q) => (q.state.data?.running ? 4000 : 20000),
  });
}

/** The answer of an action as a toast (with Undo when given); returns the toast's id. */
export function showDone(d: Done, opts: { undo?: () => void } = {}): string | number {
  const fn = d.kind === "bad" ? toast.error : d.kind === "warn" ? toast.warning : toast.success;
  return fn(d.message, opts.undo ? { action: { label: "Undo", onClick: opts.undo }, duration: 8000 } : { duration: 5000 });
}

/** A POST to the API that shows its answer as a toast and refreshes the data it changed. */
export function useAction<V = void>(
  path: (v: V) => string,
  opts: { body?: (v: V) => unknown; refresh?: QueryKey[]; quiet?: boolean; onDone?: (d: Done, v: V) => void } = {},
) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: V) => post(path(v), opts.body?.(v)),
    onSuccess: (d, v) => {
      if (!opts.quiet || !d.ok) showDone(d);
      opts.onDone?.(d, v);
    },
    onError: (e: Error) => toast.error(e.message),
    onSettled: () => {
      for (const k of opts.refresh ?? []) qc.invalidateQueries({ queryKey: k });
      qc.invalidateQueries({ queryKey: ["nav"] });
    },
  });
}

/** Single-key shortcuts for a page (ignored while typing or with Ctrl/Alt/Meta). */
export function useKeys(map: Record<string, (e: KeyboardEvent) => void>, enabled = true) {
  const ref = useRef(map);
  ref.current = map;
  useEffect(() => {
    if (!enabled) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || typing(e)) return;
      const fn = ref.current[e.key] ?? ref.current[e.key.toLowerCase()];
      if (fn) {
        e.preventDefault();
        fn(e);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [enabled]);
}
