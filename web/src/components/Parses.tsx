// WarcraftLogs parses of a character (raids.character_parses), shared by the
// Character lookup and Applications pages: one row per raid that counts,
// with the best parse per boss in WarcraftLogs' colours.
import type { Parses } from "../lib/api";
import { SettingsLink } from "./SettingsLink";

/** WarcraftLogs' colour for a parse. */
export function parseColor(value: number | null | undefined) {
  if (value == null) return "text-faint";
  if (value >= 100) return "text-[#e5cc80]";
  if (value >= 99) return "text-[#e268a8]";
  if (value >= 95) return "text-[#ff8000]";
  if (value >= 75) return "text-[#a335ee]";
  if (value >= 50) return "text-[#0070ff]";
  if (value >= 25) return "text-[#1eff00]";
  return "text-[#9d9d9d]";
}

function Parse({ value }: { value: number | null | undefined }) {
  return <span className={`font-semibold tabular-nums ${parseColor(value)}`}>{value == null ? "–" : Math.floor(value)}</span>;
}

export function ParsesCard({ parses, enabled = true, legacyText }: { parses: Parses | null; enabled?: boolean; legacyText?: string | null }) {
  const metric = parses?.metric === "hps" ? "healing" : "damage";
  return (
    <section className="card">
      <header className="flex items-center justify-between gap-2 border-b border-line px-4 py-3 md:px-5">
        <div className="label">WarcraftLogs{parses?.found ? ` · ${metric}` : ""}</div>
        {parses?.url && parses.found && (
          <a href={parses.url} target="_blank" rel="noreferrer" className="text-2xs text-gold hover:underline">
            Profile
          </a>
        )}
      </header>
      <div className="px-4 py-3 md:px-5">
        {legacyText ? (
          <p className="whitespace-pre-line text-[13px] text-muted">{legacyText.replace(/\*\*/g, "")}</p>
        ) : !parses ? (
          <p className="text-faint">
            {enabled ? "Not read for this character." : <>Parses are off (<SettingsLink to="/settings?group=applications#APPLICATION_WARCRAFTLOGS_ENABLED" className="text-gold hover:underline">Settings, Applications</SettingsLink>).</>}
          </p>
        ) : parses.error ? (
          <p className="text-faint">Couldn't read WarcraftLogs: {parses.error}</p>
        ) : !parses.found ? (
          <p className="text-faint">No logs of this character on WarcraftLogs yet.</p>
        ) : (
          <div className="space-y-3">
            {parses.hidden && <p className="text-faint">This character's logs are hidden on WarcraftLogs.</p>}
            {(parses.zones ?? []).map((z) => {
              const killed = z.bosses.filter((b) => b.kills);
              return (
                <div key={z.zone_id}>
                  <div className="flex flex-wrap items-baseline justify-between gap-x-3">
                    <span className="font-semibold">{z.name}</span>
                    {killed.length > 0 ? (
                      <span className="text-xs text-muted">
                        best <Parse value={z.best_average} /> · median <Parse value={z.median_average} /> ·{" "}
                        {z.full_clears ? `${z.full_clears} full clear${z.full_clears === 1 ? "" : "s"}` : `${killed.length}/${z.bosses.length} bosses`}
                      </span>
                    ) : (
                      <span className="text-xs text-faint">no kills logged</span>
                    )}
                  </div>
                  {killed.length > 0 && (
                    <ul className="mt-1 grid grid-cols-1 gap-x-4 text-xs sm:grid-cols-2">
                      {killed.map((b) => (
                        <li key={b.id} className="flex justify-between gap-2 py-0.5">
                          <span className="truncate text-muted">{b.name}</span>
                          <span className="shrink-0">
                            <Parse value={b.best} /> <span className="text-faint">· {b.kills}×</span>
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              );
            })}
            {parses.fetched_at && <p className="text-2xs text-faint">Read {new Date(parses.fetched_at * 1000).toLocaleString()}</p>}
          </div>
        )}
      </div>
    </section>
  );
}
