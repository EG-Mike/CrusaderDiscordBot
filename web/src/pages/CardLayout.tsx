// Card layout (webapi/card_layout_api.py, card_layout.py): which sections the
// application card in Discord (and /lookup) shows, in which order and with
// which options, with a live preview of a real application drawn by the
// server's own card code.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowDown, ArrowLeft, ArrowUp, LayoutList, RotateCcw, Save } from "lucide-react";
import { ApiError, api } from "../lib/api";
import { useToast } from "../components/Toast";
import { Badge, Button, EmptyState, SectionHeader, Skeleton, Toggle } from "../components/ui";
import { MessageFrame } from "../components/DiscordPreview";
import { DiscordMarkdown } from "../lib/discordMarkdown";

interface LayoutOption {
  key: string;
  label: string;
  help: string;
  default: boolean | string;
  kind: "bool" | "text";
}

interface SectionInfo {
  id: string;
  label: string;
  help: string;
  lookup: boolean;
  options: LayoutOption[];
}

interface LayoutEntry {
  id: string;
  show: boolean;
  divider: boolean;
  options: Record<string, boolean | string>;
}

interface LayoutConfig {
  layout: LayoutEntry[];
  default: LayoutEntry[];
  sections: SectionInfo[];
  applications: { id: string; character: string; status: string }[];
}

interface CardPreview {
  accent: string;
  portrait: string | null;
  header: string;
  blocks: { id: string; divider: boolean; text?: string; images?: string[] }[];
  buttons: string[];
  length: number;
  limit: number;
}

const BUTTON_STYLES: Record<string, string> = {
  Approve: "bg-[#248046] text-white",
  Deny: "bg-[#da373c] text-white",
};

function Preview({ card }: { card: CardPreview }) {
  return (
    <MessageFrame>
      <div className="overflow-hidden rounded-lg border border-[#3f4147] bg-[#2b2d31]" style={{ borderLeft: `4px solid ${card.accent}` }}>
        <div className="space-y-2 p-4">
          <div className="flex items-start gap-3">
            <div className="min-w-0 flex-1">
              <DiscordMarkdown text={card.header} />
            </div>
            {card.portrait && <img src={card.portrait} alt="" className="h-20 w-20 shrink-0 rounded-md object-cover" />}
          </div>
          {card.blocks.map((b, i) => (
            <div key={`${b.id}-${i}`}>
              {b.divider && <hr className="my-3 border-[#3f4147]" />}
              {b.images ? (
                <div className="grid grid-cols-2 gap-1">
                  {b.images.map((url) => (
                    <img key={url} src={url} alt="" className="aspect-video w-full rounded object-cover" loading="lazy" />
                  ))}
                </div>
              ) : (
                <DiscordMarkdown text={b.text ?? ""} />
              )}
            </div>
          ))}
        </div>
      </div>
      <div className="mt-2 flex flex-wrap gap-2">
        {card.buttons.map((label) => (
          <span key={label} className={`rounded px-3 py-1 text-sm font-medium ${BUTTON_STYLES[label] ?? "bg-[#4e5058] text-white"}`}>
            {label}
          </span>
        ))}
      </div>
    </MessageFrame>
  );
}

export default function CardLayoutPage() {
  const toast = useToast();
  const [config, setConfig] = useState<LayoutConfig | null>(null);
  const [layout, setLayout] = useState<LayoutEntry[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [applicationId, setApplicationId] = useState<string>("");
  const [card, setCard] = useState<CardPreview | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const previewSeq = useRef(0);

  useEffect(() => {
    api
      .get<LayoutConfig>("/api/applications/card-layout")
      .then((c) => {
        setConfig(c);
        setLayout(c.layout);
        setApplicationId(c.applications[0]?.id ?? "");
      })
      .catch((e) => setError(e instanceof ApiError ? e.message : "Couldn't load the layout"));
  }, []);

  // Redraw the preview shortly after each change; only the newest answer counts.
  useEffect(() => {
    if (!config || !applicationId || layout.length === 0) return;
    const seq = ++previewSeq.current;
    const timer = window.setTimeout(() => {
      api
        .post<CardPreview>("/api/applications/card-layout/preview", { layout, application_id: applicationId })
        .then((c) => {
          if (seq === previewSeq.current) {
            setCard(c);
            setPreviewError(null);
          }
        })
        .catch((e) => seq === previewSeq.current && setPreviewError(e instanceof ApiError ? e.message : "Couldn't draw the preview"));
    }, 250);
    return () => window.clearTimeout(timer);
  }, [config, layout, applicationId]);

  const info = useMemo(() => new Map((config?.sections ?? []).map((s) => [s.id, s])), [config]);
  const dirty = config !== null && JSON.stringify(layout) !== JSON.stringify(config.layout);

  useEffect(() => {
    if (!dirty) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [dirty]);

  const update = useCallback((index: number, change: Partial<LayoutEntry>) => {
    setLayout((l) => l.map((e, i) => (i === index ? { ...e, ...change } : e)));
  }, []);
  const setOption = (index: number, key: string, value: boolean | string) =>
    setLayout((l) => l.map((e, i) => (i === index ? { ...e, options: { ...e.options, [key]: value } } : e)));
  const move = (index: number, by: -1 | 1) =>
    setLayout((l) => {
      const next = [...l];
      [next[index], next[index + by]] = [next[index + by], next[index]];
      return next;
    });

  const save = async (reset = false) => {
    setBusy(true);
    try {
      const r = await api.put<{ layout: LayoutEntry[] }>("/api/applications/card-layout", reset ? { reset: true } : { layout });
      setConfig((c) => c && { ...c, layout: r.layout });
      setLayout(r.layout);
      toast("ok", reset ? "Back to the default layout." : "Saved. New cards use it; posted cards change when they're next edited.");
    } catch (e) {
      toast("error", e instanceof ApiError ? e.message : "Couldn't save");
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <Link to="/applications" className="mb-3 inline-flex items-center gap-1 text-xs text-muted hover:text-fg">
        <ArrowLeft className="h-3.5 w-3.5" /> Applications
      </Link>
      <SectionHeader
        eyebrow="Applications"
        title="Card layout"
        description="What the application card in Discord shows and in which order. The portrait and name are always at the top and the buttons at the bottom. /lookup uses the same layout, without what belongs to an application."
        actions={
          <>
            <Button icon={<RotateCcw className="h-3.5 w-3.5" />} onClick={() => save(true)} disabled={busy || !config}>
              Reset to default
            </Button>
            <Button variant="primary" icon={<Save className="h-3.5 w-3.5" />} onClick={() => save()} loading={busy} disabled={!dirty}>
              Save
            </Button>
          </>
        }
      />

      {error ? (
        <div className="card">
          <EmptyState icon={<LayoutList className="h-6 w-6" />} title="Couldn't load">
            {error}
          </EmptyState>
        </div>
      ) : !config ? (
        <Skeleton className="h-64" />
      ) : (
        <div className="grid grid-cols-1 gap-5 xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
          <section className="card self-start">
            <header className="border-b border-line px-4 py-3 md:px-5">
              <div className="label">Sections, top to bottom</div>
            </header>
            <ul className="divide-y divide-line">
              {layout.map((entry, i) => {
                const s = info.get(entry.id);
                if (!s) return null;
                return (
                  <li key={entry.id} className={`px-4 py-3 md:px-5 ${entry.show ? "" : "opacity-60"}`}>
                    <div className="flex items-start gap-2">
                      <div className="flex shrink-0 flex-col">
                        <button type="button" onClick={() => move(i, -1)} disabled={i === 0} aria-label={`Move ${s.label} up`} className="rounded p-0.5 text-faint hover:text-fg disabled:opacity-30">
                          <ArrowUp className="h-3.5 w-3.5" />
                        </button>
                        <button type="button" onClick={() => move(i, 1)} disabled={i === layout.length - 1} aria-label={`Move ${s.label} down`} className="rounded p-0.5 text-faint hover:text-fg disabled:opacity-30">
                          <ArrowDown className="h-3.5 w-3.5" />
                        </button>
                      </div>
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-semibold">{s.label}</span>
                          {!s.lookup && <Badge>Applications only</Badge>}
                        </div>
                        <p className="mt-0.5 text-xs text-muted">{s.help}</p>
                        {entry.show && (
                          <div className="mt-2 flex flex-wrap gap-x-5 gap-y-2 text-xs">
                            <label className="inline-flex items-center gap-2">
                              <Toggle checked={entry.divider} onChange={(v) => update(i, { divider: v })} label={`Line above ${s.label}`} />
                              Line above
                            </label>
                            {s.options.map((o) =>
                              o.kind === "bool" ? (
                                <label key={o.key} className="inline-flex items-center gap-2" title={o.help || undefined}>
                                  <Toggle checked={entry.options[o.key] === true} onChange={(v) => setOption(i, o.key, v)} label={o.label} />
                                  {o.label}
                                </label>
                              ) : (
                                <label key={o.key} className="inline-flex items-center gap-2">
                                  {o.label}
                                  <input
                                    className="input h-7 w-40 text-xs"
                                    value={String(entry.options[o.key] ?? "")}
                                    maxLength={100}
                                    placeholder="none"
                                    onChange={(e) => setOption(i, o.key, e.target.value)}
                                  />
                                </label>
                              ),
                            )}
                          </div>
                        )}
                      </div>
                      <Toggle checked={entry.show} onChange={(v) => update(i, { show: v })} label={`Show ${s.label}`} />
                    </div>
                  </li>
                );
              })}
            </ul>
          </section>

          <section className="self-start xl:sticky xl:top-4">
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
              <div className="label">Preview</div>
              {config.applications.length > 0 && (
                <select className="input h-8 max-w-[16rem] text-xs" value={applicationId} onChange={(e) => setApplicationId(e.target.value)} aria-label="Application to preview">
                  {config.applications.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.character} ({a.status})
                    </option>
                  ))}
                </select>
              )}
            </div>
            {config.applications.length === 0 ? (
              <div className="card">
                <EmptyState icon={<LayoutList className="h-6 w-6" />} title="Nothing to preview yet">
                  The preview shows a real application; there isn't one with Blizzard data yet.
                </EmptyState>
              </div>
            ) : previewError ? (
              <div className="card px-4 py-3 text-warn">{previewError}</div>
            ) : !card ? (
              <Skeleton className="h-96" />
            ) : (
              <>
                <Preview card={card} />
                <p className={`mt-2 text-2xs ${card.length > card.limit ? "text-warn" : "text-faint"}`}>
                  {card.length.toLocaleString()} of Discord's {card.limit.toLocaleString()} characters. The gear list gets what the rest leaves.
                </p>
              </>
            )}
          </section>
        </div>
      )}
    </>
  );
}
