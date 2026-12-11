// The layout editor of the Card layout and Raid message layout pages: which
// sections a bot message in Discord shows, in which order and with which
// options (card_layout.Layout on the server), with a live preview of a real
// record drawn by the server's own message code.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowDown, ArrowLeft, ArrowUp, LayoutList, RotateCcw, Save } from "lucide-react";
import { ApiError, api } from "../lib/api";
import { useToast } from "./Toast";
import { Badge, Button, EmptyState, SectionHeader, Skeleton, Toggle } from "./ui";
import { MessageFrame } from "./DiscordPreview";
import { DiscordMarkdown } from "../lib/discordMarkdown";

interface LayoutOption {
  key: string;
  label: string;
  help: string;
  default: boolean | string;
  kind: "bool" | "text" | "choice";
  choices: { value: string; label: string }[];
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
  choices: { id: string; label: string }[];
}

interface CardPreview {
  accent: string;
  portrait: string | null;
  header: string;
  blocks: { id: string; divider: boolean; text?: string; images?: string[] }[];
  buttons: (string | { label: string; style: string })[];
  length: number;
  limit: number;
}

const BUTTON_STYLES: Record<string, string> = {
  Approve: "bg-[#248046] text-white",
  Deny: "bg-[#da373c] text-white",
  success: "bg-[#248046] text-white",
  danger: "bg-[#da373c] text-white",
  primary: "bg-[#5865f2] text-white",
};

function buttonOf(b: string | { label: string; style: string }) {
  return typeof b === "string" ? { label: b, style: BUTTON_STYLES[b] } : { label: b.label, style: BUTTON_STYLES[b.style] };
}

/** What differs between the layouts edited with this page. */
export interface LayoutEditorProps {
  endpoint: string;
  back: { to: string; label: string };
  title: string;
  description: string;
  previewLabel: string;
  emptyText: string;
  savedText: string;
  lengthNote: string;
  onlyBadge?: string;
}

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
        {card.buttons.map(buttonOf).map(({ label, style }) => (
          <span key={label} className={`rounded px-3 py-1 text-sm font-medium ${style ?? "bg-[#4e5058] text-white"}`}>
            {label}
          </span>
        ))}
      </div>
    </MessageFrame>
  );
}

export function LayoutEditor({ endpoint, back, title, description, previewLabel, emptyText, savedText, lengthNote, onlyBadge }: LayoutEditorProps) {
  const toast = useToast();
  const [config, setConfig] = useState<LayoutConfig | null>(null);
  const [layout, setLayout] = useState<LayoutEntry[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [itemId, setItemId] = useState<string>("");
  const [card, setCard] = useState<CardPreview | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const previewSeq = useRef(0);

  useEffect(() => {
    api
      .get<LayoutConfig>(endpoint)
      .then((c) => {
        setConfig(c);
        setLayout(c.layout);
        setItemId(c.choices[0]?.id ?? "");
      })
      .catch((e) => setError(e instanceof ApiError ? e.message : "Couldn't load the layout"));
  }, [endpoint]);

  // Redraw the preview shortly after each change; only the newest answer counts.
  useEffect(() => {
    if (!config || !itemId || layout.length === 0) return;
    const seq = ++previewSeq.current;
    const timer = window.setTimeout(() => {
      api
        .post<CardPreview>(`${endpoint}/preview`, { layout, item_id: itemId })
        .then((c) => {
          if (seq === previewSeq.current) {
            setCard(c);
            setPreviewError(null);
          }
        })
        .catch((e) => seq === previewSeq.current && setPreviewError(e instanceof ApiError ? e.message : "Couldn't draw the preview"));
    }, 250);
    return () => window.clearTimeout(timer);
  }, [config, layout, itemId, endpoint]);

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
      const r = await api.put<{ layout: LayoutEntry[] }>(endpoint, reset ? { reset: true } : { layout });
      setConfig((c) => c && { ...c, layout: r.layout });
      setLayout(r.layout);
      toast("ok", reset ? "Back to the default layout." : savedText);
    } catch (e) {
      toast("error", e instanceof ApiError ? e.message : "Couldn't save");
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <Link to={back.to} className="mb-3 inline-flex items-center gap-1 text-xs text-muted hover:text-fg">
        <ArrowLeft className="h-3.5 w-3.5" /> {back.label}
      </Link>
      <SectionHeader
        eyebrow={back.label}
        title={title}
        description={description}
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
                          {!s.lookup && onlyBadge && <Badge>{onlyBadge}</Badge>}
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
                              ) : o.kind === "choice" ? (
                                <label key={o.key} className="inline-flex items-center gap-2" title={o.help || undefined}>
                                  {o.label}
                                  <select className="input h-8 py-0 text-xs" value={String(entry.options[o.key] ?? o.default)} onChange={(e) => setOption(i, o.key, e.target.value)}>
                                    {o.choices.map((c) => (
                                      <option key={c.value} value={c.value}>
                                        {c.label}
                                      </option>
                                    ))}
                                  </select>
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
              {config.choices.length > 0 && (
                <select className="input h-8 max-w-[18rem] text-xs" value={itemId} onChange={(e) => setItemId(e.target.value)} aria-label={previewLabel}>
                  {config.choices.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.label}
                    </option>
                  ))}
                </select>
              )}
            </div>
            {config.choices.length === 0 ? (
              <div className="card">
                <EmptyState icon={<LayoutList className="h-6 w-6" />} title="Nothing to preview yet">
                  {emptyText}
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
                  {card.length.toLocaleString()} of Discord's {card.limit.toLocaleString()} characters. {lengthNote}
                </p>
              </>
            )}
          </section>
        </div>
      )}
    </>
  );
}
