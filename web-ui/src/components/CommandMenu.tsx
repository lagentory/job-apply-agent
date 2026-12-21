// Ctrl-K (or ⌘K): go to any page, start a run, switch the theme. An in-page dialog, not a browser pop-up.
import { useNavigate } from "@tanstack/react-router";
import { Command } from "cmdk";
import { AnimatePresence, motion } from "motion/react";
import { useEffect, useState } from "react";
import { useAction, useNav } from "@/lib/hooks";
import { fast } from "@/lib/motion";
import { setPrefs, THEMES } from "@/lib/prefs";
import { Kbd } from "./ui";

const PAGES = [
  ["/", "Today"],
  ["/matches", "Matches"],
  ["/reviews", "Review"],
  ["/questions", "Questions"],
  ["/applications", "Applications"],
  ["/runs", "Runs"],
  ["/reports", "Reports"],
  ["/profile/targets", "Job targets"],
  ["/profile/resume", "Resume and LinkedIn"],
  ["/profile/answers", "Saved answers"],
  ["/settings", "Settings"],
] as const;

export function CommandMenu() {
  const [open, setOpen] = useState(false);
  const [ask, setAsk] = useState<null | { label: string; run: () => void }>(
    null,
  );
  const navigate = useNavigate();
  const nav = useNav();
  const daily = useAction(() => "/run/daily", { refresh: [["today"]] });
  const send = useAction(() => "/run/submit", { refresh: [["today"]] });
  const pause = useAction(() => "/pause", { refresh: [["today"]] });
  const resume = useAction(() => "/resume", { refresh: [["today"]] });

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen((o) => !o);
        setAsk(null);
      }
      if (e.key === "Escape") setOpen(false);
    };
    const onOpen = () => setOpen(true);
    window.addEventListener("keydown", onKey);
    window.addEventListener("open-command", onOpen);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("open-command", onOpen);
    };
  }, []);

  const close = () => {
    setOpen(false);
    setAsk(null);
  };
  const go = (to: string) => {
    close();
    navigate({ to });
  };
  const running = !!nav.data?.running;
  const stopped = !!nav.data?.stopped;

  return (
    <AnimatePresence>
      {open && (
        <motion.div
          className="fixed inset-0 z-50 flex items-start justify-center bg-black/30 px-4 pt-[14vh]"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={fast}
          onMouseDown={(e) => e.target === e.currentTarget && close()}
        >
          <motion.div
            initial={{ opacity: 0, scale: 0.97, y: -6 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.98 }}
            transition={fast}
            className="w-full max-w-[560px] overflow-hidden rounded-card border border-border2 bg-surface shadow-2xl"
          >
            {ask ? (
              <div className="flex flex-col gap-3 p-4">
                <div>{ask.label}</div>
                <div className="flex gap-2">
                  <button
                    autoFocus
                    className="h-8 rounded-btn bg-[var(--btn-bg)] px-3 text-[13px] font-medium text-[var(--btn-fg)]"
                    onClick={() => {
                      ask.run();
                      close();
                    }}
                  >
                    Yes, start it
                  </button>
                  <button
                    className="h-8 rounded-btn px-3 text-[13px] text-text2 hover:bg-surface2"
                    onClick={() => setAsk(null)}
                  >
                    Cancel
                  </button>
                </div>
              </div>
            ) : (
              <Command label="Command menu" loop>
                <Command.Input
                  autoFocus
                  placeholder="Go to a page, start a run, change the theme…"
                  className="h-12 w-full border-b border-border bg-transparent px-4 text-[15px] outline-none placeholder:text-muted"
                />
                <Command.List className="max-h-[360px] overflow-y-auto p-2 [&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:pb-1 [&_[cmdk-group-heading]]:pt-2 [&_[cmdk-group-heading]]:text-[11.5px] [&_[cmdk-group-heading]]:text-muted">
                  <Command.Empty className="px-3 py-6 text-center text-muted">
                    Nothing found.
                  </Command.Empty>
                  <Command.Group heading="Go to">
                    {PAGES.map(([to, name]) => (
                      <Item key={to} onSelect={() => go(to)}>
                        {name}
                      </Item>
                    ))}
                  </Command.Group>
                  <Command.Group heading="Agent">
                    {!running && !stopped && (nav.data?.review ?? 0) >= 0 && (
                      <Item
                        onSelect={() =>
                          setAsk({
                            label:
                              "Send every application you approved? Each is sent only if the form still matches.",
                            run: () => send.mutate(),
                          })
                        }
                      >
                        Send approved now
                      </Item>
                    )}
                    {!running && !stopped && (
                      <Item
                        onSelect={() =>
                          setAsk({
                            label:
                              "Start the daily run now? It finds and matches jobs, sends what you approved and prepares new reviews.",
                            run: () => daily.mutate(),
                          })
                        }
                      >
                        Run daily now
                      </Item>
                    )}
                    {stopped ? (
                      <Item onSelect={() => (resume.mutate(), close())}>
                        Resume the agent
                      </Item>
                    ) : (
                      <Item onSelect={() => (pause.mutate(), close())}>
                        Pause the agent
                      </Item>
                    )}
                  </Command.Group>
                  <Command.Group heading="Appearance">
                    {THEMES.map((t) => (
                      <Item
                        key={t.id}
                        onSelect={() => (setPrefs({ theme: t.id }), close())}
                      >
                        Theme: {t.name}
                      </Item>
                    ))}
                  </Command.Group>
                </Command.List>
                <div className="flex gap-3 border-t border-border px-4 py-2 text-[11.5px] text-muted">
                  <span>
                    <Kbd>↑</Kbd> <Kbd>↓</Kbd> move
                  </span>
                  <span>
                    <Kbd>Enter</Kbd> choose
                  </span>
                  <span>
                    <Kbd>Esc</Kbd> close
                  </span>
                </div>
              </Command>
            )}
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}

function Item({
  children,
  onSelect,
}: {
  children: React.ReactNode;
  onSelect: () => void;
}) {
  return (
    <Command.Item
      onSelect={onSelect}
      className="flex cursor-pointer items-center gap-1 rounded-btn px-3 py-2 text-[14px] text-text2 data-[selected=true]:bg-surface2 data-[selected=true]:text-text"
    >
      {children}
    </Command.Item>
  );
}
