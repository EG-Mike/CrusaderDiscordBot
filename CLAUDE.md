# CLAUDE.md: project brief for Crusader Discord Bot

Read this before changing anything. It describes where the project is going,
not just where it is.

## Direction

The bot started as a single-purpose WoW guild application bot and grew by
bolting features on. It is now being turned into a **scalable, formalised,
manageable** bot. Priorities, in order of importance when they conflict:

1. **Security**: least privilege, secrets never logged or sent to a browser,
   server-side permission checks, validated input.
2. **Usability**: for moderators in Discord and in the web dashboard. Clear
   wording, sensible defaults, no raw IDs where a picker can be used, and
   errors that say what to do.
3. **Configurability**: everything a guild might want to tune is a setting
   editable in the dashboard, not a code change or an `.env` edit.
4. **Professionalism and maintainability**: consistent structure, typed and
   documented code, tests, no dead code, no one-off hacks.
5. **Performance**: cache external API data, avoid redundant calls, keep
   Discord interactions within their response deadlines.

Features should be **as modular as makes sense without hurting usability**:
one feature = one self-contained module that can be switched off, with its
own settings and (when it has UI) its own dashboard page.

Rewriting existing code is welcome when it serves these goals better than
patching it. Explain the trade-off when doing so.

## Game context: moving from TBC to "WoW Forever"

The bot was written for WoW TBC Anniversary (Classic "Fresh" realms). The
guild is moving to **WoW Forever**, a new version of the game on a
**modern client**. Expect:

- Item IDs, spell IDs, zone/encounter IDs, Wowhead URLs and WarcraftLogs
  hosts/URLs to **change**. Nothing game-version-specific may be hardcoded:
  it belongs in data/config (per game version), with the current values as
  data, not code.
- **Blizzard's API to be the primary data source** (characters, gear,
  guild roster, item/spell media, etc.), since a modern client exposes far
  more than Classic did. Wowhead scraping is a fallback at most.
- TBC-specific logic (talent trees, `config/game_data.py`, tier
  definitions, the TBC raid tiers) to be replaced or made pluggable, not
  extended.

When touching game-data code, prefer designs where supporting a new game
version or raid tier is a configuration change.

## Environments

- **Live bot**: runs from `main` on a VPS under **AMP**, configured with
  the original `.env` file. It must keep working. Anything merged to
  `main` must be backwards compatible with an existing `.env` and JSON data
  files, or come with explicit migration steps.
- **Test bot**: a separate Discord application in a private test server,
  running as a Docker container on the same VPS (`/opt/crusader-test`,
  see `deploy/test/`). GitHub Actions builds the image on every push
  (`.github/workflows/docker-image.yml`; tag `test` for the `beta` branch, `latest` for `main`, for **amd64 and arm64**; the VPS is ARM).
  The VPS pulls new builds every 5 minutes. **The test environment can be
  changed freely**: breaking changes and rewrites are fine there.
- **Branches**: work happens on `beta` (the test bot runs it); merging
  `beta` into `main` releases it to the live bot. Push to `beta`, not to a
  new branch of your own.
- The dashboard is reached over an SSH tunnel (PuTTY) at
  http://localhost:8081, or, once opened up, through Caddy (in Docker on
  the same VPS, `/root/docker/caddy`, network `proxy-net`) over HTTPS at an
  sslip.io address (README, "Opening the dashboard to the internet"). The
  test bot is open this way; the bot's own ports stay on 127.0.0.1.
- **Dev bot (cloud sessions)**: Claude Code cloud sessions for this repo
  have credentials for a third Discord application, "Crusader Dev", which
  is in the same test server, plus WarcraftLogs and Blizzard API keys, as
  environment variables (`DISCORD_TOKEN`, `WCL_CLIENT_ID`,
  `WCL_CLIENT_SECRET`, `BLIZZARD_CLIENT_ID`, `BLIZZARD_CLIENT_SECRET`), and
  outbound access through the session's proxy. Verify with
  `python scripts/check_integrations.py` (never prints secrets): it checks
  the credentials and every host the bot uses after logging in. The
  environment's network access must allow (Custom, defaults included):
  `*.discord.gg`, `discord.com`, `*.discordapp.com`, `*.discordapp.net`,
  `*.warcraftlogs.com`, `*.battle.net`, `*.api.blizzard.com`,
  `render.worldofwarcraft.com`, `*.wowhead.com`, `*.zamimg.com`. To run
  the bot itself, set `DISCORD_PROXY=$HTTPS_PROXY` (aiohttp ignores
  HTTPS_PROXY otherwise). Tests: `python -m unittest discover -s tests -t .`.
  Use
  it to run the bot for real and test against the live APIs. Keep
  WarcraftLogs usage modest: the client is shared with the test bot, so
  they share one hourly rate limit. Never print, log or commit these
  values.

## Architecture (current)

- `bot.py`: entry point, shared clients (`bot.wcl`, `bot.wowhead`,
  `bot.blizzard`, `bot.store`), loads feature cogs by `FEATURE_*` flag.
- `cogs/`: one cog per feature. `web_dashboard.py` starts the dashboard.
- `config/`: `deployment.py` holds the defaults for every setting;
  `overrides.py` layers `deployment_local.py` (gitignored) and then
  dashboard-saved values on top, at startup.
- `storage.py`: key/record stores, JSON files or SQLite
  (`STORAGE_BACKEND`); `db.py`: the shared SQLite database; `db_tools.py`:
  info/export/backup, and `import-old` to merge JSON files from an older
  copy into the database (never overwrites newer records).
- `audit.py`: the audit trail (structured events in the database,
  mirrored to the `audit.log` text file); written by `cogs/audit_log.py`
  (Discord) and `webapi.server.audit` (dashboard), read by the dashboard.
- `system_log.py`: bot lifecycle events (start, stop with reason,
  update, unexpected stop, Discord outages) and console warnings/errors
  captured from logging, secrets redacted; `app_version.py`: which build
  is running. Console output is admin-only in the dashboard.
- `announcements.py`: announcements (drafts, publishing, edits, versions,
  templates), shared by `cogs/announcements.py` and the dashboard. A
  dashboard draft can also be posted in the drafts channel
  (`ANNOUNCEMENT_SANDBOX_CHANNEL_ID`, `post_to_sandbox`), where its Edit and
  Publish buttons work as for `/announce` drafts; edits made in Discord
  reach open editors through `on_change`/`changed`.
- `bot_messages.py`: the bot's standard texts (pinned explainers, DMs)
  with their defaults and `{placeholders}`; cogs call `bot_messages.embed()`
  / `.text()` instead of hardcoding text.
- `emoji_library.py`: the bot's WoW icon emoji, one per icon image (keyed
  by Blizzard's icon file ID / icon name) with the items and spells that
  share it; Blizzard API first, Wowhead tooltip only as a fallback. Used by
  the Emoji page, the editor emoji picker and raid summaries.
- `applications.py`: application records shared by `cogs/apply.py` and
  `webapi/applications_api.py` (the Applications page): finding records
  (also by their pre-archive ID), how a record looks to the dashboard, and
  change notifications (`on_change`/`changed`, broadcast to the dashboard
  as `applications.changed`). The decisions themselves (`approve`, `deny`,
  `reset`, `refresh_gear`, `archive_decided`) are interaction-free methods
  on the apply cog, called by the card's buttons and the dashboard alike;
  moderators and reviewers (`APPROVER_ROLE_ID`, dashboard level
  "reviewer") decide (`ApplyCog.can_decide`, `DECIDE_LEVELS`).
  The applicant enters "First Surname" in one field; the rest happens in
  the apply channel in a message only they see (no DMs): the main spec is
  suggested from talent points, plus an optional offspec, and a form for a
  note and screenshots (file upload). Screenshots are re-attached to the
  review card (`screenshot_files`), since form uploads expire; a card's own
  files appear only in its gallery (`card_media_urls`), not in
  `message.attachments`. Only characters Blizzard knows can apply
  (`APPLICATION_REQUIRE_KNOWN_CHARACTER`): a public profile, or the guild
  roster's entry when the profile is hidden (`_roster_character`); failed
  names per person are limited (`APPLICATION_FAILED_LOOKUP_LIMIT`). Item names link
  to `ITEM_LINK_URL` (Wowhead's Forever pages by default). Approval links
  the character on the roster, or leaves a pending link
  (`roster.remember_link`) when Blizzard doesn't know it yet.
- `application_card.py`: the review card in Discord (Components V2), built
  from the stored record by plain functions: portrait header with a status
  line, then the sections of the layout (`card_layout.py`): facts, one
  "Worth a look" list, role stats, professions, boss kills (Blizzard),
  WarcraftLogs parses, gear (item level first, linked names), note,
  screenshots, decision summary; and only the buttons that fit the status
  plus "Open on dashboard" (`web_links.py`).
  The accent colour shows the status. The persistent view is registered
  with `all_buttons=True` so every button is answered after a restart.
  `/lookup` uses the same parts (`lookup_view`: no applicant, note,
  decision or action buttons; a roster line and "Open in Character
  lookup" instead), so the two always look alike.
- `card_layout.py`: the card's layout: sections in order, each shown or
  hidden, with a line above or not, and options (e.g. parses per boss).
  One JSON value in `meta` (`application_card_layout`), normalised on
  read so an unknown section is dropped and a new one appears with its
  defaults. Edited on the dashboard's Card layout page
  (`webapi/card_layout_api.py`, moderators), with a preview drawn by
  `application_card.section_texts` itself. A new card section is a
  `Section` here plus a renderer in `section_texts`. The `Layout` class
  is generic (one `meta` key per message; options bool, text or a
  `choices` list): `APPLICATION` here, `raid_night_card.LAYOUT` for raid
  nights; the dashboard's editor is `web/src/components/LayoutEditor.tsx`.
- `raid_night_card.py`: a raid night's message in the raid-log channel
  (Components V2): header with the night's name (`raid_nights.set_name`,
  else the raid) and the raid date and start, then the sections of its
  layout: status, suggested tag, times, bosses (`raid_nights.bosses`),
  players (`raid_nights.seen_players`: everyone in the pieces' boss
  pulls, so they show while the raid runs), logs, summary link. Built by
  `RaidLogsCog.build_message` (buttons, class icons, linked names);
  edited on the Raid nights, Message layout page
  (`webapi/raid_layout_api.py`, saving redraws recent nights).
- `raids.py`: raids are WarcraftLogs zones (read once a day into
  `wcl_zones`; the ones that count are `RAID_ZONE_IDS` /
  `RAID_PREVIOUS_ZONE_IDS`), the guild on WarcraftLogs
  (`WARCRAFTLOGS_GUILD_ID`; its server and region come from WarcraftLogs),
  and a character's parses in every counted raid in one request
  (`character_parses`, cached in `wcl_characters` for
  `WARCRAFTLOGS_CACHE_HOURS`, not asked below `WARCRAFTLOGS_RESERVE_POINTS`
  points left). The raid features use `raids.find` / `all_tiers` instead
  of hardcoded tiers. `wcl_client.py` talks to `WARCRAFTLOGS_SITE`
  (forever.warcraftlogs.com); every WarcraftLogs URL comes from its
  helpers (`report_url`, `character_url`, `guild_url`). WarcraftLogs
  points are per field even when aliased into one request: keep requests
  few and cache them (`docs/wow-forever-api.md`).
- `cogs/raid_summary.py`: raid summaries in the raid-summary forum.
  Posted summaries are records in `raid_summary_store.json` keyed by the
  message with the buttons; changes go through interaction-free methods
  (`set_loot`, `set_note`, `posted_summaries`; `_reconcile_pages` returns
  an error text) that the summary's buttons and the dashboard's Raid
  summaries page (`webapi/raid_summaries_api.py`) both call. Loot item
  names and icons: Blizzard (`blizzard_client.get_item`, which keeps an
  icon even when the item record is 404, as for new Forever items), then
  Wowhead's tooltip service (`wowhead.py`, game version
  `WOWHEAD_DATA_ENV`, 16 = Forever) for the name. Records (fastest
  kills and clears, best parses, raid statistics with who set them,
  uptimes) are one value in that store (`records()`, `remove_record`;
  committed after a post from a fresh read); `raid_records.py` lays them
  out per raid for the dashboard's Records page (`webapi/records_api.py`),
  records of raids that no longer count as older raids.
- `raid_nights.py`: raid nights: the WarcraftLogs reports of one raid
  together (same local date and raid, started within
  `RAID_LOG_DUPLICATE_WINDOW_MINUTES`; moved by hand on the Raid nights
  page when that guesses wrong), tagged untagged/main/alt/other, status
  open/processed/closed. A log covering several raids (Onyxia with
  everyone, then two Hyjal groups) is cut per raid from its fights
  (`wcl.get_report_fights`, about 3 points; `cut`: bosses by the encounter
  lists of `raids.encounter_zones`, trash by in-game map) into pieces
  (table `raid_night_pieces`, players and kills per piece); each new piece
  is placed once (`_place`): the night of the same raid and date it shares
  `RAID_LOG_SAME_RAID_OVERLAP` percent of players with, else the log's own
  night while it has no pieces, else a new night. A night holds one raid;
  `reports(night)` lists a log per piece on it (piece times, `split` when
  the log is on other nights too); the log's own night follows its first
  piece. Move/remove act on a log's piece on a given night (`from_night`);
  a removed piece keeps `night_id` NULL so it isn't placed again.
  Dungeon content (`raids.is_dungeon`: 5-player or "Dungeon" difficulty
  zones; `RAID_LOG_SKIP_DUNGEONS`) is never cut into pieces, a log with
  some is summarised by its part reference (`other_content`), and a night
  of only dungeon content (`dungeon_only`) isn't posted, tagged or
  suggested; loggers that keep running (the Archon app's autolog) log
  dungeons after the raid.
  Finishing stores who was in the boss kills (`raid_night_players`: per
  name the most kills in any of the night's pieces), so attendance never
  asks WarcraftLogs again. Main and alt nights
  finish on their own at `RAID_LOG_AUTO_SUMMARIZE_TIME`, the rest close;
  a cutoff before 12:00 is the next morning and the raid day runs until
  it (`local_date`, `cutoff_for`, `cutoff_text`);
  tagging a closed night opens it. The bot guesses the tag
  (`raid_nights.suggest`: current/previous raid, `RAID_MAIN_DAYS` and the
  main start window) and shows or sets it once (`RAID_LOG_AUTO_TAG`,
  `auto_tagged`); `RaidLogsCog.watch` reads running nights' logs every
  `RAID_LOG_CHECK_MINUTES` (each log once, about 3 points, cut per raid) and marks a night over after
  `RAID_LOG_IDLE_MINUTES` without events (`ended_ms`), finishing main/alt
  ones (`RAID_LOG_FINISH_WHEN_OVER`) and re-reading an auto-finished night
  that went on. After finishing, per kind (`RAID_AFTER_MAIN` /
  `RAID_AFTER_ALT`): nothing, the summary button for moderators, or
  `RaidLogsCog.post_summary` (`RaidSummaryCog.post_automatically`: no
  loot, clear status from the kills; the night keeps `summary_url`, set
  however the summary is posted). Notices are the "raid_summary_*" bot
  messages. Summary forum tags: `forum_tags.py` (a raid / clear status /
  main-alt tag per summary; picked on the Forum tags panel of Settings,
  Raid summaries, stored in `meta`, else the older ID settings, else by
  name; missing ones created with `RAID_SUMMARY_CREATE_TAGS`, at most 20
  per forum; a summary posted without one says so on its night).
  `cogs/raid_logs.py` takes only report
  links from the webhook channel (`RAID_LOGS_CHANNEL_ID`), reads the rest
  with `wcl.get_report_fights`, keeps one message per night in
  `RAID_LOGS_REPOST_CHANNEL_ID`, and holds the interaction-free actions
  (`add_link`, `tag`, `reset`, `finish`, `recount`, `move_report`,
  `remove_report`) the dashboard calls too. `guild_time.py`: the guild's
  time zone (`GUILD_TIMEZONE`) for raid dates, the cutoff and times in
  messages.
- `raid_attendance.py`: attendance over the last `ATTENDANCE_WINDOW`
  evenings with finished main nights (`raid_nights.main_window`: main
  nights of one date count as one; present in any, an excusal on any); who is who from the roster's links (every linked
  character, alts included; nickname fallback flagged), excusals per raid,
  members left out for a while (taking them back excuses the main raids
  finished meanwhile), and characters in the raids linked to nobody.
  `cogs/attendance.py` keeps the attendance channel's messages; the
  dashboard's Raid nights and Attendance pages are `webapi/raids_api.py`.
  `raid_attendance.statistics`: the same counting over chosen raids
  (`raid_nights.finished`: picked ids of any status, or finished nights
  by kind, dates, the last N evenings; players by
  `raid_nights.counted_players`: stored when finished, else from the
  nights' pieces), threshold and options from the Attendance statistics
  page (`/api/attendance/statistics`, read-only; CSV export in the
  browser). Its raid table (`/api/attendance/raids`) lists every night
  with size (`raids.size_for`: the zone's sizes on WarcraftLogs) and
  bosses (`raid_nights.boss_counts`). `web/src/components/PromotionWidget.tsx`
  shows the rule's promote/demote candidates there and on the Overview.
- `card_stats.py`: statistics on the application card, `/lookup` and the
  application pages, e.g. raid boss kills, from the character's
  achievement statistics (read by `gear.fetch`, stored as
  `achievement_stats`). Blizzard has no list of all statistics, so the
  choice (Applications, Card statistics page; table `card_stats_chosen`)
  is made from those seen on characters (`card_stats_seen`, filled by every
  character read and by "Scan the guild"). "<Boss> kills (<Instance>)" are
  grouped per instance, one line each; missing ones count as 0. Heading:
  `APPLICATION_STATISTICS_TITLE`. The card's gear list gets the room left.
- `gear.py`: the gear check: a character's gear (item level, enchants,
  gems, sets), talents and profile from Blizzard, flags (empty slots,
  missing enchants, empty sockets) and the guild's minimum level/item
  level, as plain data plus Discord text. Used by `cogs/apply.py` (the
  review card, "Refresh", `/lookup`) and the dashboard's
  Character lookup page (`webapi/lookup_api.py`), which also shows
  professions and the character's place on the roster. Character
  statistics (`parse_stats`; `stat_highlights` per role on the card,
  `stat_groups` on the dashboard). Characters on a
  ruleset that isn't the guild's (`CHARACTER_RULESETS`) are flagged. Item
  icons: `wow_api.icon_urls` lists fallback addresses, since Blizzard's
  image server lacks some icons under the Forever path. WarcraftLogs
  parses on applications and `/lookup` (`APPLICATION_WARCRAFTLOGS_ENABLED`)
  come from `raids.character_parses` through `ApplyCog.warcraftlogs`, which
  never raises; Blizzard's raid encounters are still empty on Forever.
- `roster.py`: the guild roster: in-game characters (from the guild's
  Blizzard roster and character profiles), their levels, links to Discord
  members (one main each), specs, and level-up events. Shared by
  `cogs/roster.py` (sync + `/character`), `cogs/leveling.py` (profile
  checks every few minutes, milestone congratulations via the
  "level_milestone" bot message, `/leaderboard`) and
  `webapi/roster_api.py` (Roster and Leveling pages). The roster is also
  kept posted in a Discord channel (`GUILD_ROSTER_CHANNEL_ID`; edited only
  when its content changes; header is the "guild_roster_header" bot
  message; `GUILD_ROSTER_POST_LAYOUT` "compact" (default: a line per
  character, alt and professions in small text under it; fine on phones)
  or "table": aligned columns with a header row: every column before the
  member has a fixed width (padded code, emoji, `icons.blank()` - a
  transparent bot emoji - for a missing icon or profession), the member
  last; alts below
  `GUILD_ROSTER_POST_MIN_LEVEL` left out; persistent "Claim a character" /
  "My characters" buttons for main/alt self-service, and "Show
  professions" (an ephemeral copy with professions) when the post leaves
  them out and `GUILD_ROSTER_PROFESSIONS_BUTTON` is on). Level milestones
  found together are grouped into as few messages as fit. Primary
  professions (`roster.professions`) are read after a logout and shown on
  the posted roster with profession emoji (`emoji_library` kind
  "profession"; `GUILD_ROSTER_POST_PROFESSIONS`). Columns added to existing
  tables go in `db._ADDED_COLUMNS`. `permissions.py`:
  the shared Discord moderator check (`is_moderator(member)`,
  `member_is_moderator(guild, user_id)`); every cog uses it.
- `crafting.py`: who in the guild can make what. Characters' professions
  (primary and secondary) and known recipes come from their professions
  document (`roster.store_professions`, after a logout); Blizzard's recipe
  catalog per profession and recipe details (crafted item, reagents) are
  cached. Moderators feature recipes on the dashboard's Crafting page
  (`webapi/crafting_api.py`, table `crafting_featured`); `cogs/crafting.py`
  keeps the crafting channel (`CRAFTING_CHANNEL_ID`) posted: a header
  message, then one message per profession with its crafters and its
  featured recipes (crafters highest skill first, materials); a profession
  too long for one message continues under "(continued)", split between
  recipes (`channel_posts.split_blocks`). Rogues with maximum Lockpicking
  are listed by moderators on the Crafting page (table
  `crafting_lockpickers`; Blizzard's API doesn't report class skills) and
  get their own message (`CRAFTING_SHOW_LOCKPICKING`). Featured recipes are ordered per
  profession by a moderator (`position`) or else hardest first: Blizzard
  gives no required skill, so `difficulty` is the recipe's place in its
  category of Blizzard's list (easiest to hardest). Recipes nobody knows
  can be left out of the channel (`CRAFTING_HIDE_UNKNOWN_RECIPES`). It runs the profile checks itself
  when Leveling is off. `channel_posts.py`: the shared "keep these messages
  posted, edit only on change" logic of the roster and crafting channels
  (only the messages whose content changed are edited; `force` edits all,
  which also re-posts deleted ones).
- `wow_api.py`: Blizzard game data for the configured game version
  (WoW Forever by default): reference data for pickers, a player's
  characters from their Battle.net account, character lookups by name, and
  the admin API explorer (Maintenance page). Namespaces, locale and lookup
  paths are settings. What Forever's API offers is in
  `docs/wow-forever-api.md`; re-check it with
  `scripts/probe_blizzard_api.py`, which writes a shareable report.
  **Read that page before saying the API lacks something**: Forever
  differs from retail and Classic, and paths that work there are often
  404 here while another path works. In short: no realms or connected
  realms; rulesets instead (`dynamic-forever-{region}`, 1 PvP, 2 Normal,
  3 Roleplay, 15 Roleplay PvP). Auction house data works, per ruleset:
  `/data/wow/ruleset/{id}/auctions/index`, then
  `.../auctions/{house}/commodities` (unit_price) and `.../auctions/{house}`
  (buyout), several houses per faction with the same name (the guild's is 113, Horde, EU PvP); a snapshot,
  see `Last-Modified`. Try it with `scripts/auction_lookup.py`. Characters
  and guilds are looked up by name without a realm.
- `auction_prices.py`: auction house prices from Blizzard's snapshots of
  the guild's house (`AUCTION_RULESET_ID` / `AUCTION_HOUSE_ID`, picked on
  the dashboard's Auction prices page, which compares the same-named
  houses by what's for sale). Polled with If-Modified-Since (a 304 when
  unchanged); per item the cheapest and median price per unit and the
  quantity are stored (tables `auction_prices`, `auction_snapshots`). Item
  names via Blizzard's item search. `cogs/auction_prices.py` keeps it fresh
  and answers "price [Item]" (phrases: `AUCTION_PRICE_TRIGGERS`, also
  after the item with `AUCTION_PRICE_TRIGGER_AFTER_ITEM`) in the guild chat
  channel (`AUCTION_PRICE_CHANNEL_ID`) with the "Price answer" bot
  messages, by DM to the asker (`AUCTION_PRICE_ANSWER_IN`; in the channel
  when the DM fails and `AUCTION_PRICE_DM_FALLBACK`) or in an answer
  channel (`AUCTION_PRICE_ANSWER_CHANNEL_ID`, mentioning the asker; the
  bot's messages in the linked channel don't reach the game).
  Only linked players can post in that channel, so the asker is always
  their own Discord account. In that channel (Blizzard's guild chat link) linked players'
  messages arrive as their own, linked items as "[Name]" without spaces
  between them, recipes as "[Profession: Item]" (counted as the item);
  unlinked players' text doesn't arrive. `webapi/auction_api.py` serves
  the page, including a dry run ("Try it") of the answer to a message. `AUCTION_*`
  settings apply immediately.
- `rank_sync.py`: Discord roles against in-game guild ranks. Rules
  (table `rank_sync_rules`: members with a role should have at least an
  in-game rank) and rank names (`rank_sync_ranks`; Blizzard's roster gives
  only numbers, 0 = guild master, higher = lower rank) are set on the
  dashboard's Rank sync page (`webapi/rank_sync_api.py`). Each member with
  a rule's role is judged by their main in the guild (else a claimed
  character in the guild) and grouped: promote, unknown rank, not in the
  guild, no character, ok; linked members without a rule's role
  (no_rule_role) and links to accounts not in the server (not_in_server)
  are listed too, so every link shows up somewhere. `cogs/rank_sync.py` keeps the members to
  promote posted in `RANK_SYNC_CHANNEL_ID` (header: the "rank_sync_header"
  bot message). Ranks only change with the roster sync.
- `name_tags.py`: the Regular name tag (`NAME_TAG_PREFIX`, "<R> Moffel")
  for members with `REGULAR_ROLE_ID`. Every bot rename goes through
  `nickname_for` (the approval in `cogs/apply.py`); `cogs/name_tags.py` adds
  it when the role is given and removes it when it's taken
  (`NAME_TAG_AUTO_ADD` / `NAME_TAG_AUTO_REMOVE`, live settings); the
  dashboard's Name tags page (`webapi/name_tags_api.py`) lists Regulars
  without it and tagged non-Regulars and renames the members picked (each
  re-checked on the server).
- `cogs/notifications.py`: alerts in a moderator channel, built from the
  System log and the audit trail. Settings named `NOTIFY_*` /
  `NOTIFICATIONS_*` (and `AUCTION_*`, `NAME_TAG_*`) apply immediately (`webapi/settings.LIVE_PREFIXES`):
  use that pattern only for settings read at the moment they're used.
- `secret_store.py`: external API keys, Fernet-encrypted in the database
  (key file `secret.key` next to it). Write-only towards the browser.
- `webapi/`: aiohttp dashboard API inside the bot process: Discord OAuth
  login, DB-backed sessions, role-based access, CSRF header check,
  settings, integrations, setup wizard, restart. Access levels
  (`webapi/access.py`): admin (owner, `WEB_ADMIN_USER_IDS`,
  `WEB_ACCESS_ADMIN_ROLE_IDS`: settings, keys, setup, restart, maintenance
  tools), moderator (`MOD_ROLE_ID`/Manage Roles: guild management pages),
  reviewer (`APPROVER_ROLE_ID`: Applications, Character lookup), viewer
  (`WEB_ACCESS_VIEWER_ROLE_IDS` while `WEB_ACCESS_VIEWER_ENABLED`: read-only
  Overview, roster, leveling, crafting); higher levels include lower ones
  (`access.implied`). **Every `/api` route needs an entry in
  `access.ROUTES`** (deny by default; `tests/test_access.py` fails
  otherwise); the frontend mirrors it in `web/src/lib/nav.ts` (`level`),
  `RequireLevel` and `can()` (`web/src/lib/access.ts`), only to hide what
  the server refuses. The dashboard can be public behind Caddy (README,
  "Opening the dashboard to the internet"): Origin check on writes and the
  WebSocket, login attempt limit by visitor address (`access.client_ip`,
  `WEB_TRUSTED_PROXIES`), CSP/HSTS headers (`server.CONTENT_SECURITY_POLICY`:
  a new external script or API host must be added there). Links to
  settings use `SettingsLink` (plain text for non-admins).
  `server.py` wires the app; feature APIs live in their own module
  (`announcements_api.py`, `polls_api.py`, `maintenance_api.py`, ...)
  using `common.py`. When a cog feature gets a dashboard page, move its
  rules into interaction-free methods both sides call (see `cogs/polls.py`).
- `web/`: dashboard frontend (React + TypeScript + Vite + Tailwind). The
  dark theme is inspired by (not copied from) oxm.gg, with a "crusader
  gold" accent. `lib/wowhead.tsx`: Wowhead links (`WowLink`) and tooltips
  for the whole dashboard (see Conventions).

### Where configuration belongs

| Where | What |
|---|---|
| `.env` | Only what's needed to start and log in: `DISCORD_TOKEN`, `DISCORD_CLIENT_SECRET`, `WEB_BASE_URL`, `WEB_ADMIN_USER_IDS`, plus hosting options. |
| Dashboard settings (DB) | Channels, roles, realm, feature toggles, tuning values. Defaults in `config/deployment.py`. |
| Dashboard integrations (DB, encrypted) | External API keys. |

Never add a new required `.env` variable for something a moderator could
set in the dashboard.

## Conventions

- **A new feature** is a new cog file plus a `FEATURE_*_ENABLED` flag; its
  settings go in `config/deployment.py` (defaults, with comments for
  developers) and in `webapi/settings_catalog.py` (the dashboard's tab,
  label, help text and editor, written for moderators: plain words, no
  setting names; raw data and fine-tuning marked advanced). A test fails
  until every setting is in the catalog or hidden with a reason.
  Missing configuration must make the feature inactive with a clear
  message, never crash the bot.
- **Outbound HTTP**: create sessions with `aiohttp.ClientSession(trust_env=True)`
  so a host's proxy settings are honoured (the dev environment needs it;
  without a proxy nothing changes). Prefer Blizzard's API over Wowhead
  (Wowhead blocks datacenter IPs).
- **Texts the bot posts on its own** belong in `bot_messages.py` (editable
  on the dashboard), not in cog code.
- **Wowhead links and tooltips (always)**: every item, spell or reagent
  shown on the website links to its Wowhead page, so hovering it shows
  Wowhead's tooltip. Render it with `<WowLink kind="item"|"spell" id=...>`
  (`web/src/lib/wowhead.tsx`), or a plain `<a href>` with a URL the server
  built (`gear.item_url` / `gear.link_url`). Never hardcode Wowhead URLs:
  they come from the `ITEM_LINK_URL` / `SPELL_LINK_URL` settings (sent to
  the browser in `/api/status` as `links`), since they change per game
  version. The tooltip script (`WOWHEAD_TOOLTIPS_ENABLED`) is loaded once
  for the whole dashboard and re-checks links when the page changes, so
  new pages need nothing else. Keep it working when adding pages. In
  Discord, item names link the same way (`gear.item_url`).
- **Discord IDs** are snowflakes larger than JavaScript's safe integer
  range: always send them to the browser as strings (`webapi/settings.js_safe`).
- **Errors**: log them with the standard `logging` module (`log.exception`
  for tracebacks); they reach the dashboard's System log automatically.
  Never put secrets in log messages (they're redacted, but don't rely on it).
- **Audit**: user actions are logged (Discord interactions by
  `cogs/audit_log.py`, dashboard actions via `webapi.server.audit`). Never
  log secrets or private text such as applicant notes.
- **Permissions**: check them server-side on every request or interaction;
  the UI only hides what the server already refuses.
- Keep Python compatible with 3.9+ syntax (the live AMP host's Python
  version is unknown); the Docker image uses 3.12.
- Before pushing: byte-compile the Python, run the dashboard build
  (`cd web && npm run build`), and run or extend the tests covering what
  changed. Test UI changes with screenshots at desktop and phone widths.
- Don't put model names or AI tool identifiers in code, comments or docs.

## Roadmap (web dashboard)

- Phase 0 (done): foundation, login, settings, SQLite, Docker, setup
  wizard, encrypted integrations, restart.
- Phase 1 (done): Audit log page (structured storage in `audit.py`,
  filters, live feed, CSV export), and the Overview activity feed.
- Phase 2 (done): Announcement builder (`announcements.py`: live
  Discord-style preview, autosaved drafts shared with `/announce`,
  publish/edit in place, version history, templates). No scheduled
  posting. Plus the Bot messages page (`bot_messages.py`).
- Emoji (brought forward, done): Emoji page with item/spell search and
  icon reuse, and an emoji picker in the editors.
- Phase 3 (done): Polls page (`webapi/polls_api.py` on the polls cog's
  shared rules), command palette (Ctrl+K), notifications to a moderator
  channel (`cogs/notifications.py`), and maintenance tools
  (`webapi/maintenance_api.py`: backup, retention, compact, caches,
  command re-sync, sessions).
- Guild roster and Leveling (done, for WoW Forever): roster synced from
  Blizzard, `/character` linking, milestone congratulations, leaderboard,
  Roster and Leveling pages. Achievements can reuse `roster_events` once
  Blizzard reliably reports them.
- Name tags (done): "<R>" in front of Regulars' names, kept up to date on
  role changes, and the Name tags page to fix existing names.
- Crafting (done): crafting channel and Crafting page with featured
  recipes.
- Auction prices (done): Auction prices page and price answers in the
  guild chat channel.
- Rank sync (done: promotions): Rank sync page and channel. Possible next:
  the other direction (in-game rank without the Discord role).
- Phase 4 (in progress): applications moved to Blizzard data (gear check
  with gear, enchants and talents; roster link on approval). Applications
  page done (list, detail with gear/stats, approve/deny/reset/refresh/
  archive). WarcraftLogs parses on applications, `/lookup` and both pages
  (done), and the card's layout on the Card layout page (done).
- Phase 4 (raids, in progress): raids are WarcraftLogs zones (`raids.py`),
  the site and guild are settings, and raid summaries run on Forever
  reports (role composition and kill counts in the same request as the
  fights). Step 1 of the raid-log workflow done: raid nights from report
  links, attendance from roster links, Raid nights and Attendance pages.
  Step 2 done: tag suggestions (or the bot tagging) from the main raid
  days and times, and end-of-raid detection from the logs' last event.
  Step 3 done: per raid type what happens after a raid (nothing, a
  moderator posts the summary, or the bot posts it without loot).
  Several raids per log done: logs cut per raid, pieces grouped by
  players, attendance per evening, and raid summaries of one piece's
  fights (a part reference "CODE:ZONE", `wcl_client.part_ref`, cached
  apart; `raid_nights.summary_ref` picks it when the log is split; fights
  per zone by `raids.fight_zones`). The raid-log message shows date,
  players and bosses, can be renamed, and has its own layout page.
  Raid summaries page (started): posted summaries, their loot (add,
  replace by pasting the Gargul CSV, redraw the Discord post, flagged
  when the post's item names are older than the lookup), note and media link,
  combining the nights of a raid cleared over several (`combine_summaries`,
  also behind `/raidsummary-merge-weeks`: per-night parts kept in the
  record's `nights`, bosses counted once by `killed_ids`), and the finished
  raids waiting for a summary. Possible next: a preview of the summary,
  editing more of it, and loot statistics.
  Records page (done): per raid the fastest clear, first and fastest kill
  per boss, best parses per boss, raid records and uptimes; moderators
  can remove a wrong record.
  Still to look at on Forever data: Tier recap, the raid cache
  tools (`/raidsummary-refresh-cache`, `/raidsummary-refresh-report`).
- Public access (done: groundwork): the dashboard can be reached from the
  internet behind Caddy, with Discord login required for everything and
  admin/moderator/reviewer/viewer levels (viewer built, off by default).
- Phase 5: Public pages. Kept last on purpose: what they'd show is mostly
  Phase 4 data; they'd build on the viewer level.

Access levels (admin, moderator, reviewer, viewer) are in
`webapi/access.py`; the viewer level is built but off by default.

## Decisions already made (don't re-ask)

- Single Discord server per bot instance.
- No scheduled announcements, and no private approver comments on
  applications, for now.
- Audit log privacy: record who did what, where and when, never private
  text (applicant notes, announcement bodies, modal contents). Exceptions:
  settings changes keep old and new values (for history and revert), and
  announcements keep their own version history.
- `config/deployment.py` holds defaults only; the dashboard's saved values
  win. Each setting has "Reset to default".
- The dashboard theme: dark, dense, left sidebar with small uppercase group
  labels, stat tiles, segmented tabs, class colours for character names.
  Inspired by oxm.gg/pugs, not a copy of it.
- The owner prefers being walked through server-side steps one command at
  a time, with the exact commands to run.
