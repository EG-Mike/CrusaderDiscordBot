// Raid nights (webapi/raids_api.py, raid_nights.py): every WarcraftLogs
// report becomes part of a raid night, several logs of one raid together.
// Tag a night main, alt or other, finish it (players are read once and
// stored, attendance follows), move logs between nights when the grouping
// guessed wrong, and add a log the webhook never posted. The bot guesses
// each night's tag (from the raid and its start time) and notices when a
// raid is over (no new events in its logs for a while). A finished raid's
// summary is posted by a moderator (with the loot), by the bot itself, or
// from here (RAID_AFTER_MAIN / RAID_AFTER_ALT).
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ArrowLeft, CalendarDays, Check, CheckCircle2, ExternalLink, FileText, LayoutList, MoveRight, Pencil, Plus, RefreshCw, Send, Sparkles, Trash2, Undo2, X } from "lucide-react";
import { ApiError, api, type RaidKind, type RaidList, type RaidNight, type RaidNightDetail, type RaidStatus } from "../lib/api";
import { useLive } from "../lib/live";
import { shortDateTime, timeAgo, useNow } from "../lib/time";
import { classColor } from "../lib/wow";
import { SettingsLink } from "../components/SettingsLink";
import { useToast } from "../components/Toast";
import { Badge, Button, Dialog, EmptyState, SectionHeader, Segmented, Skeleton, cx } from "../components/ui";

const KIND_LABEL: Record<RaidKind, string> = { untagged: "Untagged", main: "Main raid", alt: "Alt raid", other: "Other" };
const KIND_TONE: Record<RaidKind, "gold" | "info" | "neutral" | "warn"> = { untagged: "warn", main: "gold", alt: "info", other: "neutral" };
const STATUS_LABEL: Record<RaidStatus, string> = { open: "Open", processed: "Finished", closed: "Closed" };
const STATUS_TONE: Record<RaidStatus, "ok" | "neutral" | "gold"> = { open: "gold", processed: "ok", closed: "neutral" };
const TAGS = [["main", "Main raid"], ["alt", "Alt raid"], ["other", "Other"]] as const;

function message(e: unknown, fallback: string) {
  return e instanceof ApiError ? e.message : fallback;
}

function day(raidDate: string) {
  const d = new Date(`${raidDate}T12:00:00`);
  return {
    weekday: d.toLocaleDateString(undefined, { weekday: "short" }),
    date: d.toLocaleDateString(undefined, { day: "numeric", month: "short" }),
  };
}

function time(iso: string | null) {
  return iso ? new Date(iso).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }) : null;
}

function NightRow({ night, active }: { night: RaidNight; active: boolean }) {
  const d = day(night.raid_date);
  const owners = [...new Set(night.reports.map((r) => r.owner).filter(Boolean))];
  return (
    <Link
      to={`/raids/${night.id}`}
      className={cx("flex items-center gap-3 px-4 py-3 transition md:px-5", active ? "bg-gold/10" : "hover:bg-raised/40")}
      aria-current={active ? "page" : undefined}
    >
      <div className="w-12 shrink-0 text-center leading-tight">
        <div className="text-2xs uppercase text-faint">{d.weekday}</div>
        <div className="text-xs font-semibold">{d.date}</div>
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="truncate font-medium" title={night.name ? night.zone_name ?? undefined : undefined}>{night.name ?? night.zone_name ?? "Unknown raid"}</span>
          <Badge tone={KIND_TONE[night.kind]}>{KIND_LABEL[night.kind]}</Badge>
          {night.status !== "open" && <Badge tone={STATUS_TONE[night.status]}>{STATUS_LABEL[night.status]}</Badge>}
          {night.kind === "untagged" && night.suggestion?.kind && (
            <span className="text-2xs text-faint">{KIND_LABEL[night.suggestion.kind].toLowerCase()}?</span>
          )}
        </div>
        <div className="mt-0.5 truncate text-2xs text-faint">
          {night.reports.length} log{night.reports.length === 1 ? "" : "s"}
          {owners.length > 0 && ` · ${owners.join(", ")}`}
          {night.status === "processed" && ` · ${night.players} player${night.players === 1 ? "" : "s"}`}
          {night.status === "open" && night.ended_at && " · looks over"}
        </div>
      </div>
    </Link>
  );
}

function AddLogDialog({
  open,
  onClose,
  nightId,
  onAdded,
}: {
  open: boolean;
  onClose: () => void;
  nightId?: number;
  onAdded: (night: RaidNight) => void;
}) {
  const toast = useToast();
  const [link, setLink] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (open) setLink("");
  }, [open]);
  const add = async () => {
    setBusy(true);
    try {
      const night = await api.post<RaidNight>("/api/raids/reports", { link, night_id: nightId ?? null });
      toast("ok", `Added to ${night.label}.`);
      onAdded(night);
      onClose();
    } catch (e) {
      toast("error", message(e, "Couldn't add the log"));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog
      open={open}
      onClose={onClose}
      busy={busy}
      title={nightId ? "Add a log to this raid night" : "Add a log"}
      actions={
        <>
          <Button variant="ghost" onClick={onClose} disabled={busy}>Cancel</Button>
          <Button variant="primary" onClick={add} loading={busy} disabled={!link.trim()}>Add</Button>
        </>
      }
    >
      <label className="block">
        <span className="label">WarcraftLogs link</span>
        <input
          className="input mt-1.5 w-full"
          value={link}
          onChange={(e) => setLink(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && link.trim() && add()}
          placeholder="https://.../reports/AbCd1234..."
          autoFocus
        />
      </label>
      <p className="mt-2 text-2xs text-faint">
        {nightId
          ? "For a log of this raid that wasn't picked up, e.g. one uploaded afterwards."
          : "For a raid the WarcraftLogs channel never posted. It joins a raid night of the same raid and evening, or starts a new one."}
      </p>
    </Dialog>
  );
}

function MoveDialog({
  code,
  from,
  nights,
  onClose,
  onMoved,
}: {
  code: string | null;
  from: RaidNight;
  nights: RaidNight[];
  onClose: () => void;
  onMoved: (nightId: number) => void;
}) {
  const toast = useToast();
  const [target, setTarget] = useState<string>("new");
  const [busy, setBusy] = useState(false);
  const report = from.reports.find((r) => r.code === code);
  // A log with boss fights is cut per raid: its part here can only join a night of the same raid.
  const sameRaid = !!report && report.fights > 0 && !!report.zone_name;
  const options = nights
    .filter((n) => n.id !== from.id && (!sameRaid || !n.zone_name || n.zone_name === report?.zone_name))
    .slice(0, 20);
  useEffect(() => setTarget("new"), [code]);
  const move = async () => {
    setBusy(true);
    try {
      const r = await api.post<{ night: RaidNight; deleted: number | null }>(`/api/raids/reports/${code}/move`, {
        night_id: target === "new" ? null : Number(target),
        from: from.id,
      });
      toast("ok", `Moved to ${r.night.label}${r.deleted ? "; the old raid night was empty and is gone" : ""}.`);
      onMoved(r.night.id);
      onClose();
    } catch (e) {
      toast("error", message(e, "Couldn't move the log"));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog
      open={code !== null}
      onClose={onClose}
      busy={busy}
      title={report?.split ? `Move this log's ${report.zone_name ?? "raid"} part` : "Move this log"}
      actions={
        <>
          <Button variant="ghost" onClick={onClose} disabled={busy}>Cancel</Button>
          <Button variant="primary" onClick={move} loading={busy}>Move</Button>
        </>
      }
    >
      <p className="mb-3 text-muted">
        {sameRaid
          ? `Logs of one raid group belong on one raid night. Move this log's ${report?.zone_name} part where it belongs (only raid nights of ${report?.zone_name} are listed):`
          : "Logs of one raid belong on one raid night. Move this one where it belongs:"}
      </p>
      <div className="space-y-1.5">
        <label className="flex cursor-pointer items-center gap-2.5 rounded-lg border border-line px-3 py-2 hover:bg-raised/40">
          <input type="radio" name="target" className="accent-gold" checked={target === "new"} onChange={() => setTarget("new")} />
          <span>A raid night of its own</span>
        </label>
        {options.map((n) => (
          <label key={n.id} className="flex cursor-pointer items-center gap-2.5 rounded-lg border border-line px-3 py-2 hover:bg-raised/40">
            <input type="radio" name="target" className="accent-gold" checked={target === String(n.id)} onChange={() => setTarget(String(n.id))} />
            <span className="min-w-0 flex-1 truncate">{n.label}</span>
            <Badge tone={KIND_TONE[n.kind]}>{KIND_LABEL[n.kind]}</Badge>
          </label>
        ))}
      </div>
    </Dialog>
  );
}

function Suggestion({
  night,
  list,
  busy,
  onTag,
}: {
  night: RaidNightDetail;
  list: RaidList;
  busy: boolean;
  onTag: (kind: Exclude<RaidKind, "untagged">) => void;
}) {
  const s = night.suggestion!;
  if (!s.kind) {
    return (
      <p className="text-2xs text-faint">
        {list.main_days.length === 0 && night.zone_name ? (
          <>
            No suggestion: the main raid days aren't set.{" "}
            <SettingsLink to="/settings?group=raid_logs#RAID_MAIN_DAYS" className="text-gold hover:underline">Set them</SettingsLink>
          </>
        ) : (
          s.reason
        )}
      </p>
    );
  }
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border border-gold/30 bg-gold/5 px-3 py-2">
      <Sparkles className="h-4 w-4 shrink-0 text-gold" />
      <p className="min-w-0 flex-1 text-xs">
        Suggested: <span className="font-semibold">{KIND_LABEL[s.kind]}</span>. <span className="text-muted">{s.reason}</span>
      </p>
      <Button variant="primary" onClick={() => onTag(s.kind!)} loading={busy}>
        Tag {KIND_LABEL[s.kind].toLowerCase()}
      </Button>
    </div>
  );
}

function NightDetail({ id, list, onChanged }: { id: number; list: RaidList; onChanged: () => void }) {
  const toast = useToast();
  const navigate = useNavigate();
  const now = useNow();
  const [night, setNight] = useState<RaidNightDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [moving, setMoving] = useState<string | null>(null);
  const [removing, setRemoving] = useState<string | null>(null);
  const [naming, setNaming] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .get<RaidNightDetail>(`/api/raids/${id}`)
      .then((r) => {
        setNight(r);
        setError(null);
      })
      .catch((e) => setError(message(e, "Couldn't load the raid night")));
  }, [id]);
  useEffect(() => {
    setNight(null);
    load();
  }, [load]);
  const { subscribe } = useLive();
  useEffect(() => subscribe((e) => e.type === "raids.changed" && (e.id == null || e.id === id) && load()), [subscribe, load, id]);

  const act = async (action: string, body?: unknown, done?: string) => {
    setBusy(action);
    try {
      await api.post(`/api/raids/${id}/${action}`, body);
      if (done) toast("ok", done);
      load();
      onChanged();
    } catch (e) {
      toast("error", message(e, "That didn't work"));
    } finally {
      setBusy(null);
    }
  };

  const unexcuse = async (memberId: string) => {
    try {
      await api.del(`/api/attendance/excusals/${id}/${memberId}`);
      load();
    } catch (e) {
      toast("error", message(e, "Couldn't take the excusal back"));
    }
  };

  const removingReport = night?.reports.find((r) => r.code === removing);
  const remove = async () => {
    if (!removing || !night) return;
    setBusy("remove");
    try {
      const r = await api.del<{ deleted: number | null }>(`/api/raids/reports/${removing}?night=${night.id}`);
      toast("ok", r.deleted ? "Log removed; the raid night had no other logs and is gone." : "Log removed.");
      setRemoving(null);
      onChanged();
      if (r.deleted) navigate("/raids");
      else load();
    } catch (e) {
      toast("error", message(e, "Couldn't remove the log"));
    } finally {
      setBusy(null);
    }
  };

  if (error) {
    return (
      <div className="card">
        <EmptyState icon={<CalendarDays className="h-6 w-6" />} title="Raid night not found">{error}</EmptyState>
      </div>
    );
  }
  if (!night) return <Skeleton className="h-96" />;

  const canFinish = night.status === "open" && (night.kind === "main" || night.kind === "alt");
  const canSummarize = list.summaries && night.status === "processed" && (night.kind === "main" || night.kind === "alt");
  const cutoffPassed = new Date(night.cutoff_at).getTime() < now;

  return (
    <div className="space-y-4">
      <section className="card">
        <header className="flex flex-wrap items-start gap-3 border-b border-line px-4 py-3.5 md:px-5">
          <Link to="/raids" className="mt-0.5 text-faint hover:text-fg lg:hidden" aria-label="Back to the raid nights">
            <ArrowLeft className="h-4 w-4" />
          </Link>
          <div className="min-w-0 flex-1">
            {naming === null ? (
              <div className="flex items-center gap-1.5">
                <h2 className="font-semibold">{night.label}</h2>
                <button type="button" onClick={() => setNaming(night.name ?? "")} className="rounded p-0.5 text-faint hover:text-fg" aria-label="Rename this raid night" title="Give this raid night a name, e.g. Hyjal group 2">
                  <Pencil className="h-3.5 w-3.5" />
                </button>
              </div>
            ) : (
              <form
                className="flex flex-wrap items-center gap-1.5"
                onSubmit={(e) => {
                  e.preventDefault();
                  act("name", { name: naming.trim() || null }, naming.trim() ? "Renamed." : "Back to the raid's name.").then(() => setNaming(null));
                }}
              >
                <input
                  className="input h-8 w-60 max-w-full text-sm"
                  value={naming}
                  maxLength={60}
                  autoFocus
                  placeholder={night.zone_name ?? "Raid night"}
                  aria-label="Name of this raid night"
                  onChange={(e) => setNaming(e.target.value)}
                  onKeyDown={(e) => e.key === "Escape" && setNaming(null)}
                />
                <Button type="submit" variant="primary" icon={<Check className="h-3.5 w-3.5" />} loading={busy === "name"}>
                  Save
                </Button>
                <Button type="button" onClick={() => setNaming(null)}>
                  Cancel
                </Button>
                <span className="w-full text-2xs text-faint">Shown in Discord and here. Leave empty for the raid's own name.</span>
              </form>
            )}
            <div className="mt-1 flex flex-wrap gap-1.5">
              <Badge tone={KIND_TONE[night.kind]}>{KIND_LABEL[night.kind]}</Badge>
              <Badge tone={STATUS_TONE[night.status]}>{STATUS_LABEL[night.status]}</Badge>
            </div>
          </div>
          {night.message_url && (
            <a href={night.message_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-2xs text-gold hover:underline">
              In Discord <ExternalLink className="h-3 w-3" />
            </a>
          )}
        </header>
        <div className="space-y-3 px-4 py-3.5 md:px-5">
          <div className="flex flex-wrap items-center gap-2">
            <Segmented
              label="Tag"
              value={night.kind === "untagged" ? ("" as never) : (night.kind as "main" | "alt" | "other")}
              options={TAGS}
              onChange={(kind) => kind !== night.kind && act("tag", { kind }, `Tagged ${KIND_LABEL[kind].toLowerCase()}.`)}
            />
            {night.status === "open" && night.kind !== "untagged" && (
              <Button variant="ghost" icon={<Undo2 className="h-3.5 w-3.5" />} onClick={() => act("reset")} loading={busy === "reset"}>
                Reset
              </Button>
            )}
            <span className="ml-auto flex flex-wrap gap-2">
              {canFinish && (
                <Button variant="primary" icon={<CheckCircle2 className="h-4 w-4" />} onClick={() => act("finish", undefined, "Finished.")} loading={busy === "finish"}>
                  Finish raid
                </Button>
              )}
              {canSummarize && !night.summary_url && (
                <Button icon={<Send className="h-3.5 w-3.5" />} onClick={() => act("summary", undefined, "Raid summary posted.")} loading={busy === "summary"}>
                  Post raid summary
                </Button>
              )}
              {night.status === "processed" && (
                <Button icon={<RefreshCw className="h-3.5 w-3.5" />} onClick={() => act("recount", undefined, "Read again.")} loading={busy === "recount"}>
                  Read logs again
                </Button>
              )}
            </span>
          </div>
          <p className="text-2xs text-faint">
            {night.status === "open" && night.kind === "untagged" && `Tag it, or it's closed at ${list.cutoff}. `}
            {night.status === "open" && night.kind === "other" && `It's closed at ${list.cutoff}; "Other" raids aren't finished. `}
            {canFinish &&
              (cutoffPassed
                ? "Its finish time has passed; it's finished on the next check, or click Finish raid. "
                : list.finish_when_over && list.idle_minutes > 0
                  ? `Finishes on its own when its logs have had nothing new for ${list.idle_minutes} minutes, at ${list.cutoff} (${list.timezone}) at the latest. `
                  : `Finishes on its own at ${list.cutoff} (${list.timezone}), or click Finish raid when the raid is over. `)}
            {night.tagged_by_bot && night.kind !== "untagged" && "Tagged by the bot from the raid and its start time; change it if it guessed wrong. "}
            {night.status === "closed" && "Closed at the cutoff without a raid tag. Tag it to open it again. "}
            {night.status === "processed" &&
              `Finished ${night.processed_by ? `by ${night.processed_by}` : "automatically"}${night.processed_at ? ` ${timeAgo(night.processed_at, now)}` : ""}. ` +
                (night.kind === "main" ? "Counts for attendance. " : "Doesn't count for attendance. ")}
          </p>
          {canSummarize && (
            <p className="text-2xs text-muted">
              {night.summary_url ? (
                <>
                  Raid summary posted{night.summary_at ? ` ${timeAgo(night.summary_at, now)}` : ""}.{" "}
                  <a href={night.summary_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-gold hover:underline">
                    Open it in Discord <ExternalLink className="h-3 w-3" />
                  </a>
                </>
              ) : night.after === "prompt" ? (
                "No raid summary yet: moderators got the button to post it with the loot, or post it from here and add the loot afterwards with its 🎁 button."
              ) : (
                "No raid summary yet. Post it from here and add the loot afterwards with the 🎁 button on it."
              )}
            </p>
          )}
          {canSummarize && !night.summary_url && night.summary_error && (
            <p className="text-2xs text-crimson">The bot couldn't post it: {night.summary_error}</p>
          )}
          {canSummarize && night.summary_url && night.summary_error && (
            <p className="text-2xs text-warn">
              {night.summary_error}{" "}
              <SettingsLink to="/settings?group=raid_summary#forum-tags" className="text-gold hover:underline">Check the forum tags</SettingsLink>
            </p>
          )}
          {night.status === "open" && night.kind === "untagged" && night.suggestion && (
            <Suggestion night={night} list={list} busy={busy === "tag"} onTag={(kind) => act("tag", { kind }, `Tagged ${KIND_LABEL[kind].toLowerCase()}.`)} />
          )}
          {night.status === "open" && (night.ended_at || night.last_activity) && (
            <p className="text-2xs text-muted">
              {night.ended_at
                ? `Looks over: nothing new in its logs since ${time(night.ended_at)}.`
                : `Last event in its logs ${timeAgo(night.last_activity!, now)}.`}
            </p>
          )}
          {night.players_error && <p className="text-2xs text-crimson">{night.players_error}</p>}
        </div>
      </section>

      <section className="card">
        <header className="flex items-center gap-2 border-b border-line px-4 py-3 md:px-5">
          <span className="label">Logs</span>
          <Badge>{night.reports.length}</Badge>
          <Button variant="ghost" className="ml-auto" icon={<Plus className="h-3.5 w-3.5" />} onClick={() => setAdding(true)}>
            Add a log
          </Button>
        </header>
        <ul className="divide-y divide-line">
          {night.reports.map((r) => {
            const live = !r.log_end || r.log_end === r.log_start;
            return (
              <li key={r.code} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2.5 md:px-5">
                <FileText className="h-4 w-4 shrink-0 text-faint" />
                <div className="min-w-0 flex-1">
                  <a href={r.url} target="_blank" rel="noreferrer" className="font-medium hover:text-gold hover:underline">
                    {r.title || r.code}
                  </a>
                  {night.primary_code === r.code && night.reports.length > 1 && <Badge tone="gold" className="ml-2">most kills</Badge>}
                  {r.split && (
                    <Badge className="ml-2">{r.zone_name ?? "this raid"} part</Badge>
                  )}
                  <div className="text-2xs text-faint">
                    {r.owner ? `Logged by ${r.owner}` : r.added_by ? `Added by ${r.added_by}` : "From the WarcraftLogs channel"}
                    {r.start && ` · ${time(r.start)}`}
                    {r.end && !live && `–${time(r.end)}`}
                    {r.zone_name && r.zone_name !== night.zone_name && ` · ${r.zone_name}`}
                    {r.fights > 0 && ` · ${r.fights} ${r.fights === 1 ? "fight" : "fights"}`}
                    {r.split && " · the log's other raids are on their own raid nights"}
                  </div>
                </div>
                {live && night.status === "open" && <Badge tone="info">live</Badge>}
                <span className="flex gap-1">
                  <button type="button" className="rounded p-1.5 text-faint hover:bg-raised hover:text-fg" title="Move to another raid night" aria-label={`Move ${r.title || r.code}`} onClick={() => setMoving(r.code)}>
                    <MoveRight className="h-4 w-4" />
                  </button>
                  <button type="button" className="rounded p-1.5 text-faint hover:bg-raised hover:text-crimson" title="Remove" aria-label={`Remove ${r.title || r.code}`} onClick={() => setRemoving(r.code)}>
                    <Trash2 className="h-4 w-4" />
                  </button>
                </span>
              </li>
            );
          })}
        </ul>
      </section>

      {night.kind === "main" && night.excused.length > 0 && (
        <section className="card">
          <header className="flex items-center gap-2 border-b border-line px-4 py-3 md:px-5">
            <span className="label">Excused</span>
            <Badge>{night.excused.length}</Badge>
          </header>
          <ul className="divide-y divide-line">
            {night.excused.map((e) => (
              <li key={e.member.id} className="flex items-center gap-3 px-4 py-2 md:px-5">
                <span className="font-medium">{e.member.name ?? "Left the server"}</span>
                <span className="min-w-0 flex-1 truncate text-2xs text-faint">{e.reason}</span>
                <button type="button" className="rounded p-1 text-faint hover:text-crimson" aria-label={`Take back ${e.member.name}'s excusal`} onClick={() => unexcuse(e.member.id)}>
                  <X className="h-4 w-4" />
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}

      {night.status === "processed" && (
        <section className="card">
          <header className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3 md:px-5">
            <span className="label">In the boss kills</span>
            <Badge>{night.player_list.length}</Badge>
            {night.players_at && <span className="ml-auto text-2xs text-faint">read {shortDateTime(night.players_at, now)}</span>}
          </header>
          {night.player_list.length === 0 ? (
            <p className="px-4 py-3 text-faint md:px-5">Nobody: the logs have no boss kills.</p>
          ) : (
            <ul className="grid grid-cols-1 gap-x-6 px-4 py-2 sm:grid-cols-2 md:px-5">
              {night.player_list.map((p) => (
                <li key={p.name} className="flex items-center gap-2 py-1">
                  <span className="min-w-0 truncate font-medium" style={{ color: classColor(night.classes, p.class_id) }}>{p.name}</span>
                  <span className="text-2xs tabular-nums text-faint">{p.kills} kill{p.kills === 1 ? "" : "s"}</span>
                  <span className="ml-auto truncate text-2xs">
                    {p.member ? <span className="text-muted">{p.member.name ?? "left the server"}</span> : <span className="text-faint">not linked</span>}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      <AddLogDialog open={adding} onClose={() => setAdding(false)} nightId={night.id} onAdded={() => { load(); onChanged(); }} />
      <MoveDialog code={moving} from={night} nights={list.nights} onClose={() => setMoving(null)} onMoved={(to) => { onChanged(); navigate(`/raids/${to}`); }} />
      <Dialog
        open={removing !== null}
        onClose={() => setRemoving(null)}
        busy={busy === "remove"}
        title="Remove this log?"
        actions={
          <>
            <Button variant="ghost" onClick={() => setRemoving(null)} disabled={busy === "remove"}>Cancel</Button>
            <Button variant="danger" onClick={remove} loading={busy === "remove"}>Remove</Button>
          </>
        }
      >
        <p className="text-muted">
          {removingReport?.split
            ? `Only the log's ${removingReport.zone_name ?? "raid"} part is taken off this raid night; it stays on its other raid nights (and on WarcraftLogs).`
            : "The log is taken off this raid night (it stays on WarcraftLogs)."}{" "}
          {night.reports.length === 1 ? "It's the night's only log, so the raid night goes too." : "Read the logs again afterwards to update the players."}
        </p>
      </Dialog>
    </div>
  );
}

export default function RaidsPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const selected = id ? Number(id) : null;
  const [list, setList] = useState<RaidList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [filter, setFilter] = useState<"all" | "main" | "open">("all");

  const load = useCallback(() => {
    api
      .get<RaidList>("/api/raids")
      .then((r) => {
        setList(r);
        setError(null);
      })
      .catch((e) => setError(message(e, "Couldn't load the raids")));
  }, []);
  useEffect(load, [load]);
  const { subscribe } = useLive();
  useEffect(() => subscribe((e) => e.type === "raids.changed" && load()), [subscribe, load]);

  const shown = useMemo(
    () => (list?.nights ?? []).filter((n) => filter === "all" || (filter === "main" ? n.kind === "main" : n.status === "open")),
    [list, filter],
  );

  return (
    <>
      <SectionHeader
        eyebrow="Raids"
        title="Raid nights"
        description="Every WarcraftLogs log, grouped per raid. Tag a raid, finish it, and fix logs that ended up on the wrong night."
        actions={
          list && (
            <>
              <Link to="/raids/message-layout" className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-line bg-raised/60 px-3.5 text-[13px] font-medium transition hover:border-faint hover:bg-raised">
                <LayoutList className="h-4 w-4" /> Message layout
              </Link>
              <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => setAdding(true)}>
                Add a log
              </Button>
            </>
          )
        }
      />
      {error ? (
        <div className="card">
          <EmptyState icon={<CalendarDays className="h-6 w-6" />} title="Raids aren't available">{error}</EmptyState>
        </div>
      ) : !list ? (
        <Skeleton className="h-96" />
      ) : (
        <>
          {(!list.wcl_ready || !list.source_channel || !list.repost_channel || (list.auto_tag !== "off" && list.main_days.length === 0)) && (
            <div className="card mb-4 space-y-1 px-4 py-3 text-xs md:px-5">
              {!list.wcl_ready && (
                <p className="text-crimson">
                  WarcraftLogs isn't set up, so logs can't be read.{" "}
                  <SettingsLink to="/settings?group=api_keys" className="text-gold hover:underline">Add the key</SettingsLink>
                </p>
              )}
              {!list.source_channel && (
                <p className="text-muted">
                  No WarcraftLogs channel is set, so new logs aren't picked up by themselves; add them here.{" "}
                  <SettingsLink to="/settings?group=raid_logs#RAID_LOGS_CHANNEL_ID" className="text-gold hover:underline">Set the channel</SettingsLink>
                </p>
              )}
              {list.auto_tag !== "off" && list.main_days.length === 0 && (
                <p className="text-muted">
                  Set the days of your main raids, so the bot can tell main raids from alt raids.{" "}
                  <SettingsLink to="/settings?group=raid_logs#RAID_MAIN_DAYS" className="text-gold hover:underline">Set the days</SettingsLink>
                </p>
              )}
              {!list.repost_channel && (
                <p className="text-muted">
                  No raid-log channel is set, so raids get no message with buttons in Discord.{" "}
                  <SettingsLink to="/settings?group=raid_logs#RAID_LOGS_REPOST_CHANNEL_ID" className="text-gold hover:underline">Set the channel</SettingsLink>
                </p>
              )}
            </div>
          )}
          <div className="grid gap-4 lg:grid-cols-[minmax(0,22rem)_minmax(0,1fr)]">
            <section className={cx("card self-start", selected !== null && "hidden lg:block")}>
              <header className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3 md:px-5">
                <Segmented
                  label="Show"
                  value={filter}
                  options={[["all", "All"], ["main", "Main raids"], ["open", "Open"]] as const}
                  onChange={setFilter}
                />
              </header>
              {shown.length === 0 ? (
                <p className="px-4 py-6 text-center text-faint md:px-5">
                  {list.nights.length === 0
                    ? "No raids yet. They appear when a log is started on WarcraftLogs, or add one."
                    : "No raid nights to show here."}
                </p>
              ) : (
                <nav className="divide-y divide-line" aria-label="Raid nights">
                  {shown.map((n) => (
                    <NightRow key={n.id} night={n} active={n.id === selected} />
                  ))}
                </nav>
              )}
            </section>
            {selected !== null ? (
              <NightDetail key={selected} id={selected} list={list} onChanged={load} />
            ) : (
              <div className="card hidden self-start lg:block">
                <EmptyState icon={<CalendarDays className="h-6 w-6" />} title="Pick a raid night">
                  Logs of the same raid started close together are put on one raid night. Raids tagged main or alt are finished{" "}
                  {list.finish_when_over && list.idle_minutes > 0 ? "when they're over, or" : ""} at {list.cutoff} ({list.timezone}) if nobody
                  finished them before.
                </EmptyState>
              </div>
            )}
          </div>
        </>
      )}
      <AddLogDialog open={adding} onClose={() => setAdding(false)} onAdded={(n) => { load(); navigate(`/raids/${n.id}`); }} />
    </>
  );
}
