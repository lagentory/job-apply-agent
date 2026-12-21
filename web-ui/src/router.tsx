import {
  createRootRoute,
  createRoute,
  createRouter,
  redirect,
} from "@tanstack/react-router";
import { Shell } from "./components/Shell";
import { ApplicationPage, ApplicationsPage } from "./pages/Applications";
import { MatchesPage } from "./pages/Matches";
import { NotFound } from "./pages/NotFound";
import { ProfileResumePage } from "./pages/ProfileResume";
import { ProfileTargetsPage } from "./pages/ProfileTargets";
import { ProfileAnswersPage } from "./pages/ProfileAnswers";
import { SettingsPage } from "./pages/Settings";
import { QuestionsPage } from "./pages/Questions";
import { ReportsPage } from "./pages/Reports";
import { ReviewPage, ReviewsPage } from "./pages/Reviews";
import { RunsPage } from "./pages/Runs";
import { TodayPage } from "./pages/Today";

const str = (v: unknown, d = "") => (typeof v === "string" ? v : d);

const root = createRootRoute({ component: Shell, notFoundComponent: NotFound });

const routes = [
  createRoute({ getParentRoute: () => root, path: "/", component: TodayPage }),
  createRoute({
    getParentRoute: () => root,
    path: "/matches",
    validateSearch: (s: Record<string, unknown>) => ({
      status: ["NEEDS_REVIEW", "MATCHED", "SKIPPED"].includes(str(s.status))
        ? str(s.status)
        : "NEEDS_REVIEW",
      sort: str(s.sort) === "newest" ? "newest" : "score",
    }),
    component: MatchesPage,
  }),
  createRoute({
    getParentRoute: () => root,
    path: "/reviews",
    validateSearch: (s: Record<string, unknown>) => ({
      status: str(s.status, "pending"),
    }),
    component: ReviewsPage,
  }),
  createRoute({
    getParentRoute: () => root,
    path: "/reviews/$id",
    component: ReviewPage,
  }),
  createRoute({
    getParentRoute: () => root,
    path: "/questions",
    component: QuestionsPage,
  }),
  createRoute({
    getParentRoute: () => root,
    path: "/applications",
    validateSearch: (s: Record<string, unknown>) => ({
      status: str(s.status),
      q: str(s.q),
      every: s.every === true || s.every === "1",
    }),
    component: ApplicationsPage,
  }),
  createRoute({
    getParentRoute: () => root,
    path: "/applications/$id",
    component: ApplicationPage,
  }),
  createRoute({
    getParentRoute: () => root,
    path: "/runs",
    validateSearch: (s: Record<string, unknown>) => ({ kind: str(s.kind) }),
    component: RunsPage,
  }),
  createRoute({
    getParentRoute: () => root,
    path: "/reports",
    validateSearch: (s: Record<string, unknown>) => ({
      day: str(s.day),
      span: [7, 14, 30].includes(Number(s.span)) ? Number(s.span) : 14,
    }),
    component: ReportsPage,
  }),
  createRoute({
    getParentRoute: () => root,
    path: "/profile",
    beforeLoad: () => {
      throw redirect({ to: "/profile/targets" });
    },
  }),
  createRoute({
    getParentRoute: () => root,
    path: "/profile/targets",
    component: ProfileTargetsPage,
  }),
  createRoute({
    getParentRoute: () => root,
    path: "/profile/resume",
    component: ProfileResumePage,
  }),
  createRoute({
    getParentRoute: () => root,
    path: "/profile/answers",
    component: ProfileAnswersPage,
  }),
  createRoute({
    getParentRoute: () => root,
    path: "/settings",
    component: SettingsPage,
  }),
  createRoute({
    getParentRoute: () => root,
    path: "/settings/$page",
    component: SettingsPage,
  }),
];

export const router = createRouter({
  routeTree: root.addChildren(routes),
  basepath: "/app",
  defaultPreload: "intent",
  scrollRestoration: true,
  // The main column scrolls (not the window) on desktop: each new page starts at its top.
  scrollToTopSelectors: ["#scroller"],
});

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
