// Attendance statistics (webapi/raids_api.py, raid_attendance.statistics):
// attendance worked out again over the raids picked here: main raids, alt
// raids, both, or raids chosen from a list, the last few or between two
// dates, with the threshold and options set here. Same rules as the
// Attendance page (one evening counts once, boss kills, excusals); nothing
// is stored and no WarcraftLogs requests are made.
import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowLeft, BarChart3, Check, Download, Minus, RotateCcw, Search, TriangleAlert } from "lucide-react";
import { ApiError, api, type AttendanceCategory, type AttendanceRaids, type AttendanceState, type AttendanceStatistics, type RaidKind } from "../lib/api";
import { useLive } from "../lib/live";
import { Avatar } from "../components/Audit";
import { Badge, Button, EmptyState, SectionHeader, Segmented, Skeleton, StatTile, Toggle, cx } from "../components/ui";

type Raids = "main" | "alt" | "both" | "picked";
type People = "tracked" | "everyone";
type Sort = "attendance" | "name" | "streak";
type Member = AttendanceStatistics["members"][number];
type Night = AttendanceStatistics["nights"][number];

interface Query {
  raids: Raids;
  last: string;
  since: string;
  until: string;
  night_ids: number[];
  min_attended: string;
  min_kills: string;
  per_evening: boolean;
  count_excused: boolean;
  people: People;
}

const KIND_LABEL: Record<RaidKind, string> = { untagged: "Untagged", main: "Main", alt: "Alt", other: "Other" };
const KIND_TONE: Record<RaidKind, "gold" | "info" | "neutral" | "warn"> = { untagged: "warn", main: "gold", alt: "info", other: "neutral" };
const CATEGORY: Record<AttendanceCategory, { label: string; tone: "ok" | "crimson" | "gold" | "warn" | "neutral" }> = {
  promote: { label: "Can become Regular", tone: "ok" },
  demote: { label: "Below the threshold", tone: "crimson" },
  watch_promote: { label: "Regular after one more", tone: "gold" },
  watch_demote: { label: "Below after one more miss", tone: "warn" },
  regular: { label: "Regular", tone: "neutral" },
  fresh: { label: "Fresh", tone: "neutral" },
};
const GRID_LIMIT = 30; // more raids than this: no per-raid cells, only the totals

function message(e: unknown, fallback: string) {
  return e instanceof ApiError ? e.message : fallback;
}

function shortDay(raidDate: string) {
  return new Date(`${raidDate}T12:00:00`).toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

function NumberField({ label, value, onChange, placeholder, min = 0, max = 100 }: { label: string; value: string; onChange: (v: string) => void; placeholder?: string; min?: number; max?: number }) {
  return (
    <label className="flex items-center gap-2 text-xs text-muted">
      {label}
      <input
        type="number"
        inputMode="numeric"
        min={min}
        max={max}
        className="input h-8 w-16 text-xs tabular-nums"
        value={value}
        placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)}
      />
    </label>
  );
}

/** Members who attended each raid (present or excused), one bar per raid. */
function Turnout({ nights, members }: { nights: Night[]; members: number }) {
  const [hover, setHover] = useState<number | null>(null);
  const top = Math.max(1, members, ...nights.map((n) => n.present + n.excused));
  const every = Math.max(1, Math.ceil(nights.length / 12)); // date labels that fit
  return (
    <div className="relative">
      <div className="flex h-40 items-end gap-[2px] border-b border-line" role="img" aria-label="Members who attended each raid">
        {nights.map((n, i) => {
          const attended = n.present + n.excused;
          return (
            <div
              key={n.id}
              className="group relative flex h-full min-w-0 flex-1 items-end justify-center"
              onMouseEnter={() => setHover(i)}
              onMouseLeave={() => setHover(null)}
            >
              <div
                className={cx("w-full max-w-10 rounded-t bg-gold/70 transition", hover === i && "bg-gold")}
                style={{ height: `${(attended / top) * 100}%`, minHeight: attended ? 2 : 0 }}
              />
            </div>
          );
        })}
      </div>
      <div className="mt-1 flex gap-[2px] text-2xs text-faint">
        {nights.map((n, i) => (
          <div key={n.id} className="min-w-0 flex-1 truncate text-center">
            {i % every === 0 ? shortDay(n.raid_date) : ""}
          </div>
        ))}
      </div>
      {hover !== null && (
        <div
          className="pointer-events-none absolute top-0 z-10 w-52 -translate-x-1/2 rounded-lg border border-line bg-raised px-3 py-2 text-xs shadow-lg"
          style={{ left: `clamp(6.5rem, ${((hover + 0.5) / nights.length) * 100}%, calc(100% - 6.5rem))` }}
        >
          <div className="font-medium">{nights[hover].label}</div>
          <div className="mt-1 text-muted">
            {nights[hover].present} attended{nights[hover].excused ? `, ${nights[hover].excused} excused` : ""} of {members} members
          </div>
          <div className="text-faint">{nights[hover].players} players in the boss kills</div>
        </div>
      )}
    </div>
  );
}

function Cell({ state, label }: { state: AttendanceState; label: string }) {
  return (
    <span
      title={label}
      aria-label={label}
      className={cx(
        "mx-auto flex h-6 w-6 items-center justify-center rounded border text-2xs font-semibold",
        state === "present" && "border-ok/30 bg-ok/15 text-ok",
        state === "excused" && "border-info/40 bg-info/15 text-info",
        state === "absent" && "border-line text-faint",
      )}
    >
      {state === "present" ? <Check className="h-3 w-3" /> : state === "excused" ? "E" : <Minus className="h-3 w-3" />}
    </span>
  );
}

function csv(data: AttendanceStatistics): string {
  const quote = (v: string | number | null) => {
    const text = v === null ? "" : String(v);
    return /[",\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
  };
  const head = ["Member", "Characters", "Attended", "Present", "Excused", "Raids", "Percent", "Streak", "Last attended", "Status",
    ...data.nights.map((n) => `${n.raid_date} ${n.zone_name ?? ""}`.trim())];
  const lines = data.members.map((m) => [
    m.name, m.characters.join(" / "), m.attended, m.present, m.excused, data.nights.length, m.percent, m.streak, m.last_attended,
    m.category ? CATEGORY[m.category].label : m.meets ? "Meets the threshold" : "Below the threshold",
    ...m.nights,
  ]);
  return [head, ...lines].map((row) => row.map(quote).join(",")).join("\n");
}

export default function AttendanceStatisticsPage() {
  const [raids, setRaids] = useState<AttendanceRaids | null>(null);
  const [query, setQuery] = useState<Query | null>(null);
  const [data, setData] = useState<AttendanceStatistics | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [pickKind, setPickKind] = useState<"all" | RaidKind>("all");
  const [sort, setSort] = useState<Sort>("attendance");
  const [search, setSearch] = useState("");
  const [tick, setTick] = useState(0);
  const seq = useRef(0);

  const defaults = (r: AttendanceRaids): Query => ({
    raids: "main",
    last: r.window ? String(r.window) : "",
    since: "",
    until: "",
    night_ids: [],
    min_attended: String(r.min_attended),
    min_kills: String(r.min_kills),
    per_evening: true,
    count_excused: true,
    people: "tracked",
  });

  useEffect(() => {
    api
      .get<AttendanceRaids>("/api/attendance/raids")
      .then((r) => {
        setRaids(r);
        setQuery((q) => q ?? defaults(r));
      })
      .catch((e) => setLoadError(message(e, "Couldn't load the raids")));
  }, [tick]);
  const { subscribe } = useLive();
  useEffect(() => subscribe((e) => (e.type === "raids.changed" || e.type === "roster.changed") && setTick((t) => t + 1)), [subscribe]);

  // Work it out again shortly after each change; only the newest answer counts.
  useEffect(() => {
    if (!query) return;
    if (query.raids === "picked" && query.night_ids.length === 0) {
      setData(null);
      setError("Tick the raids to count in the list.");
      return;
    }
    const mine = ++seq.current;
    setLoading(true);
    const timer = window.setTimeout(() => {
      api
        .post<AttendanceStatistics>("/api/attendance/statistics", {
          ...query,
          last: query.last || null,
          min_attended: query.min_attended || null,
          min_kills: query.min_kills || null,
          night_ids: query.raids === "picked" ? query.night_ids : undefined,
        })
        .then((r) => {
          if (mine !== seq.current) return;
          setData(r);
          setError(null);
        })
        .catch((e) => mine === seq.current && setError(message(e, "Couldn't work out the attendance")))
        .finally(() => mine === seq.current && setLoading(false));
    }, 300);
    return () => window.clearTimeout(timer);
  }, [query, tick]);

  const set = (change: Partial<Query>) => setQuery((q) => (q ? { ...q, ...change } : q));
  const pickRaids = (raidsMode: Raids) => {
    // Picking starts from the raids counted now.
    if (raidsMode === "picked" && query && query.raids !== "picked" && query.night_ids.length === 0 && data) {
      set({ raids: raidsMode, night_ids: data.nights.flatMap((n) => n.night_ids) });
    } else {
      set({ raids: raidsMode });
    }
  };
  const toggleNight = (id: number) =>
    setQuery((q) => q && { ...q, night_ids: q.night_ids.includes(id) ? q.night_ids.filter((n) => n !== id) : [...q.night_ids, id] });

  const shownRaids = useMemo(() => (raids?.raids ?? []).filter((r) => pickKind === "all" || r.kind === pickKind), [raids, pickKind]);
  const rows = useMemo(() => {
    const needle = search.trim().toLowerCase();
    const found = (data?.members ?? []).filter(
      (m) => !needle || m.name.toLowerCase().includes(needle) || m.characters.some((c) => c.toLowerCase().includes(needle)),
    );
    const byName = (a: Member, b: Member) => a.name.localeCompare(b.name);
    return [...found].sort(
      sort === "name" ? byName : sort === "streak" ? (a, b) => b.streak - a.streak || byName(a, b) : (a, b) => b.attended - a.attended || byName(a, b),
    );
  }, [data, search, sort]);

  const download = () => {
    if (!data) return;
    const blob = new Blob([csv(data)], { type: "text/csv;charset=utf-8" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `attendance-${new Date().toISOString().slice(0, 10)}.csv`;
    link.click();
    URL.revokeObjectURL(link.href);
  };

  const grid = data !== null && data.nights.length <= GRID_LIMIT;

  return (
    <>
      <Link to="/attendance" className="mb-3 inline-flex items-center gap-1 text-xs text-muted hover:text-fg">
        <ArrowLeft className="h-3.5 w-3.5" /> Attendance
      </Link>
      <SectionHeader
        eyebrow="Members"
        title="Attendance statistics"
        description="Work attendance out again over the raids you pick: main raids, alt raids, both, or raids from the list. The same rules as the Attendance page; nothing here changes it."
        actions={
          <>
            {raids && (
              <Button icon={<RotateCcw className="h-3.5 w-3.5" />} onClick={() => setQuery(defaults(raids))}>
                Back to the rules
              </Button>
            )}
            <Button icon={<Download className="h-3.5 w-3.5" />} onClick={download} disabled={!data || data.members.length === 0}>
              Export CSV
            </Button>
          </>
        }
      />

      {loadError ? (
        <div className="card">
          <EmptyState icon={<BarChart3 className="h-6 w-6" />} title="Attendance isn't available">{loadError}</EmptyState>
        </div>
      ) : !query || !raids ? (
        <Skeleton className="h-96" />
      ) : (
        <div className="space-y-5">
          <section className="card">
            <div className="space-y-3 px-4 py-3.5 md:px-5">
              <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
                <Segmented
                  label="Raids to count"
                  value={query.raids}
                  options={[["main", "Main raids"], ["alt", "Alt raids"], ["both", "Main + alt"], ["picked", "Pick raids"]] as const}
                  onChange={pickRaids}
                />
                {query.raids !== "picked" && (
                  <>
                    <NumberField label="Last" value={query.last} onChange={(v) => set({ last: v })} placeholder="all" min={1} />
                    <label className="flex items-center gap-2 text-xs text-muted">
                      From
                      <input type="date" className="input h-8 text-xs" value={query.since} onChange={(e) => set({ since: e.target.value })} />
                    </label>
                    <label className="flex items-center gap-2 text-xs text-muted">
                      to
                      <input type="date" className="input h-8 text-xs" value={query.until} onChange={(e) => set({ until: e.target.value })} />
                    </label>
                  </>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-xs">
                <NumberField label="Needed" value={query.min_attended} onChange={(v) => set({ min_attended: v })} />
                <NumberField label="Boss kills to count" value={query.min_kills} onChange={(v) => set({ min_kills: v })} min={1} max={50} />
                <label className="inline-flex items-center gap-2" title="Raids of the same kind on one evening (Onyxia, then two Hyjal groups) count as one raid.">
                  <Toggle checked={query.per_evening} onChange={(v) => set({ per_evening: v })} label="One evening counts once" />
                  One evening counts once
                </label>
                <label className="inline-flex items-center gap-2">
                  <Toggle checked={query.count_excused} onChange={(v) => set({ count_excused: v })} label="Excusals count as attended" />
                  Excusals count as attended
                </label>
                <Segmented
                  label="Who"
                  value={query.people}
                  options={[["tracked", "Fresh and Regular"], ["everyone", "Everyone with a character"]] as const}
                  onChange={(v) => set({ people: v })}
                />
              </div>
            </div>

            {query.raids === "picked" && (
              <div className="border-t border-line">
                <div className="flex flex-wrap items-center gap-2 px-4 py-2.5 md:px-5">
                  <Segmented
                    label="Raids in the list"
                    value={pickKind}
                    options={[["all", "All"], ["main", "Main"], ["alt", "Alt"], ["other", "Other"]] as const}
                    onChange={setPickKind}
                  />
                  <span className="text-2xs text-faint">{query.night_ids.length} picked</span>
                  <Button size="sm" className="ml-auto" onClick={() => set({ night_ids: [...new Set([...query.night_ids, ...shownRaids.map((r) => r.id)])] })}>
                    Pick all shown
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => set({ night_ids: [] })}>
                    Clear
                  </Button>
                </div>
                {raids.raids.length === 0 ? (
                  <p className="px-4 pb-3 text-faint md:px-5">No finished raids yet.</p>
                ) : (
                  <ul className="max-h-72 divide-y divide-line overflow-y-auto border-t border-line">
                    {shownRaids.map((r) => (
                      <li key={r.id}>
                        <label className="flex cursor-pointer items-center gap-3 px-4 py-1.5 hover:bg-raised/30 md:px-5">
                          <input type="checkbox" className="h-4 w-4 accent-gold" checked={query.night_ids.includes(r.id)} onChange={() => toggleNight(r.id)} />
                          <span className="min-w-0 flex-1 truncate">{r.label}</span>
                          <Badge tone={KIND_TONE[r.kind]}>{KIND_LABEL[r.kind]}</Badge>
                          <span className="w-20 text-right text-2xs tabular-nums text-faint">{r.players} players</span>
                        </label>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
          </section>

          {error ? (
            <div className="card px-4 py-3 text-warn md:px-5">{error}</div>
          ) : !data ? (
            <Skeleton className="h-64" />
          ) : data.nights.length === 0 ? (
            <div className="card">
              <EmptyState icon={<BarChart3 className="h-6 w-6" />} title="No finished raids here">
                No raid like this was finished in that period. Raids count once they're finished on the{" "}
                <Link to="/raids" className="text-gold hover:underline">Raid nights page</Link> or in Discord.
              </EmptyState>
            </div>
          ) : (
            <div className={cx("space-y-5 transition-opacity", loading && "opacity-60")}>
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-5 sm:gap-3 [&>*:last-child]:col-span-2 sm:[&>*:last-child]:col-span-1">
                <StatTile value={data.summary.raids} label={data.summary.raids === 1 ? "Raid counted" : "Raids counted"} />
                <StatTile value={data.summary.members} label="Members" />
                <StatTile value={`${data.summary.meets}`} label={`With ${data.min_attended} or more`} tone={data.summary.meets ? "ok" : undefined} />
                <StatTile value={`${data.summary.average_percent}%`} label="Average attendance" />
                <StatTile value={data.summary.average_players} label="Players per raid" />
              </div>

              <section className="card px-4 py-3.5 md:px-5">
                <div className="label mb-3">Members attending per raid</div>
                <Turnout nights={data.nights} members={data.summary.members} />
              </section>

              <section className="card">
                <header className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3 md:px-5">
                  <Segmented
                    label="Sort"
                    value={sort}
                    options={[["attendance", "Most attended"], ["streak", "Longest streak"], ["name", "Name"]] as const}
                    onChange={setSort}
                  />
                  <label className="relative ml-auto w-full sm:w-56">
                    <Search className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-faint" />
                    <input className="input h-9 w-full pl-8 text-xs" placeholder="Member or character" value={search} onChange={(e) => setSearch(e.target.value)} aria-label="Find a member" />
                  </label>
                  {!grid && <p className="w-full text-2xs text-faint">More than {GRID_LIMIT} raids: the export has every raid per member.</p>}
                </header>
                {rows.length === 0 ? (
                  <p className="px-4 py-6 text-center text-faint md:px-5">Nobody matches.</p>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full min-w-[40rem] text-sm">
                      <thead>
                        <tr className="border-b border-line text-2xs text-faint">
                          <th className="sticky left-0 z-10 bg-surface px-4 py-2 text-left font-medium md:px-5">Member</th>
                          {grid &&
                            data.nights.map((n) => (
                              <th key={n.id} className="px-0.5 py-2 text-center font-medium">
                                <Link to={`/raids/${n.id}`} className="hover:text-gold" title={n.label}>
                                  {shortDay(n.raid_date)}
                                </Link>
                              </th>
                            ))}
                          <th className="px-3 py-2 text-right font-medium">Raids</th>
                          <th className="px-3 py-2 text-left font-medium">Share</th>
                          <th className="px-3 py-2 text-right font-medium" title="Raids attended in a row, up to the newest">Streak</th>
                          <th className="px-3 py-2 text-left font-medium">Last seen</th>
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
                                      <span title="No character linked: matched by nickname.">
                                        <TriangleAlert className="h-3.5 w-3.5 text-warn" aria-label="not linked" />
                                      </span>
                                    )}
                                  </div>
                                  <div className="max-w-[12rem] truncate text-2xs text-faint">{m.characters.join(", ") || "no character"}</div>
                                </div>
                              </div>
                            </td>
                            {grid &&
                              m.nights.map((state, i) => (
                                <td key={data.nights[i].id} className="px-0.5 py-1.5 text-center">
                                  <Cell state={state} label={`${m.name}, ${data.nights[i].label}: ${state}`} />
                                </td>
                              ))}
                            <td className="px-3 py-1.5 text-right tabular-nums">
                              <span className={m.meets ? "text-ok" : "text-muted"}>{m.attended}</span>
                              <span className="text-faint">/{data.nights.length}</span>
                            </td>
                            <td className="px-3 py-1.5">
                              <div className="flex items-center gap-2">
                                <div className="h-1.5 w-16 overflow-hidden rounded-full bg-raised">
                                  <div className="h-full rounded-full bg-gold/80" style={{ width: `${m.percent}%` }} />
                                </div>
                                <span className="w-9 text-right text-xs tabular-nums text-muted">{m.percent}%</span>
                              </div>
                            </td>
                            <td className="px-3 py-1.5 text-right tabular-nums text-muted">{m.streak}</td>
                            <td className="px-3 py-1.5 text-xs text-muted">{m.last_attended ? shortDay(m.last_attended) : "—"}</td>
                            <td className="px-4 py-1.5 md:px-5">
                              {m.category ? (
                                <Badge tone={CATEGORY[m.category].tone}>{CATEGORY[m.category].label}</Badge>
                              ) : (
                                <Badge tone={m.meets ? "ok" : "neutral"}>{m.meets ? "Meets the threshold" : "Below the threshold"}</Badge>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>

              {(data.excluded.length > 0 || data.unmatched.length > 0) && (
                <section className="card space-y-2 px-4 py-3 text-xs md:px-5">
                  {data.excluded.length > 0 && (
                    <p className="text-muted">
                      <span className="label mr-2">Left out for now</span>
                      {data.excluded.map((m) => m.name).join(", ")}
                    </p>
                  )}
                  {data.unmatched.length > 0 && (
                    <div>
                      <span className="label">In these raids, not linked to a member</span>
                      <ul className="mt-1.5 flex flex-wrap gap-1.5">
                        {data.unmatched.map((u) => (
                          <li key={u.name} className="rounded-md border border-line px-2 py-0.5">
                            {u.name} <span className="text-faint">{u.raids}×</span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </section>
              )}
            </div>
          )}
        </div>
      )}
    </>
  );
}
