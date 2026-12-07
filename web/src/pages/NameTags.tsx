// Name tags (webapi/name_tags_api.py, name_tags.py): members with the
// Regular role carry a tag like <R> in front of their server name. The bot
// keeps it up to date when the role changes; this page lists everyone whose
// name doesn't match their role (Regulars from before, tags added by hand)
// and renames the members a moderator picks.
import { useCallback, useEffect, useMemo, useState } from "react";
import { ArrowRight, RefreshCw, Tag } from "lucide-react";
import { ApiError, api, type NameTagEntry, type NameTagsOverview, type NameTagsRenameResult } from "../lib/api";
import { Avatar } from "../components/Audit";
import { SettingsLink } from "../components/SettingsLink";
import { useToast } from "../components/Toast";
import { Badge, Button, Dialog, EmptyState, SectionHeader, Skeleton, StatTile, cx } from "../components/ui";

type Picked = Set<string>;

function PickList({
  title,
  hint,
  empty,
  entries,
  picked,
  onChange,
}: {
  title: string;
  hint: string;
  empty: string;
  entries: NameTagEntry[];
  picked: Picked;
  onChange: (next: Picked) => void;
}) {
  const renamable = entries.filter((e) => !e.problem);
  const allPicked = renamable.length > 0 && renamable.every((e) => picked.has(e.id));
  const toggle = (id: string) => {
    const next = new Set(picked);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    onChange(next);
  };
  return (
    <section className="card">
      <header className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-line px-4 py-3 md:px-5">
        <label className="flex items-center gap-2">
          <input
            type="checkbox"
            className="h-4 w-4 accent-gold"
            checked={allPicked}
            disabled={!renamable.length}
            onChange={() => onChange(allPicked ? new Set() : new Set(renamable.map((e) => e.id)))}
            aria-label={`Select everyone in ${title}`}
          />
          <span className="label">{title}</span>
          <Badge tone={entries.length ? "gold" : "neutral"}>{entries.length}</Badge>
        </label>
        {picked.size > 0 && <span className="text-2xs text-gold">{picked.size} selected</span>}
        <p className="w-full text-2xs text-faint">{hint}</p>
      </header>
      {entries.length === 0 ? (
        <p className="px-4 py-3 text-faint md:px-5">{empty}</p>
      ) : (
        <ul className="divide-y divide-line">
          {entries.map((e) => (
            <li key={e.id}>
              <label className={cx("flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2 md:px-5", e.problem ? "opacity-70" : "cursor-pointer hover:bg-raised/40")}>
                <input type="checkbox" className="h-4 w-4 accent-gold" checked={picked.has(e.id)} disabled={!!e.problem} onChange={() => toggle(e.id)} aria-label={`Rename ${e.name}`} />
                <span className="inline-flex min-w-0 items-center gap-2">
                  <Avatar url={e.avatar_url} name={e.name} />
                  <span className="truncate">{e.name}</span>
                  {e.username !== e.name && <span className="hidden truncate text-2xs text-faint sm:inline">@{e.username}</span>}
                </span>
                <ArrowRight className="h-3.5 w-3.5 shrink-0 text-faint" aria-label="becomes" />
                <span className="min-w-0 truncate font-medium text-fg">{e.new_name}</span>
                {e.shortened && <Badge tone="warn">shortened to fit</Badge>}
                {e.problem && <span className="w-full pl-7 text-2xs text-crimson">{e.problem}</span>}
              </label>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export default function NameTagsPage() {
  const toast = useToast();
  const [overview, setOverview] = useState<NameTagsOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [add, setAdd] = useState<Picked>(new Set());
  const [remove, setRemove] = useState<Picked>(new Set());
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<NameTagsRenameResult["failed"]>([]);

  const load = useCallback(() => {
    setLoading(true);
    api
      .get<NameTagsOverview>("/api/name-tags")
      .then((r) => {
        setOverview(r);
        setError(null);
        // Keep only picks that are still in the lists.
        const ids = (list?: NameTagEntry[]) => new Set((list ?? []).filter((e) => !e.problem).map((e) => e.id));
        const stillMissing = ids(r.missing);
        const stillStale = ids(r.stale);
        setAdd((p) => new Set([...p].filter((id) => stillMissing.has(id))));
        setRemove((p) => new Set([...p].filter((id) => stillStale.has(id))));
      })
      .catch((e) => setError(e instanceof ApiError ? e.message : "Couldn't load the name tags"))
      .finally(() => setLoading(false));
  }, []);
  useEffect(load, [load]);

  const total = add.size + remove.size;
  const summary = useMemo(() => {
    const parts = [];
    if (add.size) parts.push(`add ${overview?.tag ?? "the tag"} to ${add.size} member${add.size === 1 ? "" : "s"}`);
    if (remove.size) parts.push(`remove it from ${remove.size} member${remove.size === 1 ? "" : "s"}`);
    return parts.join(" and ");
  }, [add, remove, overview]);

  const apply = async () => {
    setBusy(true);
    try {
      const r = await api.post<{ added: NameTagsRenameResult; removed: NameTagsRenameResult }>("/api/name-tags/apply", { add: [...add], remove: [...remove] });
      const renamed = r.added.renamed.length + r.removed.renamed.length;
      const problems = [...r.added.failed, ...r.removed.failed];
      setFailed(problems);
      toast(problems.length ? "error" : "ok", `Renamed ${renamed} member${renamed === 1 ? "" : "s"}${problems.length ? `; ${problems.length} couldn't be renamed (listed on the page)` : ""}.`);
      setAdd(new Set());
      setRemove(new Set());
      setConfirming(false);
      load();
    } catch (e) {
      toast("error", e instanceof ApiError ? e.message : "Couldn't rename");
    } finally {
      setBusy(false);
    }
  };

  const tag = overview?.tag || "<R>";

  return (
    <>
      <SectionHeader
        eyebrow="Members"
        title="Name tags"
        description={`Members with the Regular role carry ${tag} in front of their server name. The bot adds and removes it when the role changes; fix everyone else here.`}
        actions={
          <Button icon={<RefreshCw className={cx("h-3.5 w-3.5", loading && "animate-spin")} />} onClick={load} disabled={loading}>
            Scan again
          </Button>
        }
      />
      {error ? (
        <div className="card">
          <EmptyState icon={<Tag className="h-6 w-6" />} title="Name tags aren't available">
            {error}
          </EmptyState>
        </div>
      ) : !overview ? (
        <Skeleton className="h-64" />
      ) : overview.problem ? (
        <div className="card">
          <EmptyState icon={<Tag className="h-6 w-6" />} title="Name tags aren't set up">
            {overview.problem}{" "}
            <SettingsLink to="/settings?group=name_tags#NAME_TAG_PREFIX" className="text-gold hover:underline">
              Open the settings
            </SettingsLink>
          </EmptyState>
        </div>
      ) : (
        <div className="space-y-5">
          <div className="card flex flex-wrap items-center gap-x-5 gap-y-1 px-4 py-3 text-xs text-muted md:px-5">
            <span>
              Tag <span className="font-medium text-fg">{overview.tag}</span>
            </span>
            <span>
              Role <span className="text-fg">@{overview.role?.name}</span>
            </span>
            <span>
              Added when someone becomes Regular: <span className={overview.auto_add ? "text-ok" : "text-faint"}>{overview.auto_add ? "on" : "off"}</span>
            </span>
            <span>
              Removed when they stop: <span className={overview.auto_remove ? "text-ok" : "text-faint"}>{overview.auto_remove ? "on" : "off"}</span>
            </span>
            <SettingsLink to="/settings?group=name_tags#NAME_TAG_PREFIX" className="text-gold hover:underline">
              Change
            </SettingsLink>
            {!overview.can_manage_nicknames && <span className="w-full text-crimson">The bot needs the Manage Nicknames permission to rename anyone.</span>}
          </div>

          <div className="grid grid-cols-3 gap-2 sm:gap-3">
            <StatTile value={overview.missing?.length ?? 0} label="Regulars without the tag" tone={overview.missing?.length ? "gold" : undefined} />
            <StatTile value={overview.stale?.length ?? 0} label="Tagged, not Regular" tone={overview.stale?.length ? "warn" : undefined} />
            <StatTile value={overview.tagged ?? 0} label="Regulars with the tag" tone="ok" />
          </div>

          {failed.length > 0 && (
            <section className="card border-crimson/30">
              <header className="flex items-center gap-2 border-b border-line px-4 py-3 md:px-5">
                <span className="label text-crimson">Couldn't rename</span>
                <button type="button" className="ml-auto text-2xs text-faint hover:text-fg" onClick={() => setFailed([])}>
                  Dismiss
                </button>
              </header>
              <ul className="divide-y divide-line">
                {failed.map((f) => (
                  <li key={f.id} className="px-4 py-2 md:px-5">
                    <span className="font-medium">{f.name ?? `account ${f.id}`}</span> <span className="text-xs text-muted">{f.problem}</span>
                  </li>
                ))}
              </ul>
            </section>
          )}

          <PickList
            title="Regulars without the tag"
            hint={`Pick whose name gets ${overview.tag} in front of it.`}
            empty="Every Regular has the tag."
            entries={overview.missing ?? []}
            picked={add}
            onChange={setAdd}
          />
          <PickList
            title="Tagged, but not Regular"
            hint="Their name starts with the tag, but they don't have the Regular role. Pick whose tag comes off."
            empty="Nobody has the tag without the role."
            entries={overview.stale ?? []}
            picked={remove}
            onChange={setRemove}
          />
        </div>
      )}

      {total > 0 && (
        <div className="card sticky bottom-3 z-20 mt-5 flex flex-wrap items-center gap-3 border-gold/40 bg-surface/95 px-4 py-3 shadow-2xl shadow-black/50 backdrop-blur md:px-5">
          <span className="text-xs text-muted">
            {total} selected: {summary}.
          </span>
          <Button variant="ghost" className="ml-auto" onClick={() => { setAdd(new Set()); setRemove(new Set()); }}>
            Clear
          </Button>
          <Button variant="primary" icon={<Tag className="h-4 w-4" />} onClick={() => setConfirming(true)}>
            Rename {total}
          </Button>
        </div>
      )}

      <Dialog
        open={confirming}
        onClose={() => setConfirming(false)}
        busy={busy}
        title={`Rename ${total} member${total === 1 ? "" : "s"}?`}
        actions={
          <>
            <Button variant="ghost" onClick={() => setConfirming(false)} disabled={busy}>
              Cancel
            </Button>
            <Button variant="primary" onClick={apply} loading={busy}>
              Rename
            </Button>
          </>
        }
      >
        <p className="text-muted">
          The bot will {summary}. Their Discord server name changes for everyone; it can take a few seconds per member.
        </p>
      </Dialog>
    </>
  );
}
