// Regular promotions at a glance: who can become Regular and who is below
// the threshold by the guild's attendance rule (the last N main raids,
// from the Attendance settings), from the same overview as the Attendance
// page (GET /api/attendance). Shown on the Overview and Attendance
// statistics pages; hides itself where attendance isn't available.
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowDownRight, ArrowUpRight, TriangleAlert } from "lucide-react";
import { api, type AttendanceOverview } from "../lib/api";
import { useLive } from "../lib/live";
import { Avatar } from "./Audit";
import { Badge, Skeleton, cx } from "./ui";

type Member = AttendanceOverview["members"][number];

function Column({ title, tone, icon, members, total, empty }: {
  title: string;
  tone: "ok" | "crimson";
  icon: React.ReactNode;
  members: Member[];
  total: number;
  empty: string;
}) {
  return (
    <div className="min-w-0">
      <div className="mb-2 flex items-center gap-2">
        <span className={tone === "ok" ? "text-ok" : "text-crimson"}>{icon}</span>
        <span className="font-semibold">{title}</span>
        <Badge tone={members.length ? tone : "neutral"}>{members.length}</Badge>
      </div>
      {members.length === 0 ? (
        <p className="text-xs text-faint">{empty}</p>
      ) : (
        <ul className="space-y-1">
          {members.map((m) => (
            <li key={m.id} className="flex items-center gap-2">
              <Avatar url={m.avatar_url} name={m.name} />
              <span className="min-w-0 flex-1 truncate">{m.name}</span>
              {!m.linked && (
                <span title="No character linked: matched by nickname.">
                  <TriangleAlert className="h-3.5 w-3.5 text-warn" aria-label="not linked" />
                </span>
              )}
              <span className="text-xs tabular-nums text-muted">
                {m.attended}/{total}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function PromotionWidget({ className }: { className?: string }) {
  const [data, setData] = useState<AttendanceOverview | null>(null);
  const [failed, setFailed] = useState(false);
  const load = useCallback(() => {
    api
      .get<AttendanceOverview>("/api/attendance")
      .then((r) => {
        setData(r);
        setFailed(false);
      })
      .catch(() => setFailed(true));
  }, []);
  useEffect(load, [load]);
  const { subscribe } = useLive();
  useEffect(() => subscribe((e) => (e.type === "raids.changed" || e.type === "roster.changed") && load()), [subscribe, load]);

  if (failed) return null;
  if (!data) return <Skeleton className={cx("h-40", className)} />;
  const of = (c: Member["category"]) => data.members.filter((m) => m.category === c);
  const watching = of("watch_promote").length + of("watch_demote").length;
  return (
    <section className={cx("card", className)}>
      <header className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-line px-4 py-3 md:px-5">
        <span className="label">Regular promotions</span>
        <span className="text-2xs text-faint">
          {data.min_attended} of the last {data.window} main raids
          {data.nights.length < data.window && ` (${data.nights.length} so far)`}
        </span>
        <Link to="/attendance" className="ml-auto text-xs text-gold hover:underline">
          Attendance
        </Link>
      </header>
      {data.nights.length === 0 ? (
        <p className="px-4 py-4 text-faint md:px-5">No finished main raids yet.</p>
      ) : (
        <>
          <div className="grid gap-5 px-4 py-3.5 sm:grid-cols-2 md:px-5">
            <Column
              title="Can become Regular"
              tone="ok"
              icon={<ArrowUpRight className="h-4 w-4" />}
              members={of("promote")}
              total={data.nights.length}
              empty="Nobody right now."
            />
            <Column
              title="Below the threshold"
              tone="crimson"
              icon={<ArrowDownRight className="h-4 w-4" />}
              members={of("demote")}
              total={data.nights.length}
              empty="Every Regular attends enough."
            />
          </div>
          {watching > 0 && (
            <p className="border-t border-line px-4 py-2 text-2xs text-faint md:px-5">
              {watching} more decided by the next main raid (
              {of("watch_promote").length} could become Regular, {of("watch_demote").length} could drop below).
            </p>
          )}
        </>
      )}
    </section>
  );
}
