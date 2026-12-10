// Top of the Raid summaries settings: which forum tag each summary gets
// (forum_tags.py, webapi/forum_tags_api.py). Per summary tag a dropdown of
// the forum's own tags, or "match by name"; and a button to let the bot
// create the tags the forum lacks.
import { useEffect, useState } from "react";
import { AlertTriangle, Check, Plus, Tags } from "lucide-react";
import { ApiError, api } from "../lib/api";
import { useLive } from "../lib/live";
import { useToast } from "./Toast";
import { Badge, Button } from "./ui";

interface Slot {
  id: string;
  group: "type" | "clear" | "raid";
  label: string;
  /** The name it's found by (or created with) when no tag is picked. */
  name: string;
  tag: { id: string; name: string; how: "picked" | "earlier" | "name" } | null;
  picked: string | null;
}

interface ForumTags {
  forum: { id: string; name: string } | null;
  tags: { id: string; name: string; emoji: string | null }[];
  slots: Slot[];
  problem: string | null;
  room: number;
  create: boolean;
}

const HOW = { picked: "", earlier: "(saved before)", name: "(found by its name)" } as const;

const GROUPS: [Slot["group"], string][] = [
  ["raid", "Raid"],
  ["clear", "Full clear or progress"],
  ["type", "Main or alt raid"],
];

export function ForumTagsPanel() {
  const [data, setData] = useState<ForumTags | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const toast = useToast();
  const { subscribe } = useLive();

  const load = () => api.get<ForumTags>("/api/raid-summary/forum-tags").then(setData).catch(() => setData(null));
  useEffect(() => {
    load();
    return subscribe((e) => e.type === "settings.changed" && load());
  }, [subscribe]); // eslint-disable-line react-hooks/exhaustive-deps

  const pick = async (slot: Slot, tagId: string) => {
    setBusy(slot.id);
    try {
      setData(await api.post<ForumTags>("/api/raid-summary/forum-tags", { slot: slot.id, tag_id: tagId || null }));
    } catch (e) {
      toast("error", e instanceof ApiError ? e.message : "Couldn't save the tag");
    } finally {
      setBusy(null);
    }
  };

  const create = async () => {
    setBusy("create");
    try {
      const r = await api.post<ForumTags & { created: string[]; skipped: string[] }>("/api/raid-summary/forum-tags/create");
      setData(r);
      if (r.skipped.length) toast("error", `No room in the forum for ${r.skipped.join(", ")}: Discord allows 20 tags.`);
      else toast("ok", r.created.length ? `Created ${r.created.join(", ")}.` : "Nothing was missing.");
    } catch (e) {
      toast("error", e instanceof ApiError ? e.message : "Couldn't create the tags");
    } finally {
      setBusy(null);
    }
  };

  if (!data) return null;
  if (!data.forum) {
    return (
      <div id="forum-tags" className="card mb-4 flex items-center gap-3 p-4 text-muted">
        <Tags className="h-4 w-4 shrink-0 text-faint" /> Set the summary forum below to choose its tags.
      </div>
    );
  }
  const missing = data.slots.filter((s) => !s.tag).length;
  return (
    <section id="forum-tags" className="card mb-4 scroll-mt-24">
      <header className="flex flex-wrap items-center gap-3 border-b border-line px-4 py-3 md:px-5">
        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-gold/30 bg-gold/10 text-gold">
          <Tags className="h-4 w-4" />
        </div>
        <div className="min-w-0 flex-1">
          <h3 className="font-semibold">Forum tags</h3>
          <p className="text-2xs text-muted">
            The tags each summary in #{data.forum.name} gets. "Automatic" finds the tag by its name, so it's lost when the
            tag is renamed in Discord; pick the tag to keep it.
          </p>
        </div>
        {missing > 0 && (
          <Button size="sm" icon={<Plus className="h-3.5 w-3.5" />} onClick={create} loading={busy === "create"} disabled={!!data.problem || data.room === 0}>
            Create {missing} missing
          </Button>
        )}
      </header>
      {(data.problem || (missing > 0 && data.room < missing)) && (
        <p className="flex items-start gap-1.5 border-b border-line px-4 py-2 text-xs text-warn md:px-5">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          {data.problem ?? `The forum has room for ${data.room} more tag${data.room === 1 ? "" : "s"} (Discord allows 20). Remove an old raid's tag in the forum's settings.`}
        </p>
      )}
      <div className="divide-y divide-line">
        {GROUPS.map(([group, title]) => {
          const rows = data.slots.filter((s) => s.group === group);
          if (rows.length === 0) return null;
          return (
            <div key={group} className="px-4 py-3 md:px-5">
              <div className="label mb-2">{title}</div>
              <div className="space-y-2">
                {rows.map((s) => (
                  <div key={s.id} className="grid items-center gap-x-3 gap-y-1 sm:grid-cols-[minmax(0,12rem)_minmax(0,16rem)_minmax(0,1fr)]">
                    <span className="truncate font-medium">{s.label}</span>
                    <select className="input w-full" value={s.picked ?? ""} disabled={busy === s.id} onChange={(e) => pick(s, e.target.value)} aria-label={`Forum tag for ${s.label}`}>
                      <option value="">Automatic</option>
                      {data.tags.map((t) => (
                        <option key={t.id} value={t.id}>
                          {t.emoji ? `${t.emoji} ` : ""}
                          {t.name}
                        </option>
                      ))}
                    </select>
                    <span className="text-2xs">
                      {s.tag ? (
                        <span className="inline-flex flex-wrap items-center gap-1">
                          <Check className="h-3.5 w-3.5 text-ok" /> <span className="text-ok">{s.tag.name}</span>
                          {s.tag.how !== "picked" && <span className="text-faint">{HOW[s.tag.how]}</span>}
                        </span>
                      ) : (
                        <span className="inline-flex flex-wrap items-center gap-1.5">
                          <Badge tone="warn">no tag in the forum</Badge>
                          <span className="text-faint">looked for "{s.name}"</span>
                        </span>
                      )}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          );
        })}
      </div>
      <p className="border-t border-line px-4 py-2 text-2xs text-faint md:px-5">
        {data.create
          ? "Missing tags are also created by the bot before a summary is posted, and every hour for the raids that count."
          : "The bot doesn't create missing tags by itself (see the setting below); a summary is posted without them."}
      </p>
    </section>
  );
}
