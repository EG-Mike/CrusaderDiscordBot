"""
Dashboard API for the Regular name tag (name_tags.py, cogs/name_tags.py).

  GET   /api/name-tags         the tag and its settings, and the members whose name doesn't match
                               their role: Regulars without the tag ("missing") and tagged members
                               who aren't Regular ("stale")
  POST  /api/name-tags/apply   {"add": [member ids], "remove": [member ids]}: rename those members

Moderators only. Each member is checked again before renaming, so a stale
list can't tag someone who isn't Regular (or untag a Regular). Renames are
audited (who, how many, which members). Discord IDs travel as strings.
"""

import config
import name_tags
from webapi import auth
from webapi.common import BOT_KEY, BadRequest, actor_label, audit, error, forbidden_unless, json_response, read_json

LEVEL = "moderator"
MAX_PER_REQUEST = 500


def _guard(request):
    denied = forbidden_unless(request, LEVEL, "name tags")
    if denied:
        return denied, None
    guild = auth.guild_for(request.app[BOT_KEY])
    if guild is None:
        return error("The bot isn't connected to the server right now. Try again in a minute.", 503), None
    return None, guild


async def overview(request):
    denied, guild = _guard(request)
    if denied:
        return denied
    role = guild.get_role(name_tags.role_id()) if name_tags.role_id() else None
    body = {
        "problem": name_tags.problem() or (None if role else "The Regular role (Settings, Attendance) isn't in "
                                                              "the server."),
        "tag": name_tags.tag(),
        "role": {"id": str(role.id), "name": role.name} if role else None,
        "auto_add": bool(config.NAME_TAG_AUTO_ADD),
        "auto_remove": bool(config.NAME_TAG_AUTO_REMOVE),
        "can_manage_nicknames": bool(guild.me.guild_permissions.manage_nicknames),
    }
    if body["problem"] is None:
        body.update(name_tags.scan(guild))
    return json_response(body)


def _ids(body: dict, key: str) -> list:
    values = body.get(key) or []
    if not isinstance(values, list):
        raise BadRequest("Send the members as a list.")
    try:
        return list(dict.fromkeys(int(v) for v in values))
    except (TypeError, ValueError):
        raise BadRequest("Unknown member.") from None


async def apply(request):
    denied, guild = _guard(request)
    if denied:
        return denied
    if name_tags.problem():
        return error(name_tags.problem(), 409)
    try:
        body = await read_json(request)
        add, remove = _ids(body, "add"), _ids(body, "remove")
    except BadRequest as exc:
        return error(str(exc), 400)
    if not add and not remove:
        return error("Pick at least one member.", 400)
    if len(add) + len(remove) > MAX_PER_REQUEST:
        return error(f"Pick at most {MAX_PER_REQUEST} members at a time.", 400)

    reason = f"Name tag, by {actor_label(request)} on the dashboard"
    added = await name_tags.rename_many(guild, add, True, reason)
    removed = await name_tags.rename_many(guild, remove, False, reason)
    parts = []
    if added["renamed"]:
        parts.append(f"added the tag to {len(added['renamed'])}")
    if removed["renamed"]:
        parts.append(f"removed it from {len(removed['renamed'])}")
    if parts:
        audit(request, "name_tag", "name_tags.apply", f"Name tags: {' and '.join(parts)} member(s)",
              details={"added": added["renamed"], "removed": removed["renamed"],
                       "failed": [f["name"] or f["id"] for f in added["failed"] + removed["failed"]]})
    return json_response({"added": added, "removed": removed})


def register(app):
    app.router.add_get("/api/name-tags", overview)
    app.router.add_post("/api/name-tags/apply", apply)
