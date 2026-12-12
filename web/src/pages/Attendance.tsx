// Attendance (webapi/raids_api.py, raid_attendance.py): who attended the
// main raids that count, who can become Regular and who should be looked
// at. Click a cell to excuse someone for one raid; leave someone out for a
// while (a holiday) and take them back later, which excuses what they
// missed. Computed from stored raid nights: no WarcraftLogs requests.
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { BarChart3, CalendarCheck, Check, Minus, Pause, Play, Send, ShieldCheck, TriangleAlert } from "lucide-react";
import { ApiError, api, type AttendanceCategory, type AttendanceOverview, type AttendanceState } from "../lib/api";
import { useLive } from "../lib/live";
import { Avatar } from "../components/Audit";
import { SettingsLink } from "../components/SettingsLink";
import { useToast } from "../components/Toast";
import { Badge, Button, Dialog, EmptyState, SectionHeader, Segmented, Skeleton, StatTile, cx } from "../components/ui";

type Member = AttendanceOverview["members"][number];
type Night = AttendanceOverview["nights"][number];

const CATEGORY: Record<AttendanceCategory, { label: string; tone: "ok" | "crimson" | "gold" | "warn" | "neutral" | "info" }> = {
  promote: { label: "Can become Regular", tone: "ok" },
  demote: { label: "Below the threshold", tone: "crimson" },
  watch_promote: { label: "Regular after one more", tone: "gold" },
  watch_demote: { label: "Below after one more miss", tone: "warn" },
  regular: { label: "Regular", tone: "neutral" },
  fresh: { label: "Fresh", tone: "neutral" },
};
const ATTENTION: AttendanceCategory[] = ["promote", "demote", "watch_promote", "watch_demote"];

function message(e: unknown, fallback: string) {
  return e instanceof ApiError ? e.message : fallback;
}

function shortDay(raidDate: string) {
  return new Date(`${raidDate}T12:00:00`).toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

function Cell({ state, onClick, label }: { state: AttendanceState; onClick: () => void; label: string }) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={label}
      aria-label={label}
      className={cx(
        "mx-auto flex h-7 w-7 items-center justify-center rounded-md border text-xs font-semibold transition",
        state === "present" && "cursor-default border-ok/30 bg-ok/15 text-ok",
        state === "excused" && "border-info/40 bg-info/15 text-info hover:bg-info/25",
        state === "absent" && "border-line text-faint hover:border-gold/50 hover:text-gold",
      )}
    >
      {state === "present" ? <Check className="h-3.5 w-3.5" /> : state === "excused" ? "E" : <Minus className="h-3.5 w-3.5" />}
    </button>
  );
}

export default function AttendancePage() {
  const toast = useToast();
  const [data, setData] = useState<AttendanceOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<"attention" | "all">("attention");
  const [excusing, setExcusing] = useState<{ member: Member; night: Night } | null>(null);
  const [unexcusing, setUnexcusing] = useState<{ member: Member; night: Night } | null>(null);
  const [leaving, setLeaving] = useState(false);
  const [memberId, setMemberId] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api
      .get<AttendanceOverview>("/api/attendance")
      .then((r) => {
        setData(r);
        setError(null);
      })
      .catch((e) => setError(message(e, "Couldn't load attendance")));
  }, []);
  useEffect(load, [load]);
  const { subscribe } = useLive();
  useEffect(() => subscribe((e) => (e.type === "raids.changed" || e.type === "roster.changed") && load()), [subscribe, load]);

  const counts = useMemo(() => {
    const c: Partial<Record<AttendanceCategory, number>> = {};
    for (const m of data?.members ?? []) c[m.category] = (c[m.category] ?? 0) + 1;
    return c;
  }, [data]);
  const rows = useMemo(
    () => (data?.members ?? []).filter((m) => filter === "all" || ATTENTION.includes(m.category)),
    [data, filter],
  );

  const run = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true);
    try {
      await fn();
      toast("ok", done);
      load();
      return true;
    } catch (e) {
      toast("error", message(e, "That didn't work"));
      return false;
    } finally {
      setBusy(false);
    }
  };

  const openExcuse = (member: Member, night: Night, state: AttendanceState) => {
    setReason("");
    if (state === "absent") setExcusing({ member, night });
    else if (state === "excused") setUnexcusing({ member, night });
  };

  const tracked = useMemo(
    () => [...(data?.members ?? [])].sort((a, b) => a.name.localeCompare(b.name)),
    [data],
  );

  return (
    <>
      <SectionHeader
        eyebrow="Members"
        title="Attendance"
        description={
          data
            ? `Evenings with a main raid where someone was in at least ${data.min_kills} boss kill${data.min_kills === 1 ? "" : "s"} of one of them; main raids of the same evening count once. ${data.min_attended} of the last ${data.window} are needed for Regular. Role changes are up to you.`
            : "Who attended the main raids that count."
        }
        actions={
          data && (
            <>
              <Link to="/attendance/statistics" className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-line bg-raised/60 px-3.5 text-[13px] font-medium transition hover:border-faint hover:bg-raised">
                <BarChart3 className="h-4 w-4" /> Statistics
              </Link>
              <SettingsLink to="/settings?group=attendance#ATTENDANCE_WINDOW" className="text-xs text-gold hover:underline">
                Rules
              </SettingsLink>
              {data.channel && (
                <Button icon={<Send className="h-3.5 w-3.5" />} onClick={() => run(() => api.post("/api/attendance/post"), "Posted in Discord.")} disabled={busy}>
                  Post in Discord
                </Button>
              )}
            </>
          )
        }
      />
      {error ? (
        <div className="card">
          <EmptyState icon={<CalendarCheck className="h-6 w-6" />} title="Attendance isn't available">{error}</EmptyState>
        </div>
      ) : !data ? (
        <Skeleton className="h-96" />
      ) : (
        <div className="space-y-5">
          {!data.roles_set && (
            <div className="card px-4 py-3 text-xs text-crimson md:px-5">
              The Fresh and Regular roles aren't both set, so nobody is tracked.{" "}
              <SettingsLink to="/settings?group=attendance#REGULAR_ROLE_ID" className="text-gold hover:underline">Set them</SettingsLink>
            </div>
          )}
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 sm:gap-3">
            <StatTile value={counts.promote ?? 0} label="Can become Regular" tone={counts.promote ? "ok" : undefined} />
            <StatTile value={counts.demote ?? 0} label="Below the threshold" tone={counts.demote ? "crimson" : undefined} />
            <StatTile value={(counts.watch_promote ?? 0) + (counts.watch_demote ?? 0)} label="Decided by the next raid" tone={(counts.watch_promote ?? 0) + (counts.watch_demote ?? 0) ? "gold" : undefined} />
            <StatTile value={data.excluded.length} label="Left out" />
          </div>

          {data.nights.length === 0 ? (
            <div className="card">
              <EmptyState icon={<ShieldCheck className="h-6 w-6" />} title="No main raids yet">
                Tag a raid night <span className="text-fg">Main raid</span> and finish it, in the raid-log channel or on the{" "}
                <Link to="/raids" className="text-gold hover:underline">Raids page</Link>. It counts from then on.
              </EmptyState>
            </div>
          ) : (
            <section className="card">
              <header className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3 md:px-5">
                <Segmented
                  label="Show"
                  value={filter}
                  options={[["attention", `To look at (${ATTENTION.reduce((n, c) => n + (counts[c] ?? 0), 0)})`], ["all", `Everyone (${data.members.length})`]] as const}
                  onChange={setFilter}
                />
                <span className="w-full text-2xs text-faint sm:ml-auto sm:w-auto">
                  Click <Minus className="inline h-3 w-3" /> to excuse someone for a raid, <span className="text-info">E</span> to take it back.
                </span>
              </header>
              {rows.length === 0 ? (
                <p className="px-4 py-6 text-center text-faint md:px-5">Nobody needs a look right now.</p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[36rem] text-sm">
                    <thead>
                      <tr className="border-b border-line text-2xs text-faint">
                        <th className="sticky left-0 z-10 bg-surface px-4 py-2 text-left font-medium md:px-5">Member</th>
                        {data.nights.map((n) => (
                          <th key={n.id} className="px-1 py-2 text-center font-medium">
                            <Link to={`/raids/${n.id}`} className="hover:text-gold" title={`${n.label}: ${n.players} players`}>
                              {shortDay(n.raid_date)}
                            </Link>
                          </th>
                        ))}
                        <th className="px-3 py-2 text-right font-medium">Raids</th>
                        <th className="px-4 py-2 text-left font-medium md:px-5">Status</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-line">
                      {rows.map((m) => (
                        <tr key={m.id} className="hover:bg-raised/30">
                          <td className="sticky left-0 z-10 bg-surface px-4 py-1.5 md:px-5">
                            <div className="flex min-w-0 items-center gap-2">
                              <Avatar url={m.avatar_url} name={m.name} />
                              <div className="min-w-0">
                                <div className="flex items-center gap-1.5">
                                  <span className="max-w-[10rem] truncate font-medium">{m.name}</span>
                                  {!m.linked && (
                                    <span title="No character linked: matched by nickname. Link one with /character or on the Roster page.">
                                      <TriangleAlert className="h-3.5 w-3.5 text-warn" aria-label="not linked" />
                                    </span>
                                  )}
                                </div>
                                <div className="max-w-[12rem] truncate text-2xs text-faint">{m.characters.join(", ") || "no character"}</div>
                              </div>
                            </div>
                          </td>
                          {m.nights.map((state, i) => (
                            <td key={data.nights[i].id} className="px-1 py-1.5 text-center">
                              <Cell
                                state={state}
                                label={`${m.name}, ${data.nights[i].label}: ${state === "present" ? "attended" : state === "excused" ? "excused (click to take back)" : "absent (click to excuse)"}`}
                                onClick={() => openExcuse(m, data.nights[i], state)}
                              />
                            </td>
                          ))}
                          <td className="px-3 py-1.5 text-right tabular-nums">
                            <span className={m.attended >= data.min_attended ? "text-ok" : "text-muted"}>{m.attended}</span>
                            <span className="text-faint">/{data.nights.length}</span>
                          </td>
                          <td className="px-4 py-1.5 md:px-5">
                            <Badge tone={CATEGORY[m.category].tone}>{CATEGORY[m.category].label}</Badge>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          )}

          <section className="card">
            <header className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3 md:px-5">
              <span className="label">Left out for now</span>
              <Badge>{data.excluded.length}</Badge>
              <Button variant="ghost" className="ml-auto" icon={<Pause className="h-3.5 w-3.5" />} onClick={() => { setMemberId(""); setReason(""); setLeaving(true); }}>
                Leave someone out
              </Button>
              <p className="w-full text-2xs text-faint">For a holiday or a break. Taking them back excuses every main raid they missed meanwhile.</p>
            </header>
            {data.excluded.length === 0 ? (
              <p className="px-4 py-3 text-faint md:px-5">Nobody.</p>
            ) : (
              <ul className="divide-y divide-line">
                {data.excluded.map((m) => (
                  <li key={m.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2 md:px-5">
                    <Avatar url={m.avatar_url} name={m.name} />
                    <span className="font-medium">{m.name}</span>
                    <span className="min-w-0 flex-1 truncate text-2xs text-faint">
                      {m.reason || "No reason given"}
                      {m.since && ` · since ${new Date(m.since).toLocaleDateString(undefined, { day: "numeric", month: "short" })}`}
                      {m.by && ` · by ${m.by}`}
                    </span>
                    <Button icon={<Play className="h-3.5 w-3.5" />} disabled={busy} onClick={() => run(() => api.del(`/api/attendance/exclusions/${m.id}`), `${m.name} counts again.`)}>
                      Take back
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </section>

          {data.unmatched.length > 0 && (
            <section className="card">
              <header className="border-b border-line px-4 py-3 md:px-5">
                <span className="label">In the raids, not linked to a member</span>
                <p className="mt-1 text-2xs text-faint">
                  Their attendance isn't counted for anyone. Link the character to its player with /character in Discord or on the{" "}
                  <Link to="/roster" className="text-gold hover:underline">Roster page</Link>.
                </p>
              </header>
              <ul className="flex flex-wrap gap-1.5 px-4 py-3 md:px-5">
                {data.unmatched.map((u) => (
                  <li key={u.name} className="rounded-md border border-line px-2 py-0.5 text-xs">
                    {u.name} <span className="text-faint">{u.raids}×</span>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
      )}

      <Dialog
        open={excusing !== null}
        onClose={() => setExcusing(null)}
        busy={busy}
        title={excusing ? `Excuse ${excusing.member.name}?` : ""}
        actions={
          <>
            <Button variant="ghost" onClick={() => setExcusing(null)} disabled={busy}>Cancel</Button>
            <Button
              variant="primary"
              loading={busy}
              onClick={async () => {
                if (!excusing) return;
                const ok = await run(
                  () => api.post("/api/attendance/excusals", { night_id: excusing.night.id, member_id: excusing.member.id, reason }),
                  `${excusing.member.name} is excused.`,
                );
                if (ok) setExcusing(null);
              }}
            >
              Excuse
            </Button>
          </>
        }
      >
        <p className="mb-3 text-muted">{excusing?.night.label} counts as attended for them.</p>
        <label className="block">
          <span className="label">Reason (optional, only moderators see it)</span>
          <input className="input mt-1.5 w-full" value={reason} maxLength={200} onChange={(e) => setReason(e.target.value)} placeholder="Asked in advance" autoFocus />
        </label>
      </Dialog>

      <Dialog
        open={unexcusing !== null}
        onClose={() => setUnexcusing(null)}
        busy={busy}
        title="Take the excusal back?"
        actions={
          <>
            <Button variant="ghost" onClick={() => setUnexcusing(null)} disabled={busy}>Cancel</Button>
            <Button
              variant="danger"
              loading={busy}
              onClick={async () => {
                if (!unexcusing) return;
                const ok = await run(() => api.del(`/api/attendance/excusals/${unexcusing.night.id}/${unexcusing.member.id}`), "Excusal taken back.");
                if (ok) setUnexcusing(null);
              }}
            >
              Take back
            </Button>
          </>
        }
      >
        <p className="text-muted">{unexcusing?.member.name} will count as absent for {unexcusing?.night.label}.</p>
      </Dialog>

      <Dialog
        open={leaving}
        onClose={() => setLeaving(false)}
        busy={busy}
        title="Leave someone out of attendance"
        actions={
          <>
            <Button variant="ghost" onClick={() => setLeaving(false)} disabled={busy}>Cancel</Button>
            <Button
              variant="primary"
              loading={busy}
              disabled={!memberId}
              onClick={async () => {
                const ok = await run(() => api.post("/api/attendance/exclusions", { member_id: memberId, reason }), "Left out until you take them back.");
                if (ok) setLeaving(false);
              }}
            >
              Leave out
            </Button>
          </>
        }
      >
        <label className="block">
          <span className="label">Member</span>
          <select className="input mt-1.5 w-full" value={memberId} onChange={(e) => setMemberId(e.target.value)} autoFocus>
            <option value="">Pick a member…</option>
            {tracked.map((m) => (
              <option key={m.id} value={m.id}>
                {m.name}
              </option>
            ))}
          </select>
        </label>
        <label className="mt-3 block">
          <span className="label">Reason (optional, only moderators see it)</span>
          <input className="input mt-1.5 w-full" value={reason} maxLength={200} onChange={(e) => setReason(e.target.value)} placeholder="Holiday until 5 January" />
        </label>
      </Dialog>
    </>
  );
}
