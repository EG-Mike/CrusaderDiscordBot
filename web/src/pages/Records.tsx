// Raid records (webapi/records_api.py, raid_records.py): what raid summaries
// keep across raids, per raid: fastest clear, first and fastest kill per
// boss, best parses per boss, raid statistics and buff uptimes. A wrong
// record (e.g. from a broken log) can be removed; the next summary then
// starts it again.
import { useCallback, useEffect, useMemo, useState } from "react";
import { Crown, ExternalLink, Timer, Trash2, Trophy } from "lucide-react";
import { ApiError, api, type RecordRaid, type RecordsOverview, type RecordStat } from "../lib/api";
import { useLive } from "../lib/live";
import { classColor } from "../lib/wow";
import { parseColor } from "../components/Parses";
import { SettingsLink } from "../components/SettingsLink";
import { useToast } from "../components/Toast";
import { Badge, Button, Dialog, EmptyState, SectionHeader, Skeleton, StatTile, Toggle, cx } from "../components/ui";

type Removal = { kind: "kill" | "clear" | "parse" | "stat" | "uptime"; key: string; sub?: string; label: string };

const SHOWN_PARSES = 5;

function message(e: unknown, fallback: string) {
  return e instanceof ApiError ? e.message : fallback;
}

function clock(ms: number | null) {
  if (ms == null) return "–";
  const total = Math.round(ms / 1000);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`;
}

function shortDate(date: string | null) {
  if (!date || !/^\d{4}-\d{2}-\d{2}/.test(date)) return date ?? "";
  const d = new Date(`${date.slice(0, 10)}T12:00:00`);
  const sameYear = d.getFullYear() === new Date().getFullYear();
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: sameYear ? undefined : "numeric" });
}

function statValue(s: RecordStat) {
  if (s.unit === "percent") return `${s.value.toFixed(1)}%`;
  return Math.round(s.value).toLocaleString();
}

function DateLink({ date, url }: { date: string | null; url: string | null }) {
  if (!date) return <span className="text-faint">–</span>;
  if (!url) return <span className="text-muted">{shortDate(date)}</span>;
  return (
    <a href={url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-muted hover:text-gold hover:underline" title="Open the log on WarcraftLogs">
      {shortDate(date)} <ExternalLink className="h-3 w-3" />
    </a>
  );
}

function RemoveButton({ show, onClick, label }: { show: boolean; onClick: () => void; label: string }) {
  if (!show) return null;
  return (
    <button type="button" onClick={onClick} aria-label={`Remove ${label}`} title={`Remove ${label}`}
      className="rounded p-1 text-faint transition hover:bg-crimson/10 hover:text-crimson">
      <Trash2 className="h-3.5 w-3.5" />
    </button>
  );
}

function Card({ title, description, children }: { title: string; description?: string; children: React.ReactNode }) {
  return (
    <section className="card min-w-0">
      <header className="border-b border-line px-4 py-3 md:px-5">
        <h3 className="text-sm font-semibold">{title}</h3>
        {description && <p className="text-2xs text-faint">{description}</p>}
      </header>
      {children}
    </section>
  );
}

function RaidRecords({ raid, data, editing, remove }: {
  raid: RecordRaid;
  data: RecordsOverview;
  editing: boolean;
  remove: (r: Removal) => void;
}) {
  const [open, setOpen] = useState<Record<number, boolean>>({});
  const nameColor = (name: string | null) => (name ? classColor(data.class_list, data.classes[name] ?? null) : undefined);
  const killed = raid.bosses.filter((b) => b.first_kill_date || b.fastest_ms != null).length;
  const parseCount = raid.parses.reduce((n, p) => n + p.rows.length, 0);

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <StatTile icon={<Timer className="h-3.5 w-3.5" />} label="Fastest clear" value={raid.clear ? clock(raid.clear.fastest_ms) : "–"} tone={raid.clear ? "gold" : undefined} />
        <StatTile label="Bosses killed" value={raid.bosses.length ? `${killed}/${raid.bosses.length}` : killed} />
        <StatTile label="Best parses kept" value={parseCount} />
        <StatTile label="Raid records" value={raid.stats.length} />
      </div>
      {raid.clear && (
        <p className="flex flex-wrap items-center gap-2 text-xs text-muted">
          Fastest full clear {clock(raid.clear.fastest_ms)} on <DateLink date={raid.clear.date} url={raid.clear.url} />
          <RemoveButton show={editing} label="the fastest clear" onClick={() => remove({ kind: "clear", key: raid.name, label: `the fastest clear of ${raid.name}` })} />
        </p>
      )}

      <div className="grid gap-4 xl:grid-cols-2">
        <Card title="Bosses" description="The first kill, and the fastest kill from pull to kill.">
          {raid.bosses.length === 0 ? (
            <p className="px-4 py-5 text-center text-xs text-faint md:px-5">The bosses of this raid aren't known yet.</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead className="text-left text-2xs uppercase tracking-wide text-faint">
                  <tr className="border-b border-line">
                    <th className="px-4 py-2 font-medium md:px-5">Boss</th>
                    <th className="px-2 py-2 font-medium">First kill</th>
                    <th className="px-2 py-2 font-medium">Fastest</th>
                    {editing && <th className="w-8" />}
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {raid.bosses.map((b) => (
                    <tr key={b.encounter_id}>
                      <td className="px-4 py-2 font-medium md:px-5">{b.name}</td>
                      <td className="whitespace-nowrap px-2 py-2"><DateLink date={b.first_kill_date} url={b.first_kill_url} /></td>
                      <td className="whitespace-nowrap px-2 py-2">
                        <span className="mr-2 font-semibold tabular-nums">{clock(b.fastest_ms)}</span>
                        {b.fastest_ms != null && <DateLink date={b.fastest_date} url={b.fastest_url} />}
                      </td>
                      {editing && (
                        <td className="pr-2">
                          {b.fastest_ms != null && (
                            <RemoveButton show label="the fastest kill" onClick={() => remove({ kind: "kill", key: String(b.encounter_id), label: `the fastest kill of ${b.name}` })} />
                          )}
                        </td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>

        <Card title="Raid records" description="The best night for each statistic in this raid's summaries.">
          {raid.stats.length === 0 ? (
            <p className="px-4 py-5 text-center text-xs text-faint md:px-5">No raid records yet.</p>
          ) : (
            <ul className="divide-y divide-line">
              {raid.stats.map((s) => (
                <li key={s.key} className="flex flex-wrap items-center gap-x-3 gap-y-0.5 px-4 py-2 text-xs md:px-5">
                  <span className="w-32 shrink-0 text-muted">{s.label}</span>
                  <span className="font-semibold tabular-nums">{statValue(s)}</span>
                  <span className="min-w-0 flex-1 truncate font-medium" style={{ color: nameColor(s.name) }}>
                    {s.name ?? <span className="font-normal text-faint" title="Set before the bot kept who set a record">–</span>}
                  </span>
                  <DateLink date={s.date} url={s.url} />
                  <RemoveButton show={editing} label="this record" onClick={() => remove({ kind: "stat", key: raid.name, sub: s.key, label: `the ${s.label.toLowerCase()} record of ${raid.name}` })} />
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>

      <Card title="Best parses" description="Each character's best parse per boss, from the raid summaries.">
        {raid.parses.length === 0 ? (
          <p className="px-4 py-5 text-center text-xs text-faint md:px-5">No parses kept yet.</p>
        ) : (
          <div className="grid gap-px bg-line sm:grid-cols-2 xl:grid-cols-3">
            {raid.parses.map((p) => {
              const all = open[p.encounter_id];
              const rows = all ? p.rows : p.rows.slice(0, SHOWN_PARSES);
              return (
                <div key={p.encounter_id} className="bg-surface px-4 py-3 md:px-5">
                  <div className="mb-1.5 flex items-center gap-2 text-xs font-semibold">
                    {p.name} <span className="text-2xs font-normal text-faint">{p.rows.length}</span>
                  </div>
                  <ol className="space-y-1">
                    {rows.map((r, i) => (
                      <li key={r.name} className="flex items-center gap-2 text-xs">
                        <span className="w-4 shrink-0 text-right text-2xs text-faint">{i === 0 ? <Crown className="h-3 w-3 text-gold" /> : i + 1}</span>
                        <span className={cx("w-8 shrink-0 text-right font-semibold tabular-nums", parseColor(r.percent))}>{Math.floor(r.percent)}</span>
                        <span className="min-w-0 flex-1 truncate" style={{ color: nameColor(r.name) }}>{r.name}</span>
                        {r.url ? (
                          <a href={r.url} target="_blank" rel="noreferrer" className="shrink-0 text-2xs text-faint hover:text-gold" title="Open the log on WarcraftLogs">{shortDate(r.date)}</a>
                        ) : (
                          <span className="shrink-0 text-2xs text-faint">{shortDate(r.date)}</span>
                        )}
                        <RemoveButton show={editing} label={`${r.name}'s parse`} onClick={() => remove({ kind: "parse", key: String(p.encounter_id), sub: r.name, label: `${r.name}'s best parse on ${p.name}` })} />
                      </li>
                    ))}
                  </ol>
                  {p.rows.length > SHOWN_PARSES && (
                    <button type="button" className="mt-1.5 text-2xs text-gold hover:underline" onClick={() => setOpen((o) => ({ ...o, [p.encounter_id]: !all }))}>
                      {all ? "Show fewer" : `Show all ${p.rows.length}`}
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </Card>

      {raid.uptimes.length > 0 && (
        <Card title="Buff and debuff uptime" description="The best uptime on boss fights.">
          <ul className="divide-y divide-line">
            {raid.uptimes.map((u) => (
              <li key={u.ability} className="flex items-center gap-3 px-4 py-2 text-xs md:px-5">
                <span className="min-w-0 flex-1 truncate">{u.ability}</span>
                <span className="font-semibold tabular-nums">{u.percent.toFixed(1)}%</span>
                <DateLink date={u.date} url={u.url} />
                <RemoveButton show={editing} label="this record" onClick={() => remove({ kind: "uptime", key: raid.name, sub: u.ability, label: `the ${u.ability} uptime record of ${raid.name}` })} />
              </li>
            ))}
          </ul>
        </Card>
      )}
    </div>
  );
}

export default function RecordsPage() {
  const toast = useToast();
  const [data, setData] = useState<RecordsOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [picked, setPicked] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [removing, setRemoving] = useState<Removal | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api
      .get<RecordsOverview>("/api/records")
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch((e) => setError(message(e, "Couldn't load the records")));
  }, []);
  useEffect(load, [load]);
  const { subscribe } = useLive();
  useEffect(() => subscribe((e) => (e.type === "records.changed" || e.type === "raid_summaries.changed") && load()), [subscribe, load]);

  const raid = useMemo(() => {
    if (!data?.raids.length) return null;
    return data.raids.find((r) => r.name === picked) ?? data.raids[0];
  }, [data, picked]);

  async function confirmRemove() {
    if (!removing) return;
    setBusy(true);
    try {
      await api.post("/api/records/remove", { kind: removing.kind, key: removing.key, sub: removing.sub });
      toast("ok", "Record removed. The next raid summary starts it again.");
      setRemoving(null);
      load();
    } catch (e) {
      toast("error", message(e, "Couldn't remove the record"));
    } finally {
      setBusy(false);
    }
  }

  const counted = data?.raids.filter((r) => r.counted) ?? [];
  const older = data?.raids.filter((r) => !r.counted) ?? [];

  return (
    <>
      <SectionHeader
        eyebrow="Raids"
        title="Records"
        description="The guild's best: fastest kills and clears, best parses and raid records, kept by the raid summaries."
        actions={
          data?.enabled && data.raids.length > 0 && (
            <label className="flex items-center gap-2 text-xs text-muted">
              <Toggle checked={editing} onChange={setEditing} label="Remove records" />
              Remove records
            </label>
          )
        }
      />
      {error ? (
        <div className="card">
          <EmptyState icon={<Trophy className="h-6 w-6" />} title="Records aren't available">{error}</EmptyState>
        </div>
      ) : !data ? (
        <Skeleton className="h-96" />
      ) : !data.enabled ? (
        <div className="card">
          <EmptyState icon={<Trophy className="h-6 w-6" />} title="Raid summaries are switched off">
            Records come from raid summaries. Switch them on in <SettingsLink to="/settings?group=features" className="text-gold hover:underline">Settings, Features</SettingsLink>.
          </EmptyState>
        </div>
      ) : !raid ? (
        <div className="card">
          <EmptyState icon={<Trophy className="h-6 w-6" />} title="No raids yet">
            Pick the raids that count in <SettingsLink to="/settings?group=raid_summary" className="text-gold hover:underline">Settings, Raid summaries</SettingsLink>; records start with their first summary.
          </EmptyState>
        </div>
      ) : (
        <>
          <nav className="mb-4 flex flex-wrap items-center gap-2" aria-label="Raids">
            {counted.map((r) => (
              <button key={r.name} type="button" onClick={() => setPicked(r.name)} aria-pressed={r === raid}
                className={cx("rounded-lg border px-3 py-1.5 text-xs font-medium transition",
                  r === raid ? "border-gold/50 bg-gold/10 text-gold" : "border-line bg-raised/40 hover:border-faint")}>
                {r.name}
              </button>
            ))}
            {older.length > 0 && (
              <label className="flex items-center gap-2 text-2xs text-faint">
                Older raids
                <select
                  value={raid.counted ? "" : raid.name}
                  onChange={(e) => e.target.value && setPicked(e.target.value)}
                  className="h-8 rounded-lg border border-line bg-raised/40 px-2 py-0 text-xs text-fg"
                >
                  <option value="">Pick one</option>
                  {older.map((r) => <option key={r.name} value={r.name}>{r.name}</option>)}
                </select>
              </label>
            )}
          </nav>
          {!raid.counted && (
            <p className="mb-3 text-2xs text-faint">
              <Badge tone="neutral">Older raid</Badge> Not one of the raids that count now; kept from earlier summaries.
            </p>
          )}
          <RaidRecords key={raid.name} raid={raid} data={data} editing={editing} remove={setRemoving} />
        </>
      )}
      <Dialog
        open={removing !== null}
        onClose={() => setRemoving(null)}
        busy={busy}
        title="Remove this record?"
        actions={
          <>
            <Button onClick={() => setRemoving(null)} disabled={busy}>Cancel</Button>
            <Button variant="danger" icon={<Trash2 className="h-3.5 w-3.5" />} loading={busy} onClick={confirmRemove}>Remove</Button>
          </>
        }
      >
        <p className="text-sm">
          Remove {removing?.label}? Use this for a record set by a broken or wrong log. The next raid summary starts it
          again, without a “new record” badge.
        </p>
      </Dialog>
    </>
  );
}
