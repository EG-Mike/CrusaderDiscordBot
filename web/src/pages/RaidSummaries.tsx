// Raid summaries (webapi/raid_summaries_api.py, cogs/raid_summary.py): the
// summaries posted in the raid-summary forum, with their loot, note and
// media link, and the finished main/alt raids still waiting for one. Every
// change here edits the summary in Discord, as its own buttons do.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ArrowLeft, Combine, ExternalLink, Gift, RefreshCw, Save, ScrollText, Send, Swords, Upload } from "lucide-react";
import {
  ApiError,
  api,
  type RaidSummary,
  type RaidSummaryDetail,
  type RaidSummaryList,
  type RaidSummaryWaiting,
} from "../lib/api";
import { useLive } from "../lib/live";
import { QUALITY_COLORS } from "../lib/wow";
import { SettingsLink } from "../components/SettingsLink";
import { useToast } from "../components/Toast";
import { Badge, Button, Dialog, EmptyState, SectionHeader, Segmented, Skeleton, StatTile, cx } from "../components/ui";

const QUALITY_NAMES = ["POOR", "COMMON", "UNCOMMON", "RARE", "EPIC", "LEGENDARY"];
const NOTE_MAX = 300;

function message(e: unknown, fallback: string) {
  return e instanceof ApiError ? e.message : fallback;
}

// Gargul's pseudo-winners (e.g. "_disenchanted") start with an underscore.
function isPlayer(name: string) {
  return !name.startsWith("_");
}

function winner(name: string) {
  return isPlayer(name) ? name : name.slice(1).replace(/^./, (c) => c.toUpperCase());
}

function qualityColor(quality: number | null) {
  return quality == null ? undefined : QUALITY_COLORS[QUALITY_NAMES[quality] ?? ""];
}

function day(date: string | null) {
  if (!date || !/^\d{4}-\d{2}-\d{2}$/.test(date)) return { weekday: "", date: date ?? "?" };
  const d = new Date(`${date}T12:00:00`);
  return {
    weekday: d.toLocaleDateString(undefined, { weekday: "short" }),
    date: d.toLocaleDateString(undefined, { day: "numeric", month: "short" }),
  };
}

function ClearBadge({ clear }: { clear: string | null }) {
  if (!clear) return null;
  const full = clear.toLowerCase().includes("full");
  return <Badge tone={full ? "ok" : "gold"}>{full ? "Full clear" : "Progress"}</Badge>;
}

function SummaryRow({ summary, active }: { summary: RaidSummary; active: boolean }) {
  const d = day(summary.date);
  return (
    <Link
      to={`/raid-summaries/${summary.id}`}
      className={cx("flex items-center gap-3 px-4 py-3 transition md:px-5", active ? "bg-gold/10" : "hover:bg-raised/40")}
      aria-current={active ? "page" : undefined}
    >
      <div className="w-12 shrink-0 text-center leading-tight">
        <div className="text-2xs uppercase text-faint">{d.weekday}</div>
        <div className="text-xs font-semibold">{d.date}</div>
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="truncate font-medium">{summary.raid ?? "Unknown raid"}</span>
          <ClearBadge clear={summary.clear} />
          {summary.night?.kind === "alt" && <Badge tone="info">Alt</Badge>}
        </div>
        <div className="mt-0.5 truncate text-2xs text-faint">
          {summary.killed ?? 0} boss{summary.killed === 1 ? "" : "es"} ·{" "}
          {summary.loot_pending ? <span className="text-gold">no loot yet</span> : `${summary.loot_count} loot`}
          {summary.nights.length > 1 && ` · ${summary.nights.length} nights`}
        </div>
      </div>
    </Link>
  );
}

function Waiting({ nights, onPosted, className }: { nights: RaidSummaryWaiting[]; onPosted: () => void; className?: string }) {
  const toast = useToast();
  const [busy, setBusy] = useState<string | null>(null);
  if (nights.length === 0) return null;
  async function post(id: string) {
    setBusy(id);
    try {
      await api.post(`/api/raids/${id}/summary`);
      toast("ok", "Raid summary posted. Add the loot with “Add loot”.");
      onPosted();
    } catch (e) {
      toast("error", message(e, "Couldn't post the raid summary"));
    } finally {
      setBusy(null);
    }
  }
  return (
    <section className={cx("card mb-4", className)}>
      <header className="border-b border-line px-4 py-3 md:px-5">
        <h2 className="text-sm font-semibold">Waiting for a summary</h2>
        <p className="text-2xs text-faint">Finished main and alt raids without one. Posting it here leaves out the loot; add that afterwards.</p>
      </header>
      <ul className="divide-y divide-line">
        {nights.map((n) => (
          <li key={n.id} className="flex flex-wrap items-center gap-3 px-4 py-2.5 md:px-5">
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-1.5">
                <Link to={`/raids/${n.id}`} className="truncate font-medium hover:underline">{n.label}</Link>
                <Badge tone={n.kind === "main" ? "gold" : "info"}>{n.kind === "main" ? "Main raid" : "Alt raid"}</Badge>
              </div>
              {n.error && <p className="mt-0.5 text-2xs text-crimson">The bot couldn't post it: {n.error}</p>}
            </div>
            <Button size="sm" icon={<Send className="h-3.5 w-3.5" />} loading={busy === n.id} disabled={busy !== null} onClick={() => post(n.id)}>
              Post summary
            </Button>
          </li>
        ))}
      </ul>
    </section>
  );
}

function LootDialog({ open, onClose, summaryId, onSaved, replacing }: {
  open: boolean;
  replacing: boolean;
  onClose: () => void;
  summaryId: string;
  onSaved: (d: RaidSummaryDetail) => void;
}) {
  const toast = useToast();
  const [text, setText] = useState("");
  const [fileName, setFileName] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (open) {
      setText("");
      setFileName(null);
      setProblem(null);
    }
  }, [open]);

  async function pick(file: File | undefined) {
    if (!file) return;
    if (file.size > 500_000) {
      setProblem("That file is too big for a loot export.");
      return;
    }
    setText(await file.text());
    setFileName(file.name);
    setProblem(null);
  }

  async function save() {
    setBusy(true);
    setProblem(null);
    try {
      const detail = await api.post<RaidSummaryDetail>(`/api/raid-summaries/${summaryId}/loot`, { text });
      toast("ok", `Loot updated in Discord: ${detail.loot.length} item${detail.loot.length === 1 ? "" : "s"}.`);
      onSaved(detail);
      onClose();
    } catch (e) {
      setProblem(message(e, "Couldn't update the loot"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      busy={busy}
      wide
      title={replacing ? "Replace the loot" : "Add the loot"}
      actions={
        <>
          <Button onClick={onClose} disabled={busy}>Cancel</Button>
          <Button variant="primary" icon={<Gift className="h-3.5 w-3.5" />} loading={busy} disabled={!text.trim()} onClick={save}>
            {replacing ? "Replace loot" : "Add loot"}
          </Button>
        </>
      }
    >
      <p className="mb-3 text-xs text-muted">
        Export the loot from Gargul in the game (CSV), then upload the file or paste it below.
        {replacing && " It replaces the loot now on the summary."}
      </p>
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <Button size="sm" icon={<Upload className="h-3.5 w-3.5" />} onClick={() => fileInput.current?.click()}>
          Choose a file
        </Button>
        {fileName && <span className="truncate text-2xs text-faint">{fileName}</span>}
        <input
          ref={fileInput}
          type="file"
          accept=".csv,.txt,text/csv,text/plain"
          className="hidden"
          onChange={(e) => {
            void pick(e.target.files?.[0]);
            e.target.value = "";
          }}
        />
      </div>
      <label className="sr-only" htmlFor="loot-export">Gargul loot export</label>
      <textarea
        id="loot-export"
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          setFileName(null);
        }}
        rows={8}
        spellCheck={false}
        placeholder="dateTime,character,itemID,offspec,id"
        className="input font-mono text-2xs"
      />
      {problem && <p className="mt-2 text-xs text-crimson">{problem}</p>}
    </Dialog>
  );
}

function nightsText(s: RaidSummary) {
  if (s.nights.length > 1) return `${s.nights.length} nights, ${day(s.date).date} – ${day(s.last_date).date}`;
  const d = day(s.date);
  return `${d.weekday} ${d.date}`.trim();
}

function CombineDialog({ open, onClose, detail, candidates }: {
  open: boolean;
  onClose: () => void;
  detail: RaidSummaryDetail;
  candidates: RaidSummary[];
}) {
  const toast = useToast();
  const navigate = useNavigate();
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  useEffect(() => {
    if (open) {
      setPicked(new Set());
      setProblem(null);
    }
  }, [open]);

  const all = [detail, ...candidates.filter((c) => picked.has(c.id))].sort((a, b) => (a.date ?? "").localeCompare(b.date ?? ""));
  const keeper = all[0];

  function toggle(id: string) {
    setPicked((p) => {
      const next = new Set(p);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  async function combine() {
    setBusy(true);
    setProblem(null);
    try {
      const d = await api.post<RaidSummaryDetail>("/api/raid-summaries/combine", { ids: [detail.id, ...picked] });
      toast("ok", "Raid nights combined into one summary in Discord.");
      onClose();
      navigate(`/raid-summaries/${d.id}`);
    } catch (e) {
      setProblem(message(e, "Couldn't combine the summaries"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      busy={busy}
      title="Combine raid nights"
      actions={
        <>
          <Button onClick={onClose} disabled={busy}>Cancel</Button>
          <Button variant="primary" icon={<Combine className="h-3.5 w-3.5" />} loading={busy} disabled={picked.size === 0} onClick={combine}>
            Combine {picked.size + 1} summaries
          </Button>
        </>
      }
    >
      <p className="mb-3 text-xs text-muted">
        For a raid cleared over several nights. Pick the other nights of this {detail.raid ?? "raid"}. They become one
        summary in the earliest night's thread, with a section per night; bosses killed on more than one night count once.
      </p>
      {candidates.length === 0 ? (
        <p className="rounded-lg border border-line px-3 py-4 text-center text-xs text-faint">
          There are no other summaries of {detail.raid ?? "this raid"} to combine with.
        </p>
      ) : (
        <ul className="divide-y divide-line rounded-lg border border-line">
          {candidates.map((c) => (
            <li key={c.id}>
              <label className="flex cursor-pointer items-center gap-3 px-3 py-2 hover:bg-raised/40">
                <input type="checkbox" checked={picked.has(c.id)} onChange={() => toggle(c.id)} className="h-4 w-4 accent-gold" />
                <span className="min-w-0 flex-1">
                  <span className="flex flex-wrap items-center gap-1.5 text-xs font-medium">
                    {nightsText(c)} <ClearBadge clear={c.clear} />
                  </span>
                  <span className="block text-2xs text-faint">
                    {c.killed ?? 0} boss{c.killed === 1 ? "" : "es"} · {c.loot_count} loot · log {c.report_code}
                  </span>
                </span>
              </label>
            </li>
          ))}
        </ul>
      )}
      {picked.size > 0 && (
        <p className="mt-3 rounded-lg border border-gold/30 bg-gold/5 px-3 py-2 text-2xs text-gold">
          Kept: the thread of {nightsText(keeper)}. The other {picked.size === 1 ? "thread is" : `${picked.size} threads are`} deleted
          in Discord, with any replies in {picked.size === 1 ? "it" : "them"}. The loot of every night is kept. This can't be undone.
        </p>
      )}
      {problem && <p className="mt-2 text-xs text-crimson">{problem}</p>}
    </Dialog>
  );
}

function NoteCard({ detail, onSaved }: { detail: RaidSummaryDetail; onSaved: (d: RaidSummaryDetail) => void }) {
  const toast = useToast();
  const [note, setNote] = useState(detail.note ?? "");
  const [media, setMedia] = useState(detail.media_link ?? "");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    setNote(detail.note ?? "");
    setMedia(detail.media_link ?? "");
  }, [detail.note, detail.media_link]);
  const changed = note !== (detail.note ?? "") || media !== (detail.media_link ?? "");

  async function save() {
    setBusy(true);
    try {
      const d = await api.put<RaidSummaryDetail>(`/api/raid-summaries/${detail.id}/note`, { note, media_link: media });
      toast("ok", "Summary updated in Discord.");
      onSaved(d);
    } catch (e) {
      toast("error", message(e, "Couldn't save the note"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card">
      <header className="border-b border-line px-4 py-3 md:px-5">
        <h3 className="text-sm font-semibold">Note and media</h3>
        <p className="text-2xs text-faint">Shown on the summary: a highlight of the night, and a link to a video or picture.</p>
      </header>
      <div className="space-y-3 px-4 py-3 md:px-5">
        <div>
          <label htmlFor="summary-note" className="mb-1 block text-2xs font-medium uppercase tracking-wide text-faint">Note</label>
          <textarea
            id="summary-note"
            value={note}
            maxLength={NOTE_MAX}
            onChange={(e) => setNote(e.target.value)}
            rows={3}
            placeholder="First kill of the new boss!"
            className="input text-xs"
          />
          <div className="text-right text-2xs text-faint">{note.length}/{NOTE_MAX}</div>
        </div>
        <div>
          <label htmlFor="summary-media" className="mb-1 block text-2xs font-medium uppercase tracking-wide text-faint">Media link</label>
          <input
            id="summary-media"
            type="url"
            value={media}
            maxLength={300}
            onChange={(e) => setMedia(e.target.value)}
            placeholder="https://youtube.com/..."
            className="input text-xs"
          />
        </div>
        <div className="flex justify-end">
          <Button variant="primary" icon={<Save className="h-3.5 w-3.5" />} loading={busy} disabled={!changed} onClick={save}>
            Save
          </Button>
        </div>
      </div>
    </section>
  );
}

function LootCard({ detail, onSaved }: { detail: RaidSummaryDetail; onSaved: (d: RaidSummaryDetail) => void }) {
  const toast = useToast();
  const [replacing, setReplacing] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [view, setView] = useState<"list" | "players">("list");
  const unresolved = detail.loot.filter((l) => !l.name || l.name.startsWith("Item #")).length;

  const byPlayer = useMemo(() => {
    const groups = new Map<string, typeof detail.loot>();
    for (const l of detail.loot) groups.set(l.character, [...(groups.get(l.character) ?? []), l]);
    return [...groups.entries()].sort(
      (a, b) => Number(isPlayer(b[0])) - Number(isPlayer(a[0])) || b[1].length - a[1].length || a[0].localeCompare(b[0]),
    );
  }, [detail]);

  async function refresh() {
    setRefreshing(true);
    try {
      const d = await api.post<RaidSummaryDetail>(`/api/raid-summaries/${detail.id}/loot`, { refresh: true });
      toast("ok", "Item names looked up again and the Discord post updated.");
      onSaved(d);
    } catch (e) {
      toast("error", message(e, "Couldn't look the items up"));
    } finally {
      setRefreshing(false);
    }
  }

  return (
    <section className="card">
      <header className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3 md:px-5">
        <div className="mr-auto">
          <h3 className="text-sm font-semibold">Loot</h3>
          <p className="text-2xs text-faint">From the Gargul export, in the order it was handed out.</p>
        </div>
        {detail.loot.length > 0 && (
          <Segmented label="Show" value={view} options={[["list", "In order"], ["players", "Per player"]] as const} onChange={setView} />
        )}
        {detail.loot.length > 0 && !detail.discord_outdated && (
          <Button size="sm" icon={<RefreshCw className="h-3.5 w-3.5" />} loading={refreshing} onClick={refresh} title="Look the item names and icons up again and redraw the loot in the Discord post">
            Update Discord post
          </Button>
        )}
        <Button size="sm" variant={detail.loot.length ? "outline" : "primary"} icon={<Gift className="h-3.5 w-3.5" />} onClick={() => setReplacing(true)} title="Paste or upload the Gargul CSV export">
          {detail.loot.length ? "Replace loot" : "Add loot"}
        </Button>
      </header>
      {detail.discord_outdated && (
        <div className="flex flex-wrap items-center gap-2 border-b border-line bg-gold/5 px-4 py-2 md:px-5">
          <p className="mr-auto text-2xs text-gold">
            The post in Discord still shows older item names or icons than the ones here.
          </p>
          <Button size="sm" variant="primary" icon={<RefreshCw className="h-3.5 w-3.5" />} loading={refreshing} onClick={refresh}>
            Update Discord post
          </Button>
        </div>
      )}
      {unresolved > 0 && (
        <p className="border-b border-line px-4 py-2 text-2xs text-gold md:px-5">
          {unresolved} item{unresolved === 1 ? " has" : "s have"} no name yet: neither Blizzard nor Wowhead knew {unresolved === 1 ? "it" : "them"}.
          Try “Update Discord post” later, or check the{" "}
          <SettingsLink to="/settings?group=icons#WOWHEAD_DATA_ENV" className="text-gold hover:underline">Wowhead game version</SettingsLink>.
        </p>
      )}
      {detail.loot.length === 0 ? (
        <EmptyState icon={<Gift className="h-6 w-6" />} title="No loot on this summary yet">
          <p>Paste or upload the Gargul CSV export here, or use the 🎁 button on the summary in Discord.</p>
          <Button className="mt-3" variant="primary" icon={<Gift className="h-3.5 w-3.5" />} onClick={() => setReplacing(true)}>
            Paste loot export
          </Button>
        </EmptyState>
      ) : view === "list" ? (
        <ul className="divide-y divide-line">
          {detail.loot.map((l, i) => (
            <li key={`${l.item_id}-${i}`} className="flex items-center gap-3 px-4 py-2 md:px-5">
              <LootItem loot={l} />
              <span className={cx("ml-auto shrink-0 text-right text-xs", !isPlayer(l.character) && "text-faint")}>
                {winner(l.character)}
                {l.offspec && <Badge className="ml-1.5" tone="neutral">OS</Badge>}
              </span>
            </li>
          ))}
        </ul>
      ) : (
        <ul className="divide-y divide-line">
          {byPlayer.map(([name, items]) => (
            <li key={name} className="px-4 py-2.5 md:px-5">
              <div className="mb-1 flex items-center gap-2 text-xs font-medium">
                {winner(name)} <span className="text-2xs font-normal text-faint">{items.length} item{items.length === 1 ? "" : "s"}</span>
              </div>
              <div className="space-y-1 pl-1">
                {items.map((l, i) => (
                  <div key={`${l.item_id}-${i}`} className="flex items-center gap-2">
                    <LootItem loot={l} />
                    {l.offspec && <Badge tone="neutral">OS</Badge>}
                  </div>
                ))}
              </div>
            </li>
          ))}
        </ul>
      )}
      <LootDialog open={replacing} onClose={() => setReplacing(false)} summaryId={detail.id} onSaved={onSaved} replacing={detail.loot.length > 0} />
    </section>
  );
}

function LootItem({ loot }: { loot: RaidSummaryDetail["loot"][number] }) {
  const name = loot.name ?? `Item #${loot.item_id}`;
  return (
    <span className="flex min-w-0 items-center gap-2">
      {loot.icon_url ? (
        <img src={loot.icon_url} alt="" loading="lazy" className="h-6 w-6 shrink-0 rounded border border-line" />
      ) : (
        <span className="h-6 w-6 shrink-0 rounded border border-line bg-raised" />
      )}
      {loot.url ? (
        <a href={loot.url} target="_blank" rel="noreferrer" className="truncate text-xs font-medium hover:underline" style={{ color: qualityColor(loot.quality) }}>
          {name}
        </a>
      ) : (
        <span className="truncate text-xs font-medium" style={{ color: qualityColor(loot.quality) }}>{name}</span>
      )}
    </span>
  );
}

function SummaryDetail({ id, onChanged, summaries }: { id: string; onChanged: () => void; summaries: RaidSummary[] }) {
  const [detail, setDetail] = useState<RaidSummaryDetail | null>(null);
  const [combining, setCombining] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .get<RaidSummaryDetail>(`/api/raid-summaries/${id}`)
      .then((d) => {
        setDetail(d);
        setError(null);
      })
      .catch((e) => setError(message(e, "Couldn't load the summary")));
  }, [id]);
  useEffect(load, [load]);
  const { subscribe } = useLive();
  useEffect(() => subscribe((e) => e.type === "raid_summaries.changed" && e.id === id && load()), [subscribe, load, id]);

  const saved = (d: RaidSummaryDetail) => {
    setDetail(d);
    onChanged();
  };

  if (error) {
    return (
      <div className="card self-start">
        <EmptyState icon={<ScrollText className="h-6 w-6" />} title="Summary not available">{error}</EmptyState>
      </div>
    );
  }
  if (!detail) return <Skeleton className="h-96" />;
  const players = new Set(detail.loot.map((l) => l.character).filter(isPlayer)).size;
  const sameRaid = summaries.filter((s) => s.id !== detail.id && s.raid === detail.raid);
  return (
    <div className="min-w-0 space-y-4">
      <section className="card">
        <header className="flex flex-wrap items-start gap-3 px-4 py-3 md:px-5">
          <Link to="/raid-summaries" className="mt-0.5 text-faint hover:text-gold lg:hidden" aria-label="Back to the list">
            <ArrowLeft className="h-4 w-4" />
          </Link>
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="truncate text-base font-semibold">{detail.raid ?? "Unknown raid"}</h2>
              <ClearBadge clear={detail.clear} />
            </div>
            <p className="text-2xs text-faint">
              {detail.thread_name ?? detail.date} ·{" "}
              {detail.merged_report_codes.length > 1 ? `logs ${detail.merged_report_codes.join(", ")}` : `log ${detail.report_code}`}
            </p>
            {detail.nights.length > 1 && (
              <p className="mt-1 text-2xs text-muted">
                Combined from {detail.nights.length} raid nights: {detail.nights.map((n) => day(n.date).date).join(", ")}
              </p>
            )}
          </div>
          <div className="flex basis-full flex-wrap gap-2 sm:basis-auto">
            <Button size="sm" icon={<Combine className="h-3.5 w-3.5" />} onClick={() => setCombining(true)}
              title="Join the summaries of a raid cleared over several nights into one">
              Combine nights
            </Button>
            {detail.night && (
              <Link to={`/raids/${detail.night.id}`} className="inline-flex h-7 items-center gap-1.5 rounded-lg border border-line bg-raised/60 px-2.5 text-xs font-medium transition hover:border-faint">
                <Swords className="h-3.5 w-3.5" /> Raid night
              </Link>
            )}
            {detail.thread_url && (
              <a href={detail.thread_url} target="_blank" rel="noreferrer" className="inline-flex h-7 items-center gap-1.5 rounded-lg border border-line bg-raised/60 px-2.5 text-xs font-medium transition hover:border-faint">
                <ExternalLink className="h-3.5 w-3.5" /> Open in Discord
              </a>
            )}
          </div>
        </header>
        {detail.duration && <p className="border-t border-line px-4 py-2 text-2xs text-muted md:px-5">{detail.duration.replace(/[*_`]/g, "")}</p>}
      </section>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <StatTile label="Bosses killed" value={detail.killed ?? 0} />
        <StatTile label="Pulls" value={detail.pulls ?? 0} />
        <StatTile label="Loot" value={detail.loot.length} />
        <StatTile label="Players with loot" value={players} />
      </div>
      <LootCard detail={detail} onSaved={saved} />
      <NoteCard detail={detail} onSaved={saved} />
      <CombineDialog open={combining} onClose={() => setCombining(false)} detail={detail} candidates={sameRaid} />
    </div>
  );
}

export default function RaidSummariesPage() {
  const { id } = useParams();
  const [list, setList] = useState<RaidSummaryList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<"all" | "no_loot">("all");

  const load = useCallback(() => {
    api
      .get<RaidSummaryList>("/api/raid-summaries")
      .then((r) => {
        setList(r);
        setError(null);
      })
      .catch((e) => setError(message(e, "Couldn't load the raid summaries")));
  }, []);
  useEffect(load, [load]);
  const { subscribe } = useLive();
  useEffect(() => subscribe((e) => (e.type === "raid_summaries.changed" || e.type === "raids.changed") && load()), [subscribe, load]);

  const shown = useMemo(
    () => (list?.summaries ?? []).filter((s) => filter === "all" || s.loot_pending),
    [list, filter],
  );

  return (
    <>
      <SectionHeader
        eyebrow="Raids"
        title="Raid summaries"
        description="The summaries in the raid-summary forum: add or replace their loot, edit their note and media link, and combine the nights of a raid cleared over several."
      />
      {error ? (
        <div className="card">
          <EmptyState icon={<ScrollText className="h-6 w-6" />} title="Raid summaries aren't available">{error}</EmptyState>
        </div>
      ) : !list ? (
        <Skeleton className="h-96" />
      ) : !list.enabled ? (
        <div className="card">
          <EmptyState icon={<ScrollText className="h-6 w-6" />} title="Raid summaries are switched off">
            Switch them on in <SettingsLink to="/settings?group=features" className="text-gold hover:underline">Settings, Features</SettingsLink>.
          </EmptyState>
        </div>
      ) : (
        <>
          <Waiting nights={list.waiting} onPosted={load} className={id !== undefined ? "hidden lg:block" : undefined} />
          <div className="grid gap-4 lg:grid-cols-[minmax(0,22rem)_minmax(0,1fr)]">
            <section className={cx("card self-start", id !== undefined && "hidden lg:block")}>
              <header className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3 md:px-5">
                <Segmented label="Show" value={filter} options={[["all", "All"], ["no_loot", "Without loot"]] as const} onChange={setFilter} />
              </header>
              {shown.length === 0 ? (
                <p className="px-4 py-6 text-center text-faint md:px-5">
                  {list.summaries.length === 0 ? "No raid summaries posted yet." : "Every summary has its loot."}
                </p>
              ) : (
                <nav className="divide-y divide-line" aria-label="Raid summaries">
                  {shown.map((s) => (
                    <SummaryRow key={s.id} summary={s} active={s.id === id} />
                  ))}
                </nav>
              )}
            </section>
            {id !== undefined ? (
              <SummaryDetail key={id} id={id} onChanged={load} summaries={list.summaries} />
            ) : (
              <div className="card hidden self-start lg:block">
                <EmptyState icon={<ScrollText className="h-6 w-6" />} title="Pick a raid summary">
                  Summaries are posted with /raidsummary, from a finished raid night, or by the bot when a raid is over.
                </EmptyState>
              </div>
            )}
          </div>
        </>
      )}
    </>
  );
}
