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
      {q.data?.error && (
        <Card className="mb-3 border-transparent bg-bad-soft text-bad">
          {q.data.error}
        </Card>
      )}
      {children}
    </>
  );
}
