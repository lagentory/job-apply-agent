import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { post } from "./lib/api";
import { MotionProvider } from "./lib/motion";
import { router } from "./router";
import "./styles.css";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { staleTime: 5_000, refetchOnWindowFocus: true, retry: 1 },
  },
});

// Tell the app your time zone; it's kept only when none is set yet (Settings → General → Time zone, or TZ in .env).
try {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  if (zone) void post("/time-zone", { time_zone: zone }).catch(() => undefined);
} catch {
  /* an old browser without time zones: Settings still works */
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <MotionProvider>
        <RouterProvider router={router} />
      </MotionProvider>
    </QueryClientProvider>
  </StrictMode>,
);
