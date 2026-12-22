import { useQuery } from "@tanstack/react-query";
import { useRouterState } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { SubTabs } from "@/components/extra";
import { Card, PageHeader } from "@/components/ui";
import { get } from "@/lib/api";
import type { Profile } from "@/lib/types";

const TABS = [
  { to: "/profile/targets", label: "Job targets" },
  { to: "/profile/resume", label: "Resume" },
  { to: "/profile/answers", label: "Answers" },
];

export function useProfile() {
  return useQuery({
    queryKey: ["profile"],
    queryFn: () => get<Profile>("/profile"),
  });
}

export function ProfileFrame({
  children,
  sub,
  toolbar,
}: {
  children: ReactNode;
  sub: ReactNode;
  toolbar?: ReactNode;
}) {
  const path = useRouterState({ select: (s) => s.location.pathname });
  const q = useProfile();
  return (
    <>
      <PageHeader title="Profile" sub={sub}>
        <SubTabs
          tabs={TABS}
          active={
            TABS.find((t) => path.startsWith(t.to))?.to ?? "/profile/targets"
          }
        />
        {toolbar}
      </PageHeader>
      {children}
      {q.data?.error && (
        <Card className="mt-4 text-[13.5px]">
          <b className="font-medium">This page's settings can't be read</b>
          <div className="mt-1 text-muted">{q.data.error}</div>
        </Card>
      )}
    </>
  );
}
