import os
import asyncio
import httpx
from mcp.server.fastmcp import FastMCP

TOKEN = os.environ["DISCORD_BOT_TOKEN"]
GUILD = os.environ["DISCORD_GUILD_ID"]
API = "https://discord.com/api/v10"

mcp = FastMCP(
    "discord-builder",
    host=os.environ.get("HOST", "0.0.0.0"),
    port=int(os.environ.get("PORT", "8000")),
)

PERMS = {
    "create_instant_invite": 1 << 0, "kick_members": 1 << 1, "ban_members": 1 << 2,
    "administrator": 1 << 3, "manage_channels": 1 << 4, "manage_guild": 1 << 5,
    "add_reactions": 1 << 6, "view_audit_log": 1 << 7, "stream": 1 << 9,
    "view_channel": 1 << 10, "send_messages": 1 << 11, "manage_messages": 1 << 13,
    "embed_links": 1 << 14, "attach_files": 1 << 15, "read_message_history": 1 << 16,
    "mention_everyone": 1 << 17, "use_external_emojis": 1 << 18, "connect": 1 << 20,
    "speak": 1 << 21, "mute_members": 1 << 22, "deafen_members": 1 << 23,
    "move_members": 1 << 24, "use_vad": 1 << 25, "change_nickname": 1 << 26,
    "manage_nicknames": 1 << 27, "manage_roles": 1 << 28,
    "create_public_threads": 1 << 35, "send_messages_in_threads": 1 << 38,
    "moderate_members": 1 << 40,
}

TYPES = {"text": 0, "voice": 2, "category": 4, "announcement": 5, "stage": 13, "forum": 15}


def bits(names):
    total = 0
    for n in names or []:
        if n not in PERMS:
            raise ValueError(f"Unknown permission: {n}")
        total |= PERMS[n]
    return total


def color_int(c):
    if not c:
        return 0
    return int(str(c).lstrip("#"), 16)


async def api(method, path, **kw):
    async with httpx.AsyncClient(timeout=30) as client:
        while True:
            r = await client.request(
                method, API + path,
                headers={"Authorization": f"Bot {TOKEN}"}, **kw,
            )
            if r.status_code == 429:
                await asyncio.sleep(r.json().get("retry_after", 1) + 0.1)
                continue
            if r.status_code >= 400:
                raise RuntimeError(f"Discord {r.status_code}: {r.text}")
            return r.json() if r.content else None


async def role_map():
    roles = await api("GET", f"/guilds/{GUILD}/roles")
    m = {r["name"]: r["id"] for r in roles}
    m["@everyone"] = GUILD
    return m


def overwrites_for(spec, roles):
    """Return {role_id: [allow, deny]} from visible_to / read_only / writers."""
    out = {}

    def add(rid, allow=0, deny=0):
        a, d = out.get(rid, [0, 0])
        out[rid] = [a | allow, d | deny]

    def rid_of(name):
        if name not in roles:
            raise ValueError(f"Unknown role: {name}")
        return roles[name]

    if spec.get("visible_to"):
        add(GUILD, deny=PERMS["view_channel"])
        for n in spec["visible_to"]:
            add(rid_of(n), allow=PERMS["view_channel"])
    if spec.get("read_only"):
        add(GUILD, deny=PERMS["send_messages"] | PERMS["create_public_threads"])
        for n in spec.get("writers", []):
            add(rid_of(n), allow=PERMS["send_messages"])
    return out


def merge(parent, child):
    out = {k: list(v) for k, v in parent.items()}
    for rid, (ca, cd) in child.items():
        pa, pd = out.get(rid, [0, 0])
        out[rid] = [(pa & ~cd) | ca, (pd & ~ca) | cd]
    return out


def ow_list(d):
    return [
        {"id": rid, "type": 0, "allow": str(a), "deny": str(dn)}
        for rid, (a, dn) in d.items()
    ]


@mcp.tool()
async def get_server_structure() -> dict:
    """Return all roles and channels of the server."""
    roles = await api("GET", f"/guilds/{GUILD}/roles")
    chans = await api("GET", f"/guilds/{GUILD}/channels")
    inv = {v: k for k, v in TYPES.items()}
    cats = {c["id"]: c["name"] for c in chans if c["type"] == 4}
    return {
        "roles": [
            {"name": r["name"], "id": r["id"], "managed": r.get("managed", False)}
            for r in sorted(roles, key=lambda x: -x["position"])
        ],
        "channels": [
            {
                "name": c["name"], "id": c["id"],
                "type": inv.get(c["type"], c["type"]),
                "category": cats.get(c.get("parent_id")),
            }
            for c in sorted(chans, key=lambda x: x["position"])
        ],
    }


@mcp.tool()
async def create_role(
    name: str, color: str = "", permissions: list[str] | None = None,
    hoist: bool = False, mentionable: bool = False,
) -> dict:
    """Create one role. color is hex like #ff0000. permissions are names like manage_messages."""
    data = await api("POST", f"/guilds/{GUILD}/roles", json={
        "name": name, "color": color_int(color), "hoist": hoist,
        "mentionable": mentionable, "permissions": str(bits(permissions)),
    })
    return {"id": data["id"], "name": data["name"]}


@mcp.tool()
async def create_channel(
    name: str, type: str = "text", category: str = "", topic: str = "",
    visible_to: list[str] | None = None, read_only: bool = False,
    writers: list[str] | None = None,
) -> dict:
    """Create a channel. type: text, voice, announcement, stage, forum, category."""
    roles = await role_map()
    chans = await api("GET", f"/guilds/{GUILD}/channels")
    payload = {"name": name, "type": TYPES[type]}
    parent_ow = {}
    if category:
        cat = next((c for c in chans if c["type"] == 4 and c["name"] == category), None)
        if not cat:
            raise ValueError(f"Category not found: {category}")
        payload["parent_id"] = cat["id"]
    if topic and type in ("text", "announcement", "forum"):
        payload["topic"] = topic
    spec = {"visible_to": visible_to, "read_only": read_only, "writers": writers or []}
    ow = merge(parent_ow, overwrites_for(spec, roles))
    if ow:
        payload["permission_overwrites"] = ow_list(ow)
    data = await api("POST", f"/guilds/{GUILD}/channels", json=payload)
    return {"id": data["id"], "name": data["name"]}


@mcp.tool()
async def send_message(
    channel_id: str, content: str = "", title: str = "",
    description: str = "", color: str = "#5865F2",
) -> dict:
    """Send a message. If title or description is set, it is sent as an embed."""
    body = {}
    if content:
        body["content"] = content
    if title or description:
        body["embeds"] = [{
            "title": title, "description": description, "color": color_int(color),
        }]
    data = await api("POST", f"/channels/{channel_id}/messages", json=body)
    return {"message_id": data["id"]}


@mcp.tool()
async def apply_server_blueprint(blueprint: dict, dry_run: bool = False) -> list[str]:
    """
    Build a whole server from one JSON blueprint. Existing roles/channels with the
    same name are skipped, so it is safe to run again.

    {
      "roles": [{"name": "Staff", "color": "#ff5555", "hoist": true,
                 "mentionable": false, "permissions": ["manage_messages"]}],
      "categories": [{
        "name": "INFO",
        "visible_to": ["Staff"],          // optional: hide from @everyone
        "read_only": true, "writers": ["Staff"],   // optional
        "channels": [{
          "name": "rules", "type": "text", "topic": "Read me",
          "read_only": true, "writers": ["Staff"],
          "message": {"title": "Rules", "description": "1. Be kind"}
        }]
      }]
    }
    """
    log = []
    roles = await role_map()

    for r in blueprint.get("roles", []):
        if r["name"] in roles:
            log.append(f"skip role {r['name']}")
            continue
        log.append(f"create role {r['name']}")
        if dry_run:
            roles[r["name"]] = "0"
            continue
        data = await api("POST", f"/guilds/{GUILD}/roles", json={
            "name": r["name"], "color": color_int(r.get("color")),
            "hoist": r.get("hoist", False),
            "mentionable": r.get("mentionable", False),
            "permissions": str(bits(r.get("permissions"))),
        })
        roles[r["name"]] = data["id"]
        await asyncio.sleep(0.3)

    chans = await api("GET", f"/guilds/{GUILD}/channels")

    for cat in blueprint.get("categories", []):
        base = overwrites_for(cat, roles)
        existing = next(
            (c for c in chans if c["type"] == 4 and c["name"].lower() == cat["name"].lower()),
            None,
        )
        if existing:
            cat_id = existing["id"]
            log.append(f"skip category {cat['name']}")
        else:
            log.append(f"create category {cat['name']}")
            cat_id = "0"
            if not dry_run:
                payload = {"name": cat["name"], "type": 4}
                if base:
                    payload["permission_overwrites"] = ow_list(base)
                data = await api("POST", f"/guilds/{GUILD}/channels", json=payload)
                cat_id = data["id"]
                chans.append(data)
                await asyncio.sleep(0.3)

        for ch in cat.get("channels", []):
            t = ch.get("type", "text")
            dup = any(
                c.get("parent_id") == cat_id and c["name"].lower() == ch["name"].lower().replace(" ", "-")
                for c in chans
            ) or any(
                c.get("parent_id") == cat_id and c["name"].lower() == ch["name"].lower()
                for c in chans
            )
            if dup:
                log.append(f"  skip channel {ch['name']}")
                continue
            log.append(f"  create {t} channel {ch['name']}")
            if dry_run:
                continue
            ow = merge(base, overwrites_for(ch, roles))
            payload = {"name": ch["name"], "type": TYPES[t], "parent_id": cat_id}
            if ch.get("topic") and t in ("text", "announcement", "forum"):
                payload["topic"] = ch["topic"]
            if ch.get("user_limit") and t == "voice":
                payload["user_limit"] = ch["user_limit"]
            if ow:
                payload["permission_overwrites"] = ow_list(ow)
            data = await api("POST", f"/guilds/{GUILD}/channels", json=payload)
            chans.append(data)
            await asyncio.sleep(0.3)

            msg = ch.get("message")
            if msg:
                body = {}
                if isinstance(msg, str):
                    body["content"] = msg
                else:
                    body["embeds"] = [{
                        "title": msg.get("title", ""),
                        "description": msg.get("description", ""),
                        "color": color_int(msg.get("color", "#5865F2")),
                    }]
                await api("POST", f"/channels/{data['id']}/messages", json=body)
                await asyncio.sleep(0.3)

    log.append("DRY RUN, nothing was changed" if dry_run else "Done")
    return log


@mcp.tool()
async def wipe_server(confirm: str) -> list[str]:
    """Delete ALL channels and deletable roles. confirm must be exactly: DELETE EVERYTHING"""
    if confirm != "DELETE EVERYTHING":
        return ["Refused: confirm must be exactly 'DELETE EVERYTHING'"]
    log = []
    for c in await api("GET", f"/guilds/{GUILD}/channels"):
        try:
            await api("DELETE", f"/channels/{c['id']}")
            log.append(f"deleted channel {c['name']}")
        except Exception as e:
            log.append(f"failed channel {c['name']}: {e}")
        await asyncio.sleep(0.3)
    for r in await api("GET", f"/guilds/{GUILD}/roles"):
        if r["id"] == GUILD or r.get("managed"):
            continue
        try:
            await api("DELETE", f"/guilds/{GUILD}/roles/{r['id']}")
            log.append(f"deleted role {r['name']}")
        except Exception as e:
            log.append(f"failed role {r['name']}: {e}")
        await asyncio.sleep(0.3)
    return log


if __name__ == "__main__":
    mcp.run(transport=os.environ.get("MCP_TRANSPORT", "stdio"))
