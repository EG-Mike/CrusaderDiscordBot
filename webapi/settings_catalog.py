"""
What the dashboard shows for each setting in config/deployment.py: where
it goes (section and tab), its label and help text, and how to edit it.

deployment.py's comments are for developers (how a setting is used in the
code); the text here is for moderators (what it does for them). Every
setting in deployment.py must be listed here (tests/test_settings.py checks
this), either shown or hidden with a reason.

  advanced   shown only with "Show advanced settings" on: raw game data,
             fine-tuning and diagnostics most guilds never touch
  hidden     not shown at all (still read from deployment.py and
             deployment_local.py); the reason is in a comment
  widget     a friendlier editor than raw JSON: "text_list", "number_list",
             "role_map" (fixed names -> a role each), "role_set" (pick roles),
             "choice_list" (an ordered pick from `choices`)
  unit       shown after a number field ("minutes", "days", ...)
  choices    [(value, label)] for a dropdown (or a choice_list's options),
             or a function returning them, for options read at runtime
             (e.g. the raids WarcraftLogs lists)
"""

from typing import Callable, Dict, List, NamedTuple, Optional, Tuple, Union

import raids

# (id, label) in the order of the Settings page's navigation.
SECTIONS: List[Tuple[str, str]] = [
    ("general", "General"),
    ("features", "Features"),
    ("system", "System"),
]

# Tabs that combine several groups, each shown as its own subsection:
# tab id -> (label, description, group ids in order). Every other group is
# a tab of its own.
COMBINED_TABS: Dict[str, Tuple[str, str, List[str]]] = {
    "integrations": ("Integrations", "API keys and how the bot talks to Blizzard and WarcraftLogs.",
                     ["api_keys", "blizzard", "warcraftlogs", "icons"]),
    "logs": ("Logs", "What the System log and the Audit log keep, and for how long.", ["logging", "audit"]),
}

# (id, section, label, description). Groups with a custom panel (guild,
# api_keys, setup) can have few or no settings of their own.
GROUPS: List[Tuple[str, str, str, str]] = [
    ("guild", "general", "Guild & bot", "Your guild's name and logo, and how the bot appears in Discord."),
    ("discord", "general", "Moderation", "Who counts as a moderator, and where moderators talk."),
    ("access", "general", "Dashboard access", "Who can open which parts of this dashboard. Only admins can "
                                              "change these."),
    ("features", "features", "On / off", "Switch whole features on or off. Takes effect after a restart."),
    ("announcements", "features", "Announcements", "Writing and publishing announcements."),
    ("applications", "features", "Applications", "Applying to the guild, reviewing applications and archiving them."),
    ("attendance", "features", "Attendance", "Raid attendance and who qualifies for the Regular role."),
    ("raid_logs", "features", "Raid logs", "Raid nights from WarcraftLogs reports: tagging them, noticing when "
                                           "they're over and finishing them."),
    ("raid_summary", "features", "Raid summaries", "The raid recap posted after each raid."),
    ("raid_tiers", "features", "Raid tiers", "Which raids count: for parses on applications, raid summaries and "
                                             "attendance. The list comes from WarcraftLogs."),
    ("polls", "features", "Polls", "Defaults for new polls."),
    ("roster", "features", "Guild roster", "Characters linked to Discord members."),
    ("leveling", "features", "Leveling", "The leveling leaderboard and milestone announcements."),
    ("crafting", "features", "Crafting", "Who in the guild can make what, and the recipes you feature."),
    ("rank_sync", "features", "Rank sync", "Who to promote in the game, from their Discord roles."),
    ("name_tags", "features", "Name tags", "The tag in front of Regulars' names, like <R> Moffel. Changes apply "
                                           "immediately."),
    ("auction", "features", "Auction prices", "Auction house prices, and answering price questions in the guild "
                                               "chat. Changes apply immediately."),
    ("notifications", "features", "Notifications", "Alerts the bot posts for moderators. Changes apply immediately."),
    ("api_keys", "general", "API keys", "Keys for Blizzard and WarcraftLogs. Stored encrypted and never shown again."),
    ("blizzard", "general", "Blizzard", "Which game Blizzard's API is asked about."),
    ("warcraftlogs", "general", "WarcraftLogs", "Which WarcraftLogs site and guild the bot reads, and how it saves "
                                                "WarcraftLogs' hourly limit. Changes apply immediately."),
    ("icons", "general", "Item & spell icons", "Where the icons for emoji come from."),
    ("logging", "system", "System log", "Bot starts, stops and updates, and the console messages kept with them."),
    ("audit", "system", "Audit log", "The history of who did what with the bot."),
    ("setup", "system", "Setup guide", "The step-by-step guide for setting the bot up."),
]


class Entry(NamedTuple):
    group: str
    label: str
    help: str = ""
    advanced: bool = False
    widget: Optional[str] = None
    unit: Optional[str] = None
    choices: Optional[Union[List[tuple], Callable[[], List[tuple]]]] = None


HIDDEN: Dict[str, str] = {
    # Turning the dashboard off from the dashboard would lock everyone out;
    # it's set by WEB_DASHBOARD_ENABLED in .env.
    "FEATURE_WEB_DASHBOARD_ENABLED": "set in .env",
    # A file path on the server; change it in deployment_local.py.
    "AUDIT_LOG_PATH": "server file path",
    # Class, role and spec icons: plumbing for the TBC-era icon emoji. The
    # roster gets class and spec icons from Blizzard instead.
    "CLASS_EMOJI_NAMES": "icon plumbing",
    "ROLE_EMOJI_NAMES": "icon plumbing",
    "CLASS_ICON_URLS": "icon plumbing",
    "ROLE_ICON_URLS": "icon plumbing",
    "SPEC_ICON_URLS": "icon plumbing",
    # Fixed emoji for raid summary headers: the Emoji library finds and
    # reuses these icons by spell ID on its own.
    "TRACKED_ABILITY_ICON_EMOJI": "emoji library does this",
    "TOP_INTERRUPTERS_ICON_EMOJI": "emoji library does this",
    "TOP_DISPELLERS_ICON_EMOJI": "emoji library does this",
    # Forum tag IDs of before the forum tags panel (Settings, Raid summaries),
    # where they're picked now; still read when nothing is picked there.
    "TIER_TAG_IDS": "picked on the forum tags panel",
    "RAID_TYPE_TAG_IDS": "picked on the forum tags panel",
}

LOG_LEVELS = [("DEBUG", "Debug (very detailed)"), ("INFO", "Normal"), ("WARNING", "Warnings and errors"),
              ("ERROR", "Errors only"), ("CRITICAL", "Critical errors only")]

_SLOTS = [("HEAD", "Head"), ("NECK", "Neck"), ("SHOULDER", "Shoulders"), ("BACK", "Back"), ("CHEST", "Chest"),
          ("WRIST", "Wrists"), ("HANDS", "Hands"), ("WAIST", "Waist"), ("LEGS", "Legs"), ("FEET", "Feet"),
          ("FINGER_1", "Ring 1"), ("FINGER_2", "Ring 2"), ("TRINKET_1", "Trinket 1"), ("TRINKET_2", "Trinket 2"),
          ("MAIN_HAND", "Main hand"), ("OFF_HAND", "Off hand"), ("RANGED", "Ranged")]

WEEKDAYS = [("mon", "Monday"), ("tue", "Tuesday"), ("wed", "Wednesday"), ("thu", "Thursday"), ("fri", "Friday"),
            ("sat", "Saturday"), ("sun", "Sunday")]

RAID_AFTER = [("nothing", "Nothing"), ("prompt", "Ask a moderator to post the raid summary"),
              ("post", "Post the raid summary right away")]

CATALOG: Dict[str, Entry] = {
    # --- General -------------------------------------------------------------------
    "GUILD_DISPLAY_NAME": Entry(
        "guild", "Guild name",
        "Shown at the top of the dashboard and on the login page. Empty: the Discord server's name."),
    "GUILD_TIMEZONE": Entry(
        "guild", "Time zone",
        "Raid dates, the time raids finish on their own, and times in the bot's messages use this zone. A name "
        "like Europe/Amsterdam or America/New_York."),
    "SERVER_REGION": Entry(
        "guild", "Region", "The region your guild plays in. Used for Blizzard and WarcraftLogs lookups.",
        choices=[("eu", "Europe"), ("us", "Americas & Oceania"), ("kr", "Korea"), ("tw", "Taiwan"),
                 ("cn", "China")]),
    "CHARACTER_RULESETS": Entry(
        "guild", "Your ruleset",
        "Character lookups and applications flag characters on another ruleset. None picked: any ruleset.",
        widget="choice_list", choices=[(1, "PvP"), (2, "Normal"), (3, "Roleplay"), (15, "Roleplay PvP")]),
    "MOD_ROLE_ID": Entry(
        "discord", "Moderator role",
        "Members with this role can use moderator commands and this dashboard. Members with the Manage Roles "
        "permission count as moderators too."),
    "MODERATOR_CHANNEL_ID": Entry(
        "discord", "Moderator channel",
        "Where moderators talk. Notifications go here unless they have their own channel, and attendance "
        "updates are mirrored here."),

    # --- Dashboard access ------------------------------------------------------------------
    "WEB_ACCESS_ADMIN_ROLE_IDS": Entry(
        "access", "Admin roles",
        "Members with one of these roles are dashboard admins: they can change settings and API keys, run the "
        "setup guide and maintenance tools, restart the bot and read the console output. The server owner and "
        "the admins named in the bot's startup file always are. Moderators manage the guild pages (moderator "
        "role: Moderation tab); reviewers open applications (reviewer role: Applications tab).",
        widget="role_set"),
    "WEB_ACCESS_VIEWER_ENABLED": Entry(
        "access", "Viewer access",
        "Lets members with a viewer role open the general pages (Overview, Guild roster, Leveling, Crafting) "
        "without changing anything. Off: only admins, moderators and reviewers can log in."),
    "WEB_ACCESS_VIEWER_ROLE_IDS": Entry(
        "access", "Viewer roles",
        "Members with one of these roles can read the general pages while viewer access is on.",
        widget="role_set"),

    # --- Features: on / off ------------------------------------------------------------
    "FEATURE_ANNOUNCEMENTS_ENABLED": Entry("features", "Announcements", "/announce and the Announcements page."),
    "FEATURE_EMOJI_ADMIN_ENABLED": Entry("features", "Emoji", "Adding item and spell icons as emoji on the "
                                                              "Emoji page."),
    "FEATURE_POLLS_ENABLED": Entry("features", "Polls", "/poll and the Polls page."),
    "FEATURE_ROSTER_ENABLED": Entry("features", "Guild roster", "Characters linked to members: /character and the "
                                                                "Roster page."),
    "FEATURE_LEVELING_ENABLED": Entry("features", "Leveling", "Leveling leaderboard and milestone announcements. "
                                                              "Needs the guild roster."),
    "FEATURE_CRAFTING_ENABLED": Entry("features", "Crafting", "The crafting channel and the Crafting page: who in "
                                                              "the guild can make what. Needs the guild roster."),
    "FEATURE_RANK_SYNC_ENABLED": Entry("features", "Rank sync",
                                       "The Rank sync page: members whose Discord role says a higher rank than they "
                                       "have in the guild. Needs the guild roster."),
    "FEATURE_NAME_TAGS_ENABLED": Entry("features", "Name tags",
                                       "Puts a tag like <R> in front of the names of members with the Regular role, "
                                       "and the Name tags page to fix existing names."),
    "FEATURE_AUCTION_PRICES_ENABLED": Entry("features", "Auction prices",
                                            "The Auction prices page, and answers to \"price [Item]\" in the guild "
                                            "chat channel."),
    "FEATURE_ATTENDANCE_ENABLED": Entry("features", "Attendance", "/checkattendance and the attendance messages."),
    "FEATURE_RAID_SUMMARY_ENABLED": Entry("features", "Raid summaries", "/raidsummary and the raid recaps."),
    "FEATURE_RAID_LOGS_ENABLED": Entry("features", "Raid logs", "Reposting and tagging new WarcraftLogs reports. "
                                                                "Needs Raid summaries and Attendance."),
    "FEATURE_TIER_RETROSPECTIVE_ENABLED": Entry("features", "Tier recap", "/tier-recap. Needs Raid summaries."),
    "FEATURE_NOTIFICATIONS_ENABLED": Entry("features", "Notifications", "Alerts for moderators about restarts, "
                                                                        "updates, errors and dashboard changes."),
    "FEATURE_AUDIT_LOG_ENABLED": Entry("features", "Audit log of Discord actions",
                                       "Records the commands, buttons and forms members use in Discord. Dashboard "
                                       "actions are always recorded."),

    # --- Announcements -------------------------------------------------------------------
    "ANNOUNCEMENT_SANDBOX_CHANNEL_ID": Entry(
        "announcements", "Drafts channel",
        "A moderator-only channel where /announce and /tier-recap post drafts to edit before publishing."),

    # --- Applications --------------------------------------------------------------------
    "GEAR_CHECK_CHANNEL_ID": Entry(
        "applications", "Apply channel",
        "Where new members apply. The bot pins a short explainer with a Start application button here. You can "
        "rename the channel in Discord freely."),
    "REVIEW_CHANNEL_ID": Entry(
        "applications", "Review channel",
        "Where applications are posted for approval. They're also on the dashboard's Applications page."),
    "APPROVER_ROLE_ID": Entry(
        "applications", "Reviewer role",
        "Members with this role can approve, deny or reset applications, in Discord and on the dashboard's "
        "Applications page, even without being moderators. Moderators always can. Others can read the review "
        "channel without acting on it."),
    "FRESH_ROLE_ID": Entry("applications", "Role for approved applicants", "Given when an application is approved."),
    "FRESH_EXEMPT_ROLE_IDS": Entry(
        "applications", "Roles that skip the approval role",
        "Members who already have one of these roles keep them: they don't get the approval role or a new "
        "nickname when approved again.", widget="role_set"),
    "AUTO_ROLE_IDS": Entry(
        "applications", "Class and role roles",
        "Given on approval, matching the main role and class the applicant picked.", widget="role_map"),
    "MAX_SCREENSHOTS": Entry("applications", "Screenshots per application",
                             "How many screenshots an applicant can attach (1 to 9)."),
    "ARCHIVE_ENABLED": Entry("applications", "Archive command",
                             "/applications archive (or Archive on the dashboard) moves decided applications to the archive channel."),
    "ARCHIVE_CHANNEL_ID": Entry("applications", "Archive channel", "Where archived applications are moved to."),
    "GEARCHECK_MIN_LEVEL": Entry("applications", "Minimum level",
                                 "The review card shows whether the applicant meets it. 0: no minimum.",
                                 unit="level"),
    "GEARCHECK_MIN_ITEM_LEVEL": Entry("applications", "Minimum item level",
                                      "Equipped item level the review card checks. 0: no minimum.",
                                      unit="item level"),
    "GEARCHECK_ENCHANT_SLOTS": Entry("applications", "Slots that need an enchant",
                                     "An item in one of these slots without an enchant is flagged.",
                                     widget="choice_list", choices=_SLOTS),
    "GEARCHECK_EXPECTED_SLOTS": Entry("applications", "Slots that should be filled",
                                      "An empty one is flagged.", widget="choice_list", choices=_SLOTS,
                                      advanced=True),
    "GEARCHECK_PROFILE_URL": Entry("applications", "Character profile link",
                                   "A link on the review card, e.g. to the armory. {region} and {slug} (like "
                                   "eggmike-thewhite) are filled in. Empty: no link.", advanced=True),
    "APPLICATION_STATISTICS_TITLE": Entry(
        "applications", "Statistics heading",
        "The heading above the statistics on the application card, e.g. Raid boss kills. Which statistics: "
        "Applications, Card statistics. Empty: no heading."),
    "APPLICATION_WARCRAFTLOGS_ENABLED": Entry(
        "applications", "Include WarcraftLogs parses",
        "Adds the applicant's parses in the raids that count (Raid tiers) to the application card and "
        "/lookup: healing for healers, damage for everyone else."),
    "APPLICATION_REQUIRE_KNOWN_CHARACTER": Entry(
        "applications", "Only characters Blizzard knows",
        "An applicant's character must be found on Blizzard: by its profile, or on your guild's roster when its "
        "profile is hidden. Off: a character that isn't found can still apply, with its class picked by hand."),
    "APPLICATION_FAILED_LOOKUP_LIMIT": Entry(
        "applications", "Names not found before a pause",
        "How many names that can't be found one person may try before waiting 15 minutes. Stops someone from "
        "trying names over and over. 0: no limit.", advanced=True),
    "OXM_REGISTER_COMMAND_ID": Entry(
        "applications", "OXM.gg /register command ID",
        "Turns /register in the approval message into a clickable command. Only change it if OXM.gg changes it.",
        advanced=True),

    # --- Attendance ------------------------------------------------------------------------
    "ATTENDANCE_CHANNEL_ID": Entry("attendance", "Attendance channel",
                                   "Where the main raids that count and the attendance overview are posted."),
    "REGULAR_ROLE_ID": Entry("attendance", "Regular role", "The role given to members who raid regularly."),
    "ORGANIZER_ROLE_ID": Entry("attendance", "Organizer role", "Members with this role can tag raids as main "
                                                               "or alt raids. Moderators always can."),
    "ATTENDANCE_WINDOW": Entry("attendance", "Raids that count",
                               "How many of the most recent main raids are looked at.", unit="raids"),
    "ATTENDANCE_MIN_ATTENDED": Entry("attendance", "Raids needed for Regular",
                                     "How many of those a member must attend to become or stay Regular.",
                                     unit="raids"),
    "ATTENDANCE_MIN_KILLS_PER_LOG": Entry("attendance", "Boss kills to count as present",
                                          "How many boss kills in one raid count as attending it.", unit="kills"),

    # --- Raid logs -------------------------------------------------------------------------------
    "RAID_LOGS_CHANNEL_ID": Entry("raid_logs", "WarcraftLogs channel",
                                  "Where your WarcraftLogs webhook posts new reports. The bot reads the links "
                                  "and fetches the rest from WarcraftLogs. Empty: add reports on the Raids page."),
    "RAID_LOGS_REPOST_CHANNEL_ID": Entry("raid_logs", "Raid-log channel",
                                         "Where each raid night gets a message with its logs and the buttons to "
                                         "tag and finish it. Empty: raids are only on the Raids page."),
    "RAID_LOG_AUTO_SUMMARIZE_TIME": Entry(
        "raid_logs", "Finish raids automatically at",
        "Raids tagged main or alt that weren't finished by hand are finished at this time, and untagged ones are "
        "closed (24-hour clock, the guild's time zone). A time before 12:00 means the next morning: a raid that "
        "goes on past midnight then stays on the same raid night.", unit="HH:MM"),
    "RAID_LOG_DUPLICATE_WINDOW_MINUTES": Entry(
        "raid_logs", "Same raid when logs start within",
        "Logs of the same raid started this close together go on one raid night (several people logging).",
        unit="minutes", advanced=True),
    "RAID_LOG_SAME_RAID_OVERLAP": Entry(
        "raid_logs", "Same raid group when players overlap",
        "A log that covers several raids (for example everyone in Onyxia, then two Hyjal groups) is split per "
        "raid. Each part joins the raid night of that raid and day it shares at least this share of players "
        "with; otherwise it gets a raid night of its own.",
        unit="%", advanced=True),
    "RAID_LOG_SKIP_DUNGEONS": Entry(
        "raid_logs", "Leave dungeons out",
        "Dungeon runs in a log (for example when a logger keeps logging after the raid) don't become a raid "
        "night and aren't posted; the raid in the same log still is, ending at its last raid fight."),

    "RAID_MAIN_DAYS": Entry(
        "raid_logs", "Main raid days",
        "The days your main raids are on. A raid night of a current raid on one of these days, started in the "
        "times below, is suggested as a main raid; at other times as an alt raid. None picked: no main or alt "
        "suggestions.", widget="choice_list", choices=WEEKDAYS),
    "RAID_MAIN_START_EARLIEST": Entry(
        "raid_logs", "Main raids start from",
        "The earliest time the first log of a main raid starts (24-hour clock, the guild's time zone).",
        unit="HH:MM"),
    "RAID_MAIN_START_LATEST": Entry(
        "raid_logs", "Main raids start until",
        "The latest time the first log of a main raid starts.", unit="HH:MM"),
    "RAID_LOG_AUTO_TAG": Entry(
        "raid_logs", "Tag suggestions",
        "What the bot does with its guess of the raid night's tag. Tagging it itself does so once: an organizer "
        "can still change or reset the tag.",
        choices=[("off", "Nothing"), ("suggest", "Suggest it (the organizer clicks)"),
                 ("tag", "Tag the raid night itself")]),
    "RAID_LOG_IDLE_MINUTES": Entry(
        "raid_logs", "Raid is over after",
        "A raid night whose logs had boss fights and got nothing new for this long is over. 0: raids only end at "
        "the time above. A log left running keeps a raid going until that time.", unit="minutes"),
    "RAID_LOG_FINISH_WHEN_OVER": Entry(
        "raid_logs", "Finish raids when they're over",
        "Main and alt raids are finished as soon as they're over instead of at the time above. If the raid "
        "carries on later that day, its logs are read again."),
    "RAID_LOG_CHECK_MINUTES": Entry(
        "raid_logs", "Check running raids every",
        "How often the logs of running raids are checked for new fights. Each check uses a little of "
        "WarcraftLogs' hourly limit.", unit="minutes", advanced=True),

    "RAID_AFTER_MAIN": Entry(
        "raid_logs", "After a main raid",
        "What happens once a main raid is finished. Posting the summary right away leaves out the loot: add it "
        "afterwards with the 🎁 button on the summary. Attendance is updated either way.", choices=RAID_AFTER),
    "RAID_AFTER_ALT": Entry(
        "raid_logs", "After an alt raid",
        "What happens once an alt raid is finished.", choices=RAID_AFTER),

    # --- Raid summaries ---------------------------------------------------------------------------
    "RAID_SUMMARY_FORUM_CHANNEL_ID": Entry(
        "raid_summary", "Summary forum",
        "The forum channel each raid summary is posted in, as a new post. Create the tier and clear-status tags "
        "in the forum first."),
    "PARSE_HIGHLIGHT_THRESHOLD": Entry("raid_summary", "Highlight parses from",
                                       "Parses at or above this are named in the summary.", unit="percentile"),
    "RAID_SUMMARY_ANALYSIS_URL": Entry(
        "raid_summary", "Analysis link",
        "An extra link under the log link, e.g. to an analysis site that covers your game. {report} is filled in "
        "with the report's code. Empty: no extra link.", advanced=True),
    "TRACKED_DEBUFFS": Entry("raid_summary", "Tracked debuffs", "Debuff uptimes shown in the summary, by name.",
                             widget="text_list"),
    "TRACKED_BUFFS": Entry("raid_summary", "Tracked buffs", "Buff uptimes shown in the summary, by name.",
                           widget="text_list"),
    "TRACKED_BOSS_ONLY_ABILITIES": Entry("raid_summary", "Boss-only uptimes",
                                         "Tracked abilities whose uptime is only shown for boss fights.",
                                         widget="text_list"),
    "CLEAR_STATUS_TAG_NAMES": Entry("raid_summary", "Clear-status tag names",
                                    "The names the full clear and progress tags are found by, or created with, "
                                    "when none is picked above.", advanced=True),
    "RAID_SUMMARY_CREATE_TAGS": Entry(
        "raid_summary", "Create missing forum tags",
        "The bot creates the forum tags a summary needs when the forum doesn't have them: one per raid that counts, "
        "Full clear / Progress and Main raid / Alt raid. It needs the Manage Channels permission on the forum. "
        "Discord allows 20 tags per forum; the bot never deletes tags."),
    "RAID_TIER_BANNERS": Entry("raid_summary", "Tier banners", "Banner image per raid name (a file on the server, or a web address).",
                               advanced=True),
    "TRACKED_POTION_BUFF_SPELL_IDS": Entry("raid_summary", "Potions counted",
                                           "Potion name and the spell ID of the buff it gives.", advanced=True),
    "TRACKED_POTION_ITEM_IDS": Entry("raid_summary", "Potion icons", "Potion name and item ID, for its icon.",
                                     advanced=True),
    "TRACKED_ABILITY_ICON_SPELL_IDS": Entry("raid_summary", "Ability icons",
                                            "Spell ID per tracked ability, for its icon.", advanced=True),
    "TOP_INTERRUPTERS_ICON_SPELL_ID": Entry("raid_summary", "Interrupts icon", "Spell ID whose icon heads the "
                                                                               "interrupts list.", advanced=True),
    "TOP_DISPELLERS_ICON_SPELL_ID": Entry("raid_summary", "Dispels icon", "Spell ID whose icon heads the dispels "
                                                                          "list.", advanced=True),
    "EXCLUDED_ENCOUNTER_IDS": Entry("raid_summary", "Ignored bosses",
                                    "Encounter IDs left out of every stat, e.g. old raids farmed in the same log.",
                                    widget="number_list", advanced=True),
    "EXCLUDED_TRASH_FIGHT_NAMES": Entry("raid_summary", "Ignored trash", "Trash fights left out of every stat, by "
                                                                         "name.", widget="text_list", advanced=True),

    # --- Raid tiers --------------------------------------------------------------------------------
    "RAID_ZONE_IDS": Entry(
        "raid_tiers", "Current raids",
        "The raids that count now, most important first. Parses on applications, raid summaries and attendance "
        "use these. The list is read from WarcraftLogs once a day.", widget="choice_list",
        choices=raids.zone_choices),
    "RAID_PREVIOUS_ZONE_IDS": Entry(
        "raid_tiers", "Earlier raids",
        "Raids from before, still shown on applications and accepted for raid summaries.",
        widget="choice_list", choices=raids.zone_choices),

    # --- Polls -------------------------------------------------------------------------------------------
    "POLL_CREATE_MOD_ONLY": Entry("polls", "Only moderators can start polls",
                                  "Off: everyone can use /poll create. Whoever starts a poll can always manage it."),
    "POLL_DEFAULT_MAX_VOTES_PER_MEMBER": Entry("polls", "Votes per member", "1 = one vote each; more = pick "
                                                                            "favourites.", unit="votes"),
    "POLL_DEFAULT_ALLOW_VOTE_CHANGE": Entry("polls", "Members can change their vote"),
    "POLL_DEFAULT_LIVE_RESULTS": Entry("polls", "Show results while voting",
                                       "Off: the results are revealed when the poll closes."),
    "POLL_DEFAULT_SHOW_VOTERS": Entry("polls", "Show who voted for what", "Off: only totals are shown."),
    "POLL_DEFAULT_SHOW_AUTHORS": Entry("polls", "Show who added each option"),
    "POLL_DEFAULT_COLLECT_FIRST": Entry("polls", "Collect options before voting",
                                        "When members can add options: first collect them, then open voting. Off: "
                                        "adding and voting at the same time."),
    "POLL_DEFAULT_MAX_ADDS_PER_MEMBER": Entry("polls", "Options each member can add", unit="options"),
    "POLL_FOOTER": Entry("polls", "Footer", "Small print under every poll. Empty: none."),

    # --- Guild roster -------------------------------------------------------------------------------------
    "GUILD_ROSTER_GUILD": Entry("roster", "Guild name in the game",
                                "Exactly as in the game, e.g. Encore. Every member and their level is read from "
                                "Blizzard. Empty: only characters members link themselves are tracked."),
    "GUILD_ROSTER_CHANNEL_ID": Entry("roster", "Roster channel",
                                     "The bot keeps the guild roster posted here (class, level, character and "
                                     "member) and updates it when it changes. Best a channel only the bot can "
                                     "post in. Empty: not posted."),
    "GUILD_ROSTER_POST_MIN_LEVEL": Entry("roster", "List characters from level",
                                         "The posted roster leaves out lower characters, except members' mains.",
                                         unit="level"),
    "CRAFTING_CHANNEL_ID": Entry("crafting", "Crafting channel",
                                 "The bot keeps the guild's crafting posted here: professions with their crafters "
                                 "and the featured recipes (Crafting page). Best a channel only the bot can post in. "
                                 "Empty: not posted."),
    "CRAFTING_SHOW_PROFESSIONS": Entry("crafting", "List every profession",
                                       "Each profession with its crafters and their skill. Off: only the featured "
                                       "recipes."),
    "CRAFTING_HIDE_UNKNOWN_RECIPES": Entry("crafting", "Only list recipes someone can make",
                                           "Featured recipes nobody in the guild knows yet are left out of the "
                                           "channel. They stay on the Crafting page, marked as hidden."),
    "CRAFTING_SHOW_LOCKPICKING": Entry("crafting", "List lockpickers",
                                       "The rogues with maximum Lockpicking, in their own message in the crafting "
                                       "channel. You mark them on the Crafting page (the game doesn't report it)."),
    "CRAFTING_CRAFTERS_PER_PROFESSION": Entry("crafting", "Crafters per profession",
                                              "At most this many per profession in the channel, highest skill first. "
                                              "The Crafting page shows them all.", unit="crafters", advanced=True),
    "RANK_SYNC_CHANNEL_ID": Entry("rank_sync", "Rank sync channel",
                                  "The bot keeps the members to promote in the game posted here, and updates it when "
                                  "it changes. Best a channel only moderators see. The rules are on the Rank sync "
                                  "page. Empty: not posted."),
    "NAME_TAG_PREFIX": Entry("name_tags", "Tag",
                             "Put in front of the server name of members with the Regular role (Settings, "
                             "Attendance), followed by a space: <R> Moffel. Changing it doesn't rename anyone: use the "
                             "Name tags page for that."),
    "NAME_TAG_AUTO_ADD": Entry("name_tags", "Add when someone becomes Regular",
                               "The bot adds the tag to someone's name as soon as they get the Regular role. Also "
                               "used when the bot renames an approved applicant who's already Regular."),
    "NAME_TAG_AUTO_REMOVE": Entry("name_tags", "Remove when someone stops being Regular",
                                  "The bot takes the tag off someone's name as soon as they lose the Regular role."),
    "AUCTION_PRICE_CHANNEL_ID": Entry("auction", "Guild chat channel",
                                      "The channel linked to the in-game guild chat. When someone writes e.g. "
                                      "\"price [Linen Cloth]\" there, the bot answers with the auction house "
                                      "price. Empty: the bot doesn't answer."),
    "AUCTION_PRICE_TRIGGERS": Entry("auction", "Price questions",
                                    "Words that ask for a price when they come right before an [Item], e.g. "
                                    "price, price check, what is the price of. Case doesn't matter. Try messages "
                                    "on the Auction prices page.", widget="text_list"),
    "AUCTION_PRICE_ANSWER_IN": Entry("auction", "Answer by",
                                     "A direct message keeps the guild chat clean: only the player who asked sees "
                                     "the price.", choices=[("dm", "Direct message to the player who asked"),
                                                            ("channel", "A reply in a channel (below)")]),
    "AUCTION_PRICE_ANSWER_CHANNEL_ID": Entry("auction", "Answer channel",
                                             "Where answers go when they're not a direct message (and when a direct "
                                             "message can't be delivered), mentioning the player who asked. Empty: "
                                             "the guild chat channel itself."),
    "AUCTION_PRICE_DM_FALLBACK": Entry("auction", "Answer in the channel when a DM fails",
                                       "Some players don't accept direct messages from server members. On: they get "
                                       "the answer in the answer channel instead. Off: they get no answer."),
    "AUCTION_PRICE_TRIGGER_AFTER_ITEM": Entry("auction", "Also after the item",
                                              "Answer too when the words end the message after the item, e.g. "
                                              "\"[Iron Bar] price?\". Try messages on the Auction prices page."),
    "AUCTION_PRICE_COOLDOWN_SECONDS": Entry("auction", "Answer the same item once per",
                                            "So a burst of the same question doesn't flood the chat.",
                                            unit="seconds", advanced=True),
    "AUCTION_REFRESH_MINUTES": Entry("auction", "Check for new prices every",
                                     "Blizzard renews auction house data about once an hour.", unit="minutes",
                                     advanced=True),
    "AUCTION_RULESET_ID": Entry("auction", "Ruleset",
                                "Which ruleset's auction houses to read. Easiest picked on the Auction prices page.",
                                advanced=True),
    "AUCTION_HOUSE_ID": Entry("auction", "Auction house",
                              "Your auction house. Pick it on the Auction prices page, which can compare the "
                              "houses to find yours.", advanced=True),
    "GUILD_ROSTER_POST_LAYOUT": Entry("roster", "Layout",
                                      "Compact reads well on phones: a line per character with alt and professions "
                                      "in small text under it. Table lines everything up in columns, which looks "
                                      "best on a computer but wraps badly on a phone.",
                                      choices=[("compact", "Compact (phones and computers)"),
                                               ("table", "Table (computers)")]),
    "GUILD_ROSTER_PROFESSIONS_BUTTON": Entry("roster", "\"Show professions\" button",
                                             "When the posted roster leaves professions out, members can press this "
                                             "button to see the roster with professions. Only they see it."),
    "GUILD_ROSTER_POST_PROFESSIONS": Entry("roster", "Show professions on the post",
                                           "Each character's professions with their skill, e.g. Enchanting 200/225, "
                                           "on the posted roster, for everyone. Updated after the player logs out. Off: "
                                           "members can still see them with the \"Show professions\" button."),
    "GUILD_ROSTER_SELF_SERVICE": Entry("roster", "Members link their own characters",
                                       "With the Claim button under the posted roster, or /character link. Off: only moderators link characters."),
    "GUILD_ROSTER_REFRESH_MINUTES": Entry("roster", "Read the guild roster every",
                                          "Blizzard refreshes the roster every few hours itself.", unit="minutes",
                                          advanced=True),

    # --- Leveling ----------------------------------------------------------------------------------------
    "LEVELING_CHANNEL_ID": Entry("leveling", "Announcement channel",
                                 "Where milestones are announced. Empty: no announcements."),
    "LEVELING_MILESTONES": Entry("leveling", "Milestones", "Levels that get an announcement.",
                                 widget="number_list"),
    "LEVELING_ANNOUNCE_ALTS": Entry("leveling", "Announce alts too",
                                    "Off: only a member's main, and characters nobody has linked yet."),
    "LEVELING_REFRESH_MINUTES": Entry("leveling", "Check for new levels every",
                                      "Blizzard updates a character when the player logs out, so a level-up shows up "
                                      "this long after logging out at most.", unit="minutes"),

    # --- Notifications ---------------------------------------------------------------------------------
    "NOTIFICATIONS_CHANNEL_ID": Entry("notifications", "Channel", "Empty: the moderator channel."),
    "NOTIFY_BOT_STATUS": Entry("notifications", "Restarts, updates and outages",
                               "When the bot is back after a restart or update, stopped unexpectedly, or lost its "
                               "connection to Discord for a while."),
    "NOTIFY_ERRORS": Entry("notifications", "Errors", "How many errors and where from. The details stay in the "
                                                      "System log."),
    "NOTIFY_ERRORS_EVERY_MINUTES": Entry("notifications", "At most one error report every", unit="minutes"),
    "NOTIFY_DASHBOARD_CHANGES": Entry("notifications", "Dashboard changes",
                                      "Settings, API keys, setup, restarts and bot message edits."),
    "NOTIFY_ANNOUNCEMENTS": Entry("notifications", "Announcements", "Published, edited or deleted from the "
                                                                    "dashboard."),

    # --- Blizzard ------------------------------------------------------------------------------------
    "GAME_VERSION": Entry("blizzard", "Game", "Characters are kept per game, so switching keeps them apart.",
                          choices=[("forever", "WoW Forever")], advanced=True),
    "BLIZZARD_LOCALE": Entry("blizzard", "Language", "Language of names from Blizzard (classes, items, rulesets).",
                             choices=[("en_GB", "English (UK)"), ("en_US", "English (US)"), ("de_DE", "German"),
                                      ("fr_FR", "French"), ("es_ES", "Spanish"), ("it_IT", "Italian"),
                                      ("pt_BR", "Portuguese"), ("ru_RU", "Russian")]),
    "BLIZZARD_STATIC_NAMESPACE": Entry("blizzard", "Game data namespace",
                                       "For classes, specs and items. The region is added automatically.",
                                       advanced=True),
    "BLIZZARD_DYNAMIC_NAMESPACE": Entry("blizzard", "Ruleset namespace",
                                        "For rulesets and auction houses. The region is added automatically.",
                                        advanced=True),
    "BLIZZARD_PROFILE_NAMESPACE": Entry("blizzard", "Character namespace", "For characters and accounts. The region "
                                                                           "is added automatically.", advanced=True),
    "ITEM_LINK_URL": Entry(
        "blizzard", "Item link",
        "Item names on applications and in the character lookup link here, e.g. to Wowhead. {id} is filled in "
        "with the item's number. Empty: names aren't links."),
    "SPELL_LINK_URL": Entry(
        "blizzard", "Spell link",
        "Spells on the dashboard (e.g. the Emoji page) link here. {id} is filled in with the spell's number. "
        "Empty: no links."),
    "WOWHEAD_TOOLTIPS_ENABLED": Entry(
        "blizzard", "Wowhead tooltips on the dashboard",
        "Hovering an item or spell link shows its Wowhead tooltip. This loads Wowhead's tooltip script into the "
        "dashboard; turn it off to use plain links only."),
    "CHARACTER_LOOKUP_PATHS": Entry(
        "blizzard", "Character lookup paths",
        "Tried in order until one answers; {name} and {surname} are filled in. Try paths in the "
        "Blizzard API explorer (Maintenance) first.", widget="text_list", advanced=True),

    # --- WarcraftLogs --------------------------------------------------------------------------------------
    "WARCRAFTLOGS_SITE": Entry(
        "warcraftlogs", "WarcraftLogs site",
        "The WarcraftLogs site of the game you play, e.g. forever.warcraftlogs.com. Report and character links "
        "use it too."),
    "WARCRAFTLOGS_GUILD_ID": Entry(
        "warcraftlogs", "Your guild on WarcraftLogs",
        "The number at the end of your guild's WarcraftLogs page address, e.g. 838084 for "
        "forever.warcraftlogs.com/guild/id/838084. Its name and server are read from WarcraftLogs."),
    "WARCRAFTLOGS_CACHE_HOURS": Entry(
        "warcraftlogs", "Reuse a character's parses for",
        "Within this time, applications and lookups of the same character reuse the parses already read, "
        "which saves WarcraftLogs' hourly limit. Refresh on a card reads them again.", unit="hours",
        advanced=True),
    "WARCRAFTLOGS_RESERVE_POINTS": Entry(
        "warcraftlogs", "Keep for raid summaries",
        "When fewer WarcraftLogs points than this are left in the hour, character lookups use what was read "
        "before, so raid summaries still work. Your bots share one API key and its points.", unit="points",
        advanced=True),
    "SERVER_SLUG": Entry("warcraftlogs", "Realm (without a guild)",
                         "Only when no guild is set above: your realm as it appears in WarcraftLogs character "
                         "links.", advanced=True),
    "GUILD_NAME": Entry("warcraftlogs", "Guild name (without a guild)",
                        "Only when no guild is set above: your guild's name exactly as on WarcraftLogs.",
                        advanced=True),

    # --- Item & spell icons ------------------------------------------------------------------------------
    "EMOJI_BLIZZARD_NAMESPACES": Entry(
        "icons", "Blizzard game data to search",
        "Searched in this order until one has the item or spell.", widget="choice_list",
        choices=[("static-forever", "WoW Forever"), ("static-classic", "TBC Anniversary (progression Classic)"),
                 ("static-classic1x", "Classic Era"), ("static", "The modern game (retail)")]),
    "EMOJI_WOWHEAD_FALLBACK": Entry("icons", "Ask Wowhead when Blizzard can't help",
                                    "For items and spells Blizzard doesn't know, and for icon names."),
    "WOWHEAD_DATA_ENV": Entry("icons", "Wowhead game version",
                              "Which game Wowhead lookups are for: names and icons of items and spells "
                              "Blizzard doesn't have yet, such as new raid loot in raid summaries.",
                              choices=[(16, "WoW Forever"), (1, "Modern game"), (4, "Classic Era"),
                                       (5, "TBC Classic")],
                              advanced=True),

    # --- Logging ----------------------------------------------------------------------------------------------
    "SYSTEM_LOG_LEVEL": Entry(
        "logging", "Console messages to keep",
        "Which of the bot's console messages are copied into the System log. Starts, stops and updates are "
        "always kept.",
        choices=[("OFF", "None"), ("ERROR", "Errors"), ("WARNING", "Warnings and errors"),
                 ("INFO", "Everything (noisy)")]),
    "SYSTEM_LOG_RETENTION_DAYS": Entry("logging", "Keep the System log for", "0 keeps everything.", unit="days"),
    "LOG_LEVEL": Entry("logging", "Console detail", "How much the bot writes to its console.", choices=LOG_LEVELS,
                       advanced=True),
    "LOG_DISCORD_LIBRARY_LEVEL": Entry("logging", "Discord connection detail",
                                       "How much the Discord library writes to the console. Debug is very noisy.",
                                       choices=LOG_LEVELS, advanced=True),
    "DEBUG_COMMANDS_ENABLED": Entry("logging", "One-time import commands",
                                    "/raidsummary-bulk, for importing old raid reports in one go.",
                                    advanced=True),

    # --- Audit log -------------------------------------------------------------------------------------------
    "AUDIT_LOG_RETENTION_DAYS": Entry("audit", "Keep the audit log for", "0 keeps everything.", unit="days"),
    "AUDIT_LOG_MAX_BYTES": Entry("audit", "Audit text file size",
                                 "The audit.log file on the server starts a new file at this size.", unit="bytes",
                                 advanced=True),
    "AUDIT_LOG_BACKUP_COUNT": Entry("audit", "Old audit text files to keep", unit="files", advanced=True),
}
