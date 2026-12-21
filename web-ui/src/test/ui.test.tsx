import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { InlineConfirm, Segmented } from "@/components/ui";
import { post } from "@/lib/api";
import { THEMES, themeFor } from "@/lib/prefs";
import { local, scoreTone, typing } from "@/lib/utils";

afterEach(() => vi.restoreAllMocks());

describe("InlineConfirm: risky actions without a browser pop-up", () => {
  it("asks in place, and only Yes runs the action", () => {
    const confirmSpy = vi.spyOn(window, "confirm");
    const go = vi.fn();
    render(
      <InlineConfirm
        label="Send approved now"
        question="Send 3 applications?"
        yes="Yes, send"
        onConfirm={go}
      />,
    );
    fireEvent.click(screen.getByText("Send approved now"));
    expect(screen.getByText("Send 3 applications?")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Cancel"));
    expect(go).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Send approved now"));
    fireEvent.click(screen.getByText("Yes, send"));
    expect(go).toHaveBeenCalledTimes(1);
    expect(confirmSpy).not.toHaveBeenCalled();
  });

  it("stays a plain disabled button when disabled", () => {
    render(
      <InlineConfirm
        label="Run daily now"
        question="Start?"
        yes="Yes"
        onConfirm={() => {}}
        disabled
      />,
    );
    expect(screen.getByText("Run daily now").closest("button")).toBeDisabled();
  });
});

describe("Segmented", () => {
  it("marks the chosen option and reports changes", () => {
    const change = vi.fn();
    render(
      <Segmented
        value="score"
        onChange={change}
        options={[
          { value: "score", label: "Best score" },
          { value: "newest", label: "Newest" },
        ]}
      />,
    );
    expect(screen.getByRole("tab", { name: "Best score" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    fireEvent.click(screen.getByRole("tab", { name: "Newest" }));
    expect(change).toHaveBeenCalledWith("newest");
  });
});

describe("themes", () => {
  it("each theme has a unique id and is applied as it is", () => {
    const ids = THEMES.map((t) => t.id);
    expect(new Set(ids).size).toBe(ids.length);
    expect(themeFor({ theme: "dracula", motion: "full" })).toBe("dracula");
  });
});

describe("api.post", () => {
  it("sends the CSRF token in a header and JSON body", async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push({ url, init });
        const body = url.endsWith("/session")
          ? { csrf: "tok" }
          : { ok: true, kind: "good", message: "done" };
        return new Response(JSON.stringify(body), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }),
    );
    const d = await post("/matches/1/label", { decision: "skip" });
    expect(d.message).toBe("done");
    const sent = calls.find((c) => c.url === "/api/matches/1/label")!;
    expect((sent.init!.headers as Record<string, string>)["X-CSRF-Token"]).toBe(
      "tok",
    );
    expect(sent.init!.body).toBe(JSON.stringify({ decision: "skip" }));
    vi.unstubAllGlobals();
  });
});

describe("utils", () => {
  it("formats stored UTC times and score tones", () => {
    expect(local("")).toBe("");
    expect(local("2026-12-11 22:33:32")).toMatch(/Dec/);
    expect(scoreTone(80)).toBe("good");
    expect(scoreTone(55)).toBe("warn");
    expect(scoreTone(10)).toBe("bad");
    expect(scoreTone(null)).toBe("muted");
  });

  it("shortcuts are ignored while typing", () => {
    const input = document.createElement("input");
    document.body.append(input);
    const e = new KeyboardEvent("keydown", { key: "s" });
    Object.defineProperty(e, "target", { value: input });
    expect(typing(e)).toBe(true);
    const w = new KeyboardEvent("keydown", { key: "s" });
    Object.defineProperty(w, "target", { value: window });
    expect(typing(w)).toBe(false);
  });
});
