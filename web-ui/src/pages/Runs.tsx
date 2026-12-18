import { useQuery } from "@tanstack/react-query";
import { useNavigate, useSearch } from "@tanstack/react-router";
import { Empty, PageHeader, Pill, Select, SkeletonRows, Table, toneOf } from "@/components/ui";
import { get, qs } from "@/lib/api";
import { useSession } from "@/lib/hooks";
import type { Run } from "@/lib/types";
import { local, money } from "@/lib/utils";

export function RunsPage() {
  const { kind } = useSearch({ from: "/runs" });
  const navigate = useNavigate({ from: "/runs" });
  const q = useQuery({
    queryKey: ["runs", kind],
    queryFn: () => get<{ rows: Run[]; kinds: string[] }>(`/runs${qs({ kind })}`),
    placeholderData: (p) => p,
    refetchInterval: 20000,
  });
  const cls = useSession().data?.status_class ?? {};
  return (
    <>
      <PageHeader title="Runs" sub="Every run of the agent, newest first, with its cost. Model spend by module and model: jobagent usage.">
        <div>
          <Select value={kind} onChange={(e) => navigate({ search: { kind: e.target.value } })} className="h-8 text-[13px]" aria-label="Kind">
            <option value="">all kinds</option>
            {(q.data?.kinds ?? []).map((k) => (
              <option key={k}>{k}</option>
            ))}
          </Select>
        </div>
      </PageHeader>
      {!q.data ? (
        <SkeletonRows n={6} h="h-12" />
      ) : q.data.rows.length === 0 ? (
        <Empty>No runs yet.</Empty>
      ) : (
        <Table head={["Kind", "Status", "Started", "Ended", "Cost", "Summary"]}>
          {q.data.rows.map((r) => (
            <tr key={r.id}>
              <td className="font-medium">{r.kind}</td>
              <td>
                <Pill tone={toneOf(cls[r.status])}>{r.status}</Pill>
              </td>
              <td className="whitespace-nowrap text-muted">{local(r.started_at)}</td>
              <td className="whitespace-nowrap text-muted">{local(r.ended_at)}</td>
              <td className="num whitespace-nowrap">{money(r.cost_usd, 3)}</td>
              <td className="text-[13px] text-muted">{r.summary}</td>
            </tr>
          ))}
        </Table>
      )}
    </>
  );
}
