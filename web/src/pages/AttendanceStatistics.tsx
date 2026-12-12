// Attendance statistics (webapi/raids_api.py, raid_attendance.statistics):
// the guild's Regular promotions at a glance, then attendance worked out on
// the fly over the raids picked in a table of every raid night (any tag:
// main, alt, other, untagged), filtered by tag, raid and dates, with the
// threshold and options set here. Same rules as the Attendance page (one
// evening counts once, boss kills, excusals); nothing is stored and no
// WarcraftLogs requests are made.
import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowLeft, BarChart3, Check, Download, Minus, RotateCcw, Search, TriangleAlert } from "lucide-react";
import { PromotionWidget } from "../components/PromotionWidget";
import { ApiError, api, type AttendanceCategory, type AttendanceRaid, type AttendanceRaids, type AttendanceState, type AttendanceStatistics, type RaidKind, type RaidStatus } from "../lib/api";
import { useLive } from "../lib/live";
import { Avatar } from "../components/Audit";
import { Badge, Button, EmptyState, SectionHeader, Segmented, Skeleton, StatTile, Toggle, cx } from "../components/ui";

type People = "tracked" | "everyone";
type Sort = "attendance" | "name" | "streak";
type Member = AttendanceStatistics["members"][number];
type Night = AttendanceStatistics["nights"][number];

interface Query {
  night_ids: number[];
  min_attended: string;
  min_kills: string;
  per_evening: boolean;
  count_excused: boolean;
  people: People;
}

const KIND_LABEL: Record<RaidKind, string> = { untagged: "Untagged", main: "Main", alt: "Alt", other: "Other" };
const STATUS_LABEL: Record<RaidStatus, string> = { open: "Running", processed: "Finished", closed: "Closed" };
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

interface Filter {
  kind: "all" | RaidKind;
  zone: string;
  since: string;
  until: string;
}

function matches(r: AttendanceRaid, f: Filter) {
  return (f.kind === "all" || r.kind === f.kind) && (!f.zone || String(r.zone_id) === f.zone)
    && (!f.since || r.raid_date >= f.since) && (!f.until || r.raid_date <= f.until);
}

/** The main nights of the last `window` dates with a finished main raid: the rule's raids. */
function ruleRaids(raids: AttendanceRaid[], window: number): number[] {
  const mains = raids.filter((r) => r.kind === "main" && r.status === "processed");
  const dates = [...new Set(mains.map((r) => r.raid_date))].sort().reverse().slice(0, window || undefined);
  return mains.filter((r) => dates.includes(r.raid_date)).map((r) => r.id);
}

function startTime(iso: string | null) {
  return iso ? new Date(iso).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }) : null;
}

/** Every raid night, filtered, with a tick box each: the raids to count. */
function RaidTable({ raids, picked, onChange, window }: { raids: AttendanceRaid[]; picked: number[]; onChange: (ids: number[]) => void; window: number }) {
  const [filter, setFilter] = useState<Filter>({ kind: "all", zone: "", since: "", until: "" });
  const zones = useMemo(() => {
    const found = new Map<string, string>();
    for (const r of raids) if (r.zone_id) found.set(String(r.zone_id), r.zone_name ?? `Raid ${r.zone_id}`);
    return [...found].sort((a, b) => a[1].localeCompare(b[1]));
  }, [raids]);
  const shown = useMemo(() => raids.filter((r) => matches(r, filter)), [raids, filter]);
  const chosen = useMemo(() => new Set(picked), [picked]);
  const allShown = shown.length > 0 && shown.every((r) => chosen.has(r.id));
  const counts = useMemo(() => {
    const c: Partial<Record<RaidKind, number>> = {};
    for (const r of raids) c[r.kind] = (c[r.kind] ?? 0) + 1;
    return c;
  }, [raids]);
  const set = (change: Partial<Filter>) => setFilter((f) => ({ ...f, ...change }));
  const toggle = (id: number) => onChange(chosen.has(id) ? picked.filter((i) => i !== id) : [...picked, id]);
  const toggleShown = () =>
    onChange(allShown ? picked.filter((i) => !shown.some((r) => r.id === i)) : [...new Set([...picked, ...shown.map((r) => r.id)])]);

  return (
    <section className="card">
      <header className="space-y-2.5 border-b border-line px-4 py-3 md:px-5">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <span className="label">Raids</span>
          <span className="text-2xs text-faint">
            {picked.length} of {raids.length} picked
          </span>
          <div className="ml-auto flex flex-wrap gap-1.5">
            <Button size="sm" onClick={() => onChange(ruleRaids(raids, window))} title="The main raids the Regular rule counts">
              Last {window} main raids
            </Button>
            <Button size="sm" onClick={() => onChange(shown.map((r) => r.id))} disabled={shown.length === 0}>
              Only the shown ones
            </Button>
            <Button size="sm" variant="ghost" onClick={() => onChange([])} disabled={picked.length === 0}>
              Clear
            </Button>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <Segmented
            label="Tag"
            value={filter.kind}
            options={[["all", `All ${raids.length}`], ["main", `Main ${counts.main ?? 0}`], ["alt", `Alt ${counts.alt ?? 0}`],
              ["other", `Other ${counts.other ?? 0}`], ["untagged", `Untagged ${counts.untagged ?? 0}`]] as const}
            onChange={(kind) => set({ kind })}
          />
          <select className="input h-8 max-w-[14rem] py-0 text-xs" value={filter.zone} onChange={(e) => set({ zone: e.target.value })} aria-label="Raid">
            <option value="">Every raid</option>
            {zones.map(([id, name]) => (
              <option key={id} value={id}>
                {name}
              </option>
            ))}
          </select>
          <label className="flex items-center gap-2 text-xs text-muted">
            From
            <input type="date" className="input h-8 text-xs" value={filter.since} onChange={(e) => set({ since: e.target.value })} />
          </label>
          <label className="flex items-center gap-2 text-xs text-muted">
            to
            <input type="date" className="input h-8 text-xs" value={filter.until} onChange={(e) => set({ until: e.target.value })} />
          </label>
        </div>
      </header>
      {raids.length === 0 ? (
        <p className="px-4 py-6 text-center text-faint md:px-5">No raid nights yet.</p>
      ) : (
        <div className="max-h-[26rem] overflow-auto">
          <table className="w-full min-w-[44rem] text-sm">
            <thead className="sticky top-0 z-10 bg-surface">
              <tr className="border-b border-line text-2xs text-faint">
                <th className="w-10 px-4 py-2 text-left md:px-5">
                  <input type="checkbox" className="h-4 w-4 accent-gold" checked={allShown} onChange={toggleShown} aria-label="Pick every raid shown" disabled={shown.length === 0} />
                </th>
                <th className="px-2 py-2 text-left font-medium">Date</th>
                <th className="px-2 py-2 text-left font-medium">Tag</th>
                <th className="px-2 py-2 text-left font-medium">Raid</th>
                <th className="px-2 py-2 text-right font-medium" title="The raid size played, from the raid's sizes on WarcraftLogs">Size</th>
                <th className="px-2 py-2 text-right font-medium" title="Players in at least one boss kill">Players</th>
                <th className="px-2 py-2 text-right font-medium">Bosses</th>
                <th className="px-2 py-2 text-left font-medium">Logs</th>
                <th className="px-4 py-2 text-left font-medium md:px-5">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {shown.map((r) => (
                <tr key={r.id} className={cx("cursor-pointer hover:bg-raised/30", chosen.has(r.id) && "bg-gold/5")} onClick={() => toggle(r.id)}>
                  <td className="px-4 py-1.5 md:px-5" onClick={(e) => e.stopPropagation()}>
                    <input type="checkbox" className="h-4 w-4 accent-gold" checked={chosen.has(r.id)} onChange={() => toggle(r.id)} aria-label={`Count ${r.label}`} />
                  </td>
                  <td className="whitespace-nowrap px-2 py-1.5">
                    <span className="font-medium">{new Date(`${r.raid_date}T12:00:00`).toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric" })}</span>
                    {startTime(r.start) && <span className="ml-1.5 text-2xs text-faint">{startTime(r.start)}</span>}
                  </td>
                  <td className="px-2 py-1.5">
                    <Badge tone={KIND_TONE[r.kind]}>{KIND_LABEL[r.kind]}</Badge>
                  </td>
                  <td className="max-w-[14rem] px-2 py-1.5">
                    <Link to={`/raids/${r.id}`} className="block truncate hover:text-gold" onClick={(e) => e.stopPropagation()} title={r.label}>
                      {r.zone_name ?? "Unknown raid"}
                    </Link>
                    {r.name && <div className="truncate text-2xs text-faint">{r.name}</div>}
                  </td>
                  <td className="px-2 py-1.5 text-right tabular-nums">{r.size ?? <span className="text-faint">—</span>}</td>
                  <td className="px-2 py-1.5 text-right tabular-nums" title={`${r.players} in the logs' boss fights`}>{r.players_in_kills}</td>
                  <td className="px-2 py-1.5 text-right tabular-nums">
                    {r.bosses_total ? (
                      <span className={r.bosses_killed >= r.bosses_total ? "text-ok" : ""}>
                        {r.bosses_killed}/{r.bosses_total}
                      </span>
                    ) : (
                      <span className="text-faint">—</span>
                    )}
                  </td>
                  <td className="max-w-[10rem] truncate px-2 py-1.5 text-xs text-muted" title={r.loggers.join(", ")}>
                    {r.logs} · {r.loggers.join(", ") || "unknown"}
                  </td>
                  <td className="px-4 py-1.5 text-xs text-muted md:px-5">{STATUS_LABEL[r.status]}</td>
                </tr>
              ))}
              {shown.length === 0 && (
                <tr>
                  <td colSpan={9} className="px-4 py-6 text-center text-faint md:px-5">No raid matches these filters.</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export default function AttendanceStatisticsPage() {
  const [raids, setRaids] = useState<AttendanceRaids | null>(null);
  const [query, setQuery] = useState<Query | null>(null);
  const [data, setData] = useState<AttendanceStatistics | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [sort, setSort] = useState<Sort>("attendance");
  const [search, setSearch] = useState("");
  const [tick, setTick] = useState(0);
  const seq = useRef(0);

  const defaults = (r: AttendanceRaids): Query => ({
    night_ids: ruleRaids(r.raids, r.window),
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
    if (query.night_ids.length === 0) {
      setData(null);
      setError("Tick the raids to count in the list above, or pick them with the buttons.");
      return;
    }
    const mine = ++seq.current;
    setLoading(true);
    const timer = window.setTimeout(() => {
      api
        .post<AttendanceStatistics>("/api/attendance/statistics", {
          ...query,
          raids: "picked",
          min_attended: query.min_attended || null,
          min_kills: query.min_kills || null,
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
        description="Who can become Regular by the guild's rule, and attendance worked out on the fly over any raids you tick: main, alt, other, one raid, or a range of dates. The same rules as the Attendance page; nothing here changes it."
        actions={
          <>
            {raids && (
              <Button icon={<RotateCcw className="h-3.5 w-3.5" />} onClick={() => setQuery(defaults(raids))} title="The last main raids and the threshold of the Regular rule">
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
          <PromotionWidget />

          <RaidTable raids={raids.raids} picked={query.night_ids} onChange={(night_ids) => set({ night_ids })} window={raids.window} />

          <section className="card flex flex-wrap items-center gap-x-5 gap-y-2 px-4 py-3 text-xs md:px-5">
            <span className="label">Counting</span>
            <NumberField label="Needed" value={query.min_attended} onChange={(v) => set({ min_attended: v })} />
            <NumberField label="Boss kills to count" value={query.min_kills} onChange={(v) => set({ min_kills: v })} min={1} max={50} />
            <label className="inline-flex items-center gap-2" title="Raids of the same tag on one evening (Onyxia, then two Hyjal groups) count as one raid.">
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
