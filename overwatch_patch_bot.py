"""Overwatch Patch Bot - posts easy-to-scan Overwatch patch summaries to Discord.

Reads Blizzard's official patch notes page, turns each new patch (or edit to an
existing patch) into short, emoji-tagged Discord embeds, and sends them through
a channel webhook. Shares its formatting and Discord code with deadlock_patch_bot.

    python overwatch_patch_bot.py                check for new patches and send them
    python overwatch_patch_bot.py --list         show the patches on the current page
    python overwatch_patch_bot.py --latest       send the most recent patch
    python overwatch_patch_bot.py --post ID      send one patch, e.g. patch-2026-10-06
    python overwatch_patch_bot.py --timing       show which weekdays patches usually land
    add --dry-run to preview in the console instead of sending
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
import unicodedata
from html.parser import HTMLParser

import deadlock_patch_bot as core
from deadlock_patch_bot import EMOJI, clip, log

PAGE_URL = "https://overwatch.blizzard.com/en-us/news/patch-notes/"
MONTH_URL = PAGE_URL + "live/{year}/{month:02d}"
STATE_PATH = core.ROOT / "overwatch_state.json"
WEBHOOK_VAR = "OVERWATCH_WEBHOOK_URL"
COLOR_MAIN, COLOR_SECTION = 0xF99E1A, 0x3A3F4B

# One emoji per hero, picked to match their look or kit. Avoids the tag emojis.
# Extend or override with "overwatch_hero_emoji" in config.json.
HERO_EMOJI = {
    "ana": "💤", "ashe": "🧨", "baptiste": "💊", "bastion": "🐦", "brigitte": "🛡️",
    "cassidy": "🤠", "d.va": "🐰", "doomfist": "👊", "echo": "🪽", "freja": "🎯",
    "genji": "🥷", "hanzo": "🏹", "hazard": "🦔", "illari": "☀️", "jetpack cat": "🐱",
    "junker queen": "👑", "junkrat": "💣", "juno": "🪐", "kiriko": "🦊", "lifeweaver": "🌸",
    "lucio": "🎧", "mauga": "🌋", "mei": "❄️", "mercy": "👼", "moira": "🧪", "orisa": "🐎",
    "pharah": "🚀", "ramattra": "👾", "reaper": "💀", "reinhardt": "🔨", "roadhog": "🐷",
    "sigma": "🌌", "sojourn": "⚡", "soldier: 76": "🎖️", "sombra": "💻", "symmetra": "🔷",
    "torbjorn": "⚒️", "tracer": "💨", "vendetta": "🗡️", "venture": "⛏️",
    "widowmaker": "🕷️", "winston": "🦍", "wrecking ball": "🐹", "wuyang": "🌊",
    "zarya": "💪", "zenyatta": "🧘",
    "anran": "🔥", "d.mon": "🎮", "doctrine": "🩸", "domina": "💎", "emre": "🔫", "shion": "🐯",
}
NEUTRAL_SECTION = re.compile(r"hit ?volume|hit ?box", re.I)
VOID_TAGS = {"img", "br", "hr", "input", "meta", "link", "source", "wbr"}
WORDS = {"buff": "buffed", "nerf": "nerfed", "mixed": "mixed", "fix": "fixes", "change": "changed"}


def hero_label(name: str) -> str:
    key = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower().strip()
    return f"{HERO_EMOJI.get(key, '🦸')} {name}"


# --------------------------------------------------------------------------- html

class Node:
    def __init__(self, tag: str, attrs: dict, parent: "Node | None"):
        self.tag, self.attrs, self.parent = tag, attrs, parent
        self.classes = (attrs.get("class") or "").split()
        self.children: list[Node | str] = []

    def has(self, cls: str) -> bool:
        return cls in self.classes

    def find_all(self, cls: str) -> list["Node"]:
        out = []
        for child in self.children:
            if isinstance(child, Node):
                if child.has(cls):
                    out.append(child)
                out += child.find_all(cls)
        return out

    def find(self, cls: str) -> "Node | None":
        found = self.find_all(cls)
        return found[0] if found else None

    def text(self, skip: tuple[str, ...] = ()) -> str:
        parts = []
        for child in self.children:
            if isinstance(child, str):
                parts.append(child)
            elif child.tag not in skip:
                parts.append(child.text(skip))
        return re.sub(r"\s+", " ", "".join(parts)).strip()


class TreeBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("root", {}, None)
        self.current = self.root

    def handle_starttag(self, tag, attrs):
        node = Node(tag, dict(attrs), self.current)
        self.current.children.append(node)
        if tag not in VOID_TAGS:
            self.current = node

    def handle_endtag(self, tag):
        node = self.current
        while node is not self.root and node.tag != tag:
            node = node.parent
        if node is not self.root:
            self.current = node.parent

    def handle_data(self, data):
        self.current.children.append(data)


def parse_html(page: str) -> Node:
    builder = TreeBuilder()
    builder.feed(re.sub(r"<(script|style|svg)\b.*?</\1>", "", page, flags=re.S))
    return builder.root


# --------------------------------------------------------------------------- model

def entry(text: str, label: str = "", depth: int = 0) -> dict:
    text = text.strip().rstrip(".") if len(text) < 200 else text.strip()
    return {"kind": core.tag_line(text), "label": label, "text": core.condense(text), "depth": depth}


def read_lines(node: Node, label: str = "", depth: int = 0) -> list[dict]:
    """Flatten paragraphs and (nested) lists into entries.

    A short paragraph directly above a list becomes the label of that list's lines.
    """
    out: list[dict] = []
    kids = [c for c in node.children if isinstance(c, Node)]
    for i, child in enumerate(kids):
        if child.tag in ("ul", "ol"):
            for li in (c for c in child.children if isinstance(c, Node) and c.tag == "li"):
                own = li.text(skip=("ul", "ol"))
                if own:
                    out.append(entry(own, label, depth))
                for sub in (c for c in li.children if isinstance(c, Node)):
                    if sub.tag in ("ul", "ol"):
                        wrapper = Node("div", {}, None)
                        wrapper.children = [sub]
                        out += read_lines(wrapper, label, depth + 1)
            label = label if depth else ""
        elif child.tag in ("p", "h5", "h6", "strong", "div"):
            if child.tag == "div" and any(c.startswith("PatchNotes") for c in child.classes):
                continue
            text = child.text()
            if not text:
                continue
            followed_by_list = i + 1 < len(kids) and kids[i + 1].tag in ("ul", "ol")
            if followed_by_list and len(text) < 90:
                label = text.rstrip(":")
                if not depth and node.tag != "hero":
                    out.append({"kind": "sub", "label": "", "text": label, "depth": 0})
            elif len(text) < 60 and not text.endswith(".") and any(
                    isinstance(c, Node) and c.tag in ("strong", "b") for c in child.children):
                out.append({"kind": "sub", "label": "", "text": text.rstrip(":"), "depth": 0})
            else:
                out.append({"kind": "para", "label": label, "text": text, "depth": depth})
    return out


def read_hero(node: Node) -> dict:
    name = node.find("PatchNotesHeroUpdate-name")
    dev = node.find("PatchNotes-dev")
    entries: list[dict] = []
    general = node.find("PatchNotesHeroUpdate-generalUpdates")
    if general:
        general.tag = "hero"   # labels are kept on the lines, not emitted as sub-headings
        entries += [e for e in read_lines(general) if e["kind"] != "sub"]
    for ability in node.find_all("PatchNotesAbilityUpdate"):
        label = ability.find("PatchNotesAbilityUpdate-name")
        details = ability.find("PatchNotesAbilityUpdate-detailList")
        if details:
            for e in read_lines(details):
                if e["kind"] != "sub":
                    e["label"] = e["label"] or (label.text() if label else "")
                    entries.append(e)
    return {"type": "hero", "name": name.text() if name else "Hero",
            "dev": dev.text() if dev else "", "entries": entries}


def read_section(node: Node) -> dict:
    title = node.find("PatchNotes-sectionTitle")
    blocks, loose = [], Node("div", {}, None)
    for child in (c for c in node.children if isinstance(c, Node)):
        if child.has("PatchNotes-sectionTitle"):
            continue
        if child.has("PatchNotesHeroUpdate"):
            blocks.append(read_hero(child))
        elif child.has("PatchNotesGeneralUpdate") or child.has("PatchNotesMapUpdate"):
            is_map = child.has("PatchNotesMapUpdate")
            name = child.find("PatchNotesMapUpdate-name" if is_map else "PatchNotesGeneralUpdate-title")
            body = child.find("PatchNotesMapUpdate-generalUpdates" if is_map
                              else "PatchNotesGeneralUpdate-description")
            blocks.append({"type": "map" if is_map else "general",
                           "name": name.text() if name else "", "dev": "",
                           "entries": read_lines(body) if body else []})
        elif child.has("PatchNotes-update") or child.has("PatchNotes-sectionDescription"):
            loose.children += child.children
        else:
            loose.children.append(child)
    loose_entries = read_lines(loose)
    if loose_entries:
        blocks.insert(0, {"type": "general", "name": "", "dev": "", "entries": loose_entries})
    return {"title": title.text() if title else "Updates", "blocks": blocks}


def read_patches(page: str) -> list[dict]:
    patches = []
    for node in parse_html(page).find_all("PatchNotes-patch"):
        anchor = node.find("anchor")
        title = node.find("PatchNotes-patchTitle")
        pid = (anchor.attrs.get("id") if anchor else "") or ""
        m = re.match(r"patch-(\d{4})-(\d\d)-(\d\d)", pid)
        if not m:
            continue
        sections, context = [], ""
        for s in (read_section(n) for n in node.find_all("PatchNotes-section")):
            heroes = [b for b in s["blocks"] if b["type"] == "hero"]
            if not heroes or len(heroes) < len(s["blocks"]):
                context = "Stadium" if "stadium" in s["title"].lower() else ""
            s["context"] = context if heroes else ""
            if NEUTRAL_SECTION.search(s["title"]):   # a size change is not a buff or nerf
                for b in s["blocks"]:
                    for e in changes(b):
                        e["kind"] = "other"
            sections.append(s)
        patches.append({
            "id": pid, "date": dt.date(int(m[1]), int(m[2]), int(m[3])),
            "title": title.text() if title else f"Overwatch Patch Notes - {pid[6:]}",
            "url": MONTH_URL.format(year=int(m[1]), month=int(m[2])) + f"#{pid}",
            "sections": sections,
        })
    return patches


def changes(block: dict) -> list[dict]:
    return [e for e in block["entries"] if e["kind"] not in ("sub", "para")]


def block_verdict(block: dict) -> str:
    return core.verdict([(e["kind"], "") for e in changes(block)] or [("other", "")])


def line_keys(patch: dict) -> list[str]:
    return [f"{s['title']}|{b['name']}|{e['label']}|{e['text']}"
            for s in patch["sections"] for b in s["blocks"] for e in b["entries"]]


def only_new(patch: dict, old_keys: list[str]) -> dict:
    """A copy of the patch holding just the lines added since it was last seen."""
    old, sections = set(old_keys), []
    for s in patch["sections"]:
        blocks = []
        for b in s["blocks"]:
            fresh = [e for e in b["entries"]
                     if f"{s['title']}|{b['name']}|{e['label']}|{e['text']}" not in old]
            if any(e["kind"] != "sub" for e in fresh):
                blocks.append({**b, "dev": "", "entries": fresh})
        if blocks:
            sections.append({**s, "blocks": blocks})
    return {**patch, "sections": sections}


# --------------------------------------------------------------------------- rendering

def is_bug_section(section: dict) -> bool:
    return bool(re.search(r"\bbug", section["title"], re.I))


def short_names(names: list[str], limit: int = 10) -> str:
    extra = f" *+{len(names) - limit} more*" if len(names) > limit else ""
    return ", ".join(names[:limit]) + extra


def entry_line(e: dict, bug: bool = False) -> str:
    indent = " " * e["depth"] + ("↳ " if e["depth"] else "")
    icon = "🔧" if bug else EMOJI.get(e["kind"], "▫️")
    label = f"{e['label']} · " if e["label"] else ""
    return f"{indent}{icon} {label}{clip(e['text'], 230)}"


def hero_block(block: dict, cap: int) -> str:
    v = block_verdict(block)
    icon = {"mixed": "🔀"}.get(v, EMOJI.get(v, "▫️"))
    lines = [f"### {hero_label(block['name'])} — {icon} {WORDS.get(v, 'changed')}"]
    if block["dev"]:
        why = re.sub(r"^Developer Comments?:\s*", "", block["dev"], flags=re.I)
        lines.append(f"> 💬 *{clip(why, 190)}*")
    shown = [e for e in block["entries"] if e["kind"] != "sub"]
    lines += [entry_line(e) if e["kind"] != "para" else f"▫️ {clip(e['text'], 230)}"
              for e in shown[:cap]]
    if len(shown) > cap:
        lines.append(f"*…+{len(shown) - cap} more*")
    return "\n".join(lines)


def general_block(block: dict, cap: int, bug: bool) -> str:
    lines = [f"### {block['name']}"] if block["name"] else []
    shown = paras = hidden_paras = 0
    for e in block["entries"]:
        if e["kind"] == "sub":
            if shown < cap:
                lines.append(f"**{e['text']}**")
            continue
        if shown >= cap:
            continue
        shown += 1
        if e["kind"] == "para":
            paras += 1
            if paras > 2:
                shown -= 1
                hidden_paras += 1
                continue
            lines.append(clip(e["text"], 260))
        elif bug:
            lines.append(entry_line({**e, "label": ""}, bug=True))
        else:
            icon = EMOJI[e["kind"]] if e["kind"] in ("fix", "add", "remove", "buff", "nerf") else "•"
            lines.append(entry_line({**e, "kind": "other", "label": ""}).replace("▫️", icon, 1))
    total = sum(1 for e in block["entries"] if e["kind"] != "sub") - hidden_paras
    if total > shown:
        lines.append(f"*…+{total - shown} more in the full notes*")
    elif hidden_paras:
        lines.append("*…more in the full notes*")
    return "\n".join(lines)


def hero_line(block: dict) -> str:
    """One compact line per hero, for sections that touch most of the roster."""
    parts = [f"{e['label']} · {e['text']}" if e["label"] else e["text"]
             for e in block["entries"] if e["kind"] != "sub"]
    return f"{hero_label(block['name'])} — {clip('; '.join(parts), 260)}"


def ai_big_picture(cfg: dict, patch: dict) -> list[str]:
    text = "\n".join(
        f"[{s['title']} / {b['name']}] {e['text']}".replace("**", "")
        for s in patch["sections"] if not is_bug_section(s)
        for b in s["blocks"] if b["type"] != "hero" for e in b["entries"] if e["kind"] != "sub")
    if len(text) < 600:
        return []
    reply = core.ollama_json(cfg, (
        "You summarize patch notes for the game Overwatch for a Discord channel.\n"
        "Pick the 3 to 5 changes that matter most to an average player (new modes, events, "
        "systems, competitive rules, maps). Skip bug fixes and tiny tweaks.\n"
        "Rules: use ONLY facts in the notes. Never invent numbers or names. Plain words. "
        "Each bullet under 18 words.\n"
        'Reply as JSON: {"bullets": ["...", "..."]}\n\n'
        f"PATCH: {patch['title']}\nNOTES:\n{clip(text, 9000)}")) or {}
    return core.clean_bullets(reply.get("bullets"), 5)


def render_patch(patch: dict, cfg: dict, updated: bool = False) -> list[dict]:
    sections = patch["sections"]
    all_changes = [e for s in sections for b in s["blocks"] for e in changes(b)]
    fixes = sum(len(changes(b)) for s in sections if is_bug_section(s) for b in s["blocks"])
    kinds = [e["kind"] for s in sections if not is_bug_section(s)
             for b in s["blocks"] for e in changes(b)]
    total = len(all_changes)
    size = ("Tiny hotfix" if total <= 15 else "Small patch" if total <= 60
            else "Medium patch" if total <= 200 else "BIG patch")
    counts = [("buff", "buff", "buffs"), ("nerf", "nerf", "nerfs"),
              ("add", "added", "added"), ("remove", "removed", "removed")]
    tally = [f"{EMOJI[k]} {kinds.count(k)} {one if kinds.count(k) == 1 else many}"
             for k, one, many in counts if kinds.count(k)]
    if fixes:
        tally.append(f"🔧 {fixes} bug {'fix' if fixes == 1 else 'fixes'}")

    tl = [f"📏 **{size}** — {total} changes", " · ".join(tally)]
    big = ai_big_picture(cfg, patch)
    if big:
        tl.append("\n🧠 **Big picture**\n" + "\n".join(f"• {b}" for b in big))
    contents = []
    for s in sections:
        names = [b["name"] for b in s["blocks"] if b["type"] != "hero" and b["name"]]
        if names and not is_bug_section(s):
            contents.append(f"• **{clip(s['title'], 60)}:** {clip(short_names(names, 5), 220)}")
    if contents:
        tl.append("\n📌 **What's in it**\n" + "\n".join(contents[:8]))

    core_heroes = [b for s in sections if not s["context"] and not is_bug_section(s)
                   and len(s["blocks"]) <= 15 for b in s["blocks"] if b["type"] == "hero"]
    if core_heroes:
        buckets: dict[str, list[str]] = {}
        for b in core_heroes:
            label = hero_label(b["name"])
            bucket = buckets.setdefault(block_verdict(b), [])
            if label not in bucket:
                bucket.append(label)
        rows = [("buff", "🟢 **Buffed:**"), ("nerf", "🔴 **Nerfed:**"), ("mixed", "🔀 **Mixed:**"),
                ("change", "🔄 **Changed:**"), ("fix", "🔧 **Fixes only:**")]
        tl.append(f"\n🦸 **Heroes changed ({len(core_heroes)})**\n" + "\n".join(
            f"> {label} {short_names(buckets[k])}" for k, label in rows if buckets.get(k)))
    for s in sections:
        heroes = [hero_label(b["name"]) for b in s["blocks"] if b["type"] == "hero"]
        if heroes and (s["context"] or len(s["blocks"]) > 15):
            where = f"{s['context']} · {s['title']}" if s["context"] else s["title"]
            icon = "🏟️" if s["context"] else "📐"
            tl.append(f"> {icon} **{where} ({len(heroes)}):** {short_names(heroes, 8)}")
    tl.append(f"\n👉 **[Read the full patch notes]({patch['url']})**")

    prefix = "🔁 Updated: " if updated else "🚨 "
    embeds = core.pack(clip(prefix + patch["title"], 250), [p for p in tl if p], COLOR_MAIN)
    embeds[0]["url"] = patch["url"]
    footer = "🟢 buff  🔴 nerf  🔀 mixed  🔧 fix  ✨ added  🗑️ removed  ·  tags are automatic"
    embeds[0]["footer"] = {"text": footer + ("  ·  Big picture is AI-written" if big else "")}

    big_patch = total > 200
    hero_cap = min(cfg["max_lines_per_group"], 6) if big_patch else cfg["max_lines_per_group"]
    for s in sections:
        if not s["blocks"]:
            continue
        bug = is_bug_section(s)
        heroes = [b for b in s["blocks"] if b["type"] == "hero"]
        title = f"{s['context']} · {s['title']}" if s["context"] else s["title"]
        icon = ("🐛" if bug else "🏟️" if "stadium" in title.lower() else "🦸" if heroes
                else "🗺️" if any(b["type"] == "map" for b in s["blocks"]) else "📌")
        cap = max(3, cfg["max_lines_per_section"] // max(1, len(s["blocks"]))) if bug else 6
        roster_wide = len(heroes) > 15
        blocks = [(hero_line(b) if roster_wide else hero_block(b, hero_cap))
                  if b["type"] == "hero" else general_block(b, cap, bug) for b in s["blocks"]]
        embeds += core.pack(clip(f"{icon} {title}", 250), [b for b in blocks if b], COLOR_SECTION)
    return embeds


# --------------------------------------------------------------------------- commands

def fetch_page(url: str = PAGE_URL) -> list[dict]:
    return read_patches(core.http_get(url).decode("utf-8", "replace"))


def fingerprint(patch: dict) -> str:
    return hashlib.sha256("\n".join(line_keys(patch)).encode("utf-8")).hexdigest()[:16]


def bot_config() -> dict:
    cfg = core.load_config()
    cfg["bot_name"] = cfg.get("overwatch_bot_name", "Overwatch Patch Bot")
    cfg["mention"] = cfg.get("overwatch_mention", "")
    HERO_EMOJI.update({k.lower(): v for k, v in (cfg.get("overwatch_hero_emoji") or {}).items()})
    return cfg


def cmd_timing() -> None:
    """Show which weekdays patches have landed on over the last two years."""
    today, dates = dt.date.today(), set()
    for back in range(24):
        year, month = divmod(today.year * 12 + today.month - 1 - back, 12)
        try:
            dates |= {p["date"] for p in fetch_page(MONTH_URL.format(year=year, month=month + 1))}
        except OSError:
            continue
    print(f"{len(dates)} patches, {min(dates)} to {max(dates)}\n\nBy day of week")
    for i, day in enumerate(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")):
        n = sum(1 for d in dates if d.weekday() == i)
        print(f"  {day}  {n:>2}  {'#' * n}")
    print("\nBlizzard's page lists dates only. Patches normally go live around "
          "11 AM Pacific (2 PM Eastern).")


def cmd_check(cfg: dict, webhook: str, dry_run: bool) -> None:
    state = core.load_json(STATE_PATH, {})
    first_run = "patches" not in state
    seen = state.setdefault("patches", {})
    sent = 0
    for patch in sorted(fetch_page(), key=lambda p: p["date"]):
        fp, record = fingerprint(patch), seen.get(patch["id"])
        if first_run:
            seen[patch["id"]] = {"fp": fp, "lines": line_keys(patch)}
            continue
        if record and record["fp"] == fp:
            continue
        if record:
            fresh = only_new(patch, record.get("lines", []))
            if not fresh["sections"]:
                seen[patch["id"]] = {"fp": fp, "lines": line_keys(patch)}
                continue
            embeds = render_patch(fresh, cfg, updated=True)
        else:
            embeds = render_patch(patch, cfg)
        log(f"{'Preview' if dry_run else 'Posting'}: {patch['title']} ({len(embeds)} messages)")
        core.deliver(embeds, cfg, webhook, dry_run)
        sent += 1
        if not dry_run:
            seen[patch["id"]] = {"fp": fp, "lines": line_keys(patch)}
            STATE_PATH.write_text(json.dumps(state, indent=1), encoding="utf-8")
    if not dry_run:
        STATE_PATH.write_text(json.dumps(state, indent=1), encoding="utf-8")
    if first_run:
        log(f"Overwatch first run: remembered {len(seen)} existing patches. "
            "New ones will be posted from now on.")
    elif not sent:
        log("No new Overwatch patches.")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:   # pythonw (scheduled runs) has no console
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Post Overwatch patch summaries to Discord.")
    ap.add_argument("--list", action="store_true", help="show the patches on the current page")
    ap.add_argument("--timing", action="store_true", help="show which weekdays patches land on")
    ap.add_argument("--latest", action="store_true", help="send the most recent patch")
    ap.add_argument("--post", metavar="ID", help="send one patch, e.g. patch-2026-10-06")
    ap.add_argument("--dry-run", action="store_true", help="print the messages instead of sending")
    args = ap.parse_args()

    if args.timing:
        cmd_timing()
        return 0
    if args.list:
        for p in fetch_page():
            n = sum(len(changes(b)) for s in p["sections"] for b in s["blocks"])
            print(f"{p['date']:%a %Y-%m-%d}  {p['id']}  {n:>4} changes  {p['title']}")
        return 0

    cfg, webhook = bot_config(), core.load_webhook(WEBHOOK_VAR)
    if not webhook and not args.dry_run:
        print(f"No webhook set. Put {WEBHOOK_VAR}=... in the .env file next to this "
              "script (see README), or add --dry-run to preview.")
        return 2
    if args.dry_run:
        core.PREVIEW_PATH.write_text("", encoding="utf-8")

    if args.post or args.latest:
        url = PAGE_URL
        if args.post and (m := re.match(r"patch-(\d{4})-(\d\d)-\d\d$", args.post)):
            url = MONTH_URL.format(year=int(m[1]), month=int(m[2]))
        patches = sorted(fetch_page(url), key=lambda p: p["date"], reverse=True)
        picked = [p for p in patches if not args.post or p["id"] == args.post][:1]
        if not picked:
            print("Could not find that patch. Run with --list to see what is available.")
            return 1
        embeds = render_patch(picked[0], cfg)
        log(f"{'Preview' if args.dry_run else 'Posting'}: {picked[0]['title']} ({len(embeds)} messages)")
        core.deliver(embeds, cfg, webhook, args.dry_run)
        return 0

    cmd_check(cfg, webhook, args.dry_run)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        log(f"ERROR: {type(e).__name__}: {e}")
        sys.exit(1)
