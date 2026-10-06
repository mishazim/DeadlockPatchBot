"""Deadlock Patch Bot - posts easy-to-scan Deadlock update summaries to Discord.

Polls Steam's public news API for official Deadlock announcements, turns each
new post (or edit to an existing post) into short, emoji-tagged Discord embeds,
and sends them through a channel webhook. Standard library only.

    python deadlock_patch_bot.py                 check for new posts and send them
    python deadlock_patch_bot.py --list          show recent official posts
    python deadlock_patch_bot.py --timing        show which days and hours Valve usually posts
    python deadlock_patch_bot.py --post GID      send one specific post
    python deadlock_patch_bot.py --latest-major  send the most recent major update
    add --dry-run to any of these to preview in the console instead of sending
"""
from __future__ import annotations

import argparse
import ast
import datetime as dt
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from pathlib import Path

APP_ID = 1422450
ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / "state.json"
CONFIG_PATH = ROOT / "config.json"
ENV_PATH = ROOT / ".env"
PREVIEW_PATH = ROOT / "preview.md"
LOG_PATH = ROOT / "bot.log"

NEWS_URL = ("https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/"
            "?appid={app}&count={count}&maxlength=0&feeds=steam_community_announcements")
POST_URL = "https://store.steampowered.com/news/app/{app}/view/{gid}"
CLAN_IMAGE_BASE = "https://clan.akamai.steamstatic.com/images"
USER_AGENT = "DeadlockPatchBot/1.0 (personal Discord notifier)"

DEFAULT_CONFIG = {
    "bot_name": "Deadlock Patch Bot",
    "mention": "",                 # e.g. "<@&ROLE_ID>" or "@everyone"; empty = no ping
    "fetch_count": 15,
    "max_lines_per_group": 8,      # per hero / per item
    "max_lines_per_section": 25,   # General and other free-form sections
    "hero_emoji": {},              # e.g. {"Haze": "😴"} to override or add heroes
    "ai_summary": "auto",          # "auto" = use Ollama when reachable, "off" = never
    "ollama_url": "http://localhost:11434",
    "ollama_model": "qwen2.5:7b-instruct",
}

COLOR_MAIN, COLOR_SECTION, COLOR_MAJOR = 0xE8A33D, 0x3A3F4B, 0x9B59B6
EMBED_LIMIT = 3800

EMOJI = {"buff": "🟢", "nerf": "🔴", "fix": "🔧", "add": "✨", "remove": "🗑️",
         "change": "🔄", "other": "▫️"}

# One emoji per hero, picked to match their look or kit. Avoids the tag emojis above.
# Extend or override with "hero_emoji" in config.json.
HERO_EMOJI = {
    "Abrams": "📕", "Apollo": "🤺", "Baba": "🧙‍♀️", "Bebop": "🤖", "Billy": "🐐",
    "Calico": "🐈‍⬛", "Celeste": "💫", "Deadman Danny": "💀", "Doorman": "🛎️",
    "Drifter": "🌑", "Dynamo": "🌀", "Graves": "⚰️", "Grey Talon": "🏹", "Haze": "🗡️",
    "Holliday": "🤠", "Infernus": "🔥", "Ivy": "🗿", "Kelvin": "🧊", "Lady Geist": "🍷",
    "Lash": "🪢", "McGinnis": "🛠️", "Mina": "🧛", "Mirage": "🌪️", "Mo & Krill": "⛏️",
    "Nurse Harrow": "💉", "Paige": "📖", "Paradox": "⏳", "Pocket": "🧳", "Rat King": "🐀",
    "Rem": "😴", "Seven": "⚡", "Shiv": "🔪", "Silver": "🐺", "Sinclair": "🎩",
    "Solomon": "♟️", "Venator": "✝️", "Victor": "🧟", "Vindicta": "🎯", "Violet": "💜",
    "Viscous": "🫧", "Vyper": "🐍", "Warden": "⛓️", "Wraith": "🃏", "Yamato": "⚔️",
}


def hero_label(name: str) -> str:
    key = "The Doorman" if name == "Doorman" else name
    emoji = HERO_EMOJI.get(name) or HERO_EMOJI.get(key.removeprefix("The ")) or "🦸"
    return f"{emoji} {name}"


# Stats where a bigger number is worse for whoever owns the hero/item.
BAD_STAT = re.compile(
    r"cooldown|cast time|cast delay|delay|cost|price|reload (time|duration)|wind ?up|lockout|penalty|"
    r"recovery|recoil|spread|charge time|channel time|arm time|deploy time|"
    r"self damage|backswing|stamina (cost|usage)", re.I)
UP_WORDS = r"increased|improved|raised|buffed"
DOWN_WORDS = r"reduced|decreased|lowered|nerfed"
FROM_TO = re.compile(
    rf"^(?P<stat>.*?)\s*\b(?P<dir>{UP_WORDS}|{DOWN_WORDS}|changed|rescaled)\s+from\s+"
    r"(?P<a>.+?)\s+to\s+(?P<b>.+)$", re.I)
LEADING_VERB = re.compile(
    rf"^(?P<dir>{UP_WORDS}|{DOWN_WORDS})\s+(?P<stat>.+?)\s+from\s+(?P<rest>.+\s+to\s+.+)$", re.I)
SECTION_HEADER = re.compile(r"^\\?\[\s*(.+?)\s*\\?\]$")


# --------------------------------------------------------------------------- utils

def log(msg: str) -> None:
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(line)
    try:
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def http_get(url: str, timeout: int = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(load_json(CONFIG_PATH, {}))
    HERO_EMOJI.update(cfg.get("hero_emoji") or {})
    return cfg


def load_webhook(name: str = "DISCORD_WEBHOOK_URL") -> str:
    url = os.environ.get(name, "")
    if not url and ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            key, _, val = line.partition("=")
            if key.strip() == name:
                url = val.strip().strip('"').strip("'")
    return url


def clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


# --------------------------------------------------------------------------- steam

def fetch_posts(count: int) -> list[dict]:
    data = json.loads(http_get(NEWS_URL.format(app=APP_ID, count=count)))
    return data["appnews"]["newsitems"]


def post_link(post: dict) -> str:
    return POST_URL.format(app=APP_ID, gid=post["gid"])


def first_image(raw: str) -> str | None:
    m = re.search(r"\{STEAM_CLAN_(?:LOC_)?IMAGE\}(/[^\s\"\[\]]+)", raw)
    if m:
        return CLAN_IMAGE_BASE + m.group(1)
    m = re.search(r"\[img[^\]]*\](https?://[^\[]+)\[/img\]", raw)
    return m.group(1) if m else None


def clean_lines(raw: str) -> list[tuple[str, str]]:
    """BBCode post body -> [(kind, text)], kind in header / sub / bullet / text."""
    raw = re.sub(r"\[img[^\]]*\].*?\[/img\]|\[img[^\]]*\]", "", raw, flags=re.S)
    raw = re.sub(r"\[url=[^\]]*\](.*?)\[/url\]", r"\1", raw, flags=re.S)
    raw = re.sub(r"\[/p\]|\[/?list\]|\[/\*\]|\[/h\d\]|\[br\]", "\n", raw)
    raw = raw.replace("[*]", "\n- ")
    out = []
    for line in raw.split("\n"):
        emphasized = bool(re.match(r"\s*(\[p\])?\s*\[(b|u|h\d)\]", line))
        text = html.unescape(re.sub(r"\[/?[a-zA-Z][^\]]*\]", "", line)).strip()
        if not text:
            continue
        bullet = re.match(r"^[-*•]\s*(.+)$", text)
        section = SECTION_HEADER.match(text)
        if section:
            out.append(("header", section.group(1).strip()))
        elif bullet:
            out.append(("bullet", bullet.group(1).strip()))
        elif emphasized and len(text) < 80:
            out.append(("header" if re.search(r"patch|update|\d\d-\d\d", text, re.I) else "sub",
                        text.rstrip(":").strip()))
        elif text.endswith(":") and len(text) < 80:
            out.append(("sub", text.rstrip(":").strip()))
        else:
            out.append(("text", text))
    return out


def is_patch_notes(lines: list[tuple[str, str]]) -> bool:
    bullets = sum(1 for k, _ in lines if k == "bullet")
    return bullets >= 5 and bullets >= 0.5 * len(lines)


# --------------------------------------------------------------------------- parsing

def tag_line(text: str) -> str:
    text = normalize(text)
    low = text.lower()
    if low.startswith(("fixed", "fix ")) or " fixed " in f" {low[:40]} ":
        return "fix"
    m = FROM_TO.match(text)
    if m and re.match(rf"{UP_WORDS}|{DOWN_WORDS}", m.group("dir"), re.I):
        up = bool(re.match(UP_WORDS, m.group("dir"), re.I))
        bad = bool(BAD_STAT.search(m.group("stat")))
        return "buff" if up != bad else "nerf"
    if re.match(r"(added|new|now has|introduc)", low):
        return "add"
    if re.match(r"(removed|no longer|deleted)", low):
        return "remove"
    if re.search(rf"\b({UP_WORDS})\b", low):
        return "nerf" if BAD_STAT.search(low) else "buff"
    if re.search(rf"\b({DOWN_WORDS})\b", low):
        return "buff" if BAD_STAT.search(low) else "nerf"
    return "change" if re.search(r"\b(now|no longer|reworked|replaced|changed)\b", low) else "other"


def normalize(text: str) -> str:
    """'Reduced bullet damage from 5 to 4' -> 'Bullet damage reduced from 5 to 4'."""
    m = LEADING_VERB.match(text)
    if not m:
        return text
    stat = m.group("stat")
    return f"{stat[0].upper()}{stat[1:]} {m.group('dir').lower()} from {m.group('rest')}"


def condense(text: str) -> str:
    """'Damage increased from 65 to 70 (note)' -> 'Damage **65 → 70** (note)'."""
    text = normalize(text)
    m = FROM_TO.match(text)
    if not m:
        return text
    b, note = m.group("b"), ""
    cut = re.search(r"\s+\(|\.\s+\S|,\s+(?:and|but)\s", b)
    if cut:
        b, note = b[: cut.start()], b[cut.start():]
    stat = m.group("stat").strip() or "Value"
    return f"{stat} **{m.group('a')} → {b}**{note}"


def split_prefix(text: str) -> tuple[str | None, str]:
    """'Rat King: Rat Swarm - Cooldown ...' -> ('Rat King', 'Rat Swarm - Cooldown ...')."""
    m = re.match(r"^([A-Z][\w'&.\- ]{1,30}?):\s+(.+)$", text)
    if not m or len(m.group(1).split()) > 4:
        return None, text
    return m.group(1).strip(), m.group(2).strip()


def split_ability(text: str) -> tuple[str | None, str]:
    left, sep, right = text.partition(" - ")
    if sep and len(left.split()) <= 5 and not re.search(r"\d| from | to ", left):
        return left.strip(), right.strip()
    return None, text


class Notes:
    """A parsed patch-notes post: heroes, items and free-form sections."""

    def __init__(self):
        self.heroes: OrderedDict[str, list] = OrderedDict()
        self.items: OrderedDict[str, list] = OrderedDict()
        self.sections: OrderedDict[str, list] = OrderedDict()   # name -> [(kind, text)]
        self.intro: list[str] = []

    def all_tagged(self):
        for groups in (self.heroes, self.items):
            for entries in groups.values():
                for kind, _ in entries:
                    yield kind
        for entries in self.sections.values():
            for kind, _ in entries:
                if kind != "sub":
                    yield kind

    def count(self) -> int:
        return sum(1 for _ in self.all_tagged())


def parse_notes(lines: list[tuple[str, str]], lexicon: dict) -> Notes:
    notes = Notes()
    known_heroes, known_items = set(lexicon.get("heroes", [])), set(lexicon.get("items", []))
    prefix_counts: dict[str, int] = {}
    for kind, text in lines:
        if kind == "bullet":
            p, _ = split_prefix(text)
            if p:
                prefix_counts[p] = prefix_counts.get(p, 0) + 1

    section, mode = "General", "mixed"
    for kind, text in lines:
        if kind == "header":
            section = text
            low = text.lower()
            if "hero" in low:
                mode = "heroes"
            elif "item" in low:
                mode = "items"
            elif re.search(r"patch|update|\d\d-\d\d", low):
                section, mode = "General", "mixed"
            else:
                mode = "plain"
            continue
        if kind == "sub":
            if mode in ("plain", "mixed"):
                notes.sections.setdefault(section, []).append(("sub", text))
            continue
        if kind == "text":
            if not notes.count() and not notes.sections:
                notes.intro.append(text)
            else:
                notes.sections.setdefault(section, []).append(("other", text))
            continue

        prefix, rest = split_prefix(text)
        target = None
        if prefix and mode == "heroes":
            target = notes.heroes
        elif prefix and mode == "items":
            target = notes.items
        elif prefix and mode == "mixed":
            if prefix in known_items:
                target = notes.items
            elif (prefix in known_heroes or split_ability(rest)[0]
                  or prefix_counts.get(prefix, 0) >= 3):
                target = notes.heroes
        if target is not None:
            ability, change = split_ability(rest) if target is notes.heroes else (None, rest)
            label = f"{ability} · " if ability else ""
            target.setdefault(prefix, []).append((tag_line(change), label + condense(change)))
        else:
            notes.sections.setdefault(section, []).append((tag_line(text), condense(text)))
    return notes


def learn_lexicon(posts: list[dict], lexicon: dict) -> dict:
    """Remember hero and item names seen under [ Heroes ] / [ Items ] headers."""
    heroes, items = set(lexicon.get("heroes", [])), set(lexicon.get("items", []))
    for post in posts:
        mode = None
        for kind, text in clean_lines(post.get("contents", "")):
            if kind == "header":
                low = text.lower()
                mode = "heroes" if "hero" in low else "items" if "item" in low else None
            elif kind == "bullet" and mode:
                prefix, _ = split_prefix(text)
                if prefix:
                    (heroes if mode == "heroes" else items).add(prefix)
    return {"heroes": sorted(heroes - items), "items": sorted(items)}


def verdict(entries: list) -> str:
    buffs = sum(1 for k, _ in entries if k == "buff")
    nerfs = sum(1 for k, _ in entries if k == "nerf")
    if buffs and nerfs:
        return "mixed"
    if buffs:
        return "buff"
    if nerfs:
        return "nerf"
    return "fix" if all(k == "fix" for k, _ in entries) else "change"


# --------------------------------------------------------------------------- AI (optional)

def ollama_json(cfg: dict, prompt: str) -> dict | None:
    if cfg.get("ai_summary", "auto") == "off":
        return None
    body = json.dumps({
        "model": cfg["ollama_model"], "prompt": prompt, "stream": False, "format": "json",
        "options": {"temperature": 0.2, "num_ctx": 16384},
    }).encode()
    req = urllib.request.Request(cfg["ollama_url"].rstrip("/") + "/api/generate", data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.loads(json.loads(r.read())["response"])
    except (OSError, ValueError, KeyError) as e:
        log(f"AI summary skipped ({type(e).__name__}: {e})")
        return None


def clean_bullets(value, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    out = [clip(re.sub(r"\s+", " ", b).strip(" -•"), 160) for b in value if isinstance(b, str)]
    return [b for b in out if b][:limit]


def ai_big_picture(cfg: dict, title: str, source_text: str) -> list[str]:
    prompt = (
        "You summarize patch notes for the game Deadlock for a Discord channel.\n"
        "Pick the 3 to 5 changes that matter most to an average player (systems, map, "
        "objectives, economy, big reworks). Skip bug fixes and tiny number tweaks.\n"
        "Rules: use ONLY facts in the notes. Never invent numbers or names. Plain words. "
        "Each bullet under 18 words.\n"
        'Reply as JSON: {"bullets": ["...", "..."]}\n\n'
        f"PATCH: {title}\nNOTES:\n{clip(source_text, 9000)}"
    )
    return clean_bullets((ollama_json(cfg, prompt) or {}).get("bullets"), 5)


# Display order. A summary bullet goes to the first later group whose pattern matches,
# and to the first group (gameplay) when none do.
MAJOR_GROUPS = [
    ("🗺️ Map & gameplay", r""),
    ("🧪 Practice & spectator tools",
     r"sandbox|testing|\bbots?\b|spectat|replay|recording|dps|combat log|free shopping|"
     r"falloff guide|force spawn|speed ?graph|speedometer|routing"),
    ("🗳️ New hero voting", r"\bvot(e|es|ing)\b|priority token|poster"),
    ("🧩 Quality of life & settings",
     r"accessib|setting|keybind|subtitle|\bauto\b|report|lobb|comms|reticle|camera|color|"
     r"keyboard|\bIME\b|cloud|hideout|share"),
    ("🖥️ HUD, shop & pings",
     r"\bhud\b|health ?bar|health value|shop|ping|feed|indicator|minimap|voice|build|bount|"
     r"stats?\b|timer|tooltip|display|label|icon"),
]
MECHANIC_WORDS = re.compile(
    r"souls?|heal|buff|invisib|melee|items?\b|damage|regen|resist|bonus|reward|exchange|"
    r"corrupt|spawn|neutral|creature|crate", re.I)


def feature_chunks(features: list, size: int = 18) -> list[list]:
    """Split page features into themed chunks using the section part of their keys."""
    groups: list[list] = []
    last = None
    for key, title, body in features:
        theme = (key.split("_") + [""])[1]
        if theme != last and groups and len(groups[-1]) >= 3:
            groups.append([])
        elif not groups:
            groups.append([])
        groups[-1].append((title, body))
        last = theme
    return [g[i:i + size] for g in groups for i in range(0, len(g), size)]


def ai_major_digest(cfg: dict, title: str, prose: list[str], features: list) -> list[dict]:
    """Digest a major update: summarize small themed chunks, then sort the results.

    Small steps keep a small local model accurate. Returns [] if the model is unavailable.
    """
    rules = ("Rules: use ONLY facts in the text below. Never invent names or numbers. "
             "Skip lore and flavor text that has no gameplay information. "
             "Up to {n} bullets, each under 20 words, plain words, written as "
             "'Name: what it is or does'.\n"
             'Reply as JSON: {{"bullets": ["..."]}}\n\n')
    found: list[str] = []
    for chunk in feature_chunks(features):
        text = "\n".join(f"- {t}: {b}" for t, b in chunk)
        reply = ollama_json(cfg, (
            f"These are features from one part of the Deadlock update '{title}'. "
            "List the ones that change what a player can see, do, or use. Leave out entries "
            "that only describe a place, a creature's backstory, or a joke; if none qualify, "
            "reply with an empty list.\n" + rules.format(n=5) + text))
        if reply is None:
            return []
        found += clean_bullets(reply.get("bullets"), 5)

    buckets: dict[str, list[str]] = {label: [] for label, _ in MAJOR_GROUPS}
    for bullet in dict.fromkeys(found):
        label = next((lbl for lbl, pattern in MAJOR_GROUPS[1:] if re.search(pattern, bullet, re.I)),
                     MAJOR_GROUPS[0][0])
        buckets[label].append(bullet)
    sections = []
    for label, bullets in buckets.items():
        bullets.sort(key=lambda t: not MECHANIC_WORDS.search(t))   # stable: mechanics first
        if bullets:
            sections.append({"title": label, "bullets": bullets[:5]})

    letter = "\n".join(prose)
    if len(letter) > 800 and not features:
        reply = ollama_json(cfg, (
            f"This is the official Deadlock announcement '{title}'. "
            "List the key points a player needs to know: what changed and how it affects them.\n"
            + rules.format(n=6).replace("'Name: what it is or does'", "short statements")
            + clip(letter, 12000))) or {}
        if bullets := clean_bullets(reply.get("bullets"), 6):
            sections.append({"title": "⚡ Key points", "bullets": bullets})
    elif len(letter) > 800:
        reply = ollama_json(cfg, (
            f"This is the developers' letter posted with the Deadlock update '{title}'. "
            "Ignore everything about what is in this update. List ONLY the things they describe "
            "as future, upcoming, still in progress, or not started yet.\n"
            + rules.format(n=4).replace("'Name: what it is or does'", "short statements")
            + clip(letter, 8000))) or {}
        if bullets := clean_bullets(reply.get("bullets"), 4):
            sections.append({"title": "🔮 From the devs: what's next", "bullets": bullets})
    return sections


# --------------------------------------------------------------------------- update pages

def own_update_page(post: dict) -> re.Match | None:
    """The playdeadlock.com link, if this post is the announcement of that page."""
    m = re.search(r"https?://www\.playdeadlock\.com/([a-z0-9_-]+)", post.get("contents", ""), re.I)
    title = re.sub(r"[^a-z0-9]", "", post["title"].lower())
    return m if m and re.sub(r"[^a-z0-9]", "", m.group(1).lower()) in title else None


def fetch_update_page(post: dict) -> dict | None:
    """Major updates link to a playdeadlock.com page whose text lives in a JS bundle.

    Best effort: returns {"url", "strings": {key: text}} or None.
    """
    m = own_update_page(post)
    if not m:
        return None
    url, slug = m.group(0), m.group(1).lower()
    try:
        page = http_get(url).decode("utf-8", "replace")
        scripts = [html.unescape(s) for s in re.findall(r'<script[^>]+src="([^"]+)"', page)]
        main = next(s for s in scripts if "/main.js" in s)
        manifest = next(s for s in scripts if "/manifest.js" in s)
        base = main.split("javascript/")[0]
        chunk = re.search(rf'"\./{re.escape(slug)}_english\.json":\[\d+,(\d+)\]',
                          http_get(main).decode("utf-8", "replace")).group(1)
        digest = re.search(rf'\b{chunk}:"([0-9a-f]+)"',
                           http_get(manifest).decode("utf-8", "replace")).group(1)
        bundle = http_get(f"{base}javascript/react/{chunk}.js?contenthash={digest}")
        literal = re.search(r"JSON\.parse\(('.*')\)", bundle.decode("utf-8", "replace"), re.S)
        strings = json.loads(ast.literal_eval(literal.group(1)))
    except Exception as e:  # any change to Valve's site layout just disables this extra
        log(f"Update page details unavailable ({type(e).__name__}: {e})")
        return {"url": url, "strings": {}}
    clean = {k: re.sub(r"</?\d+>", "", str(v)).replace("\n", " ").strip()
             for k, v in strings.items()}
    return {"url": url, "strings": clean}


def page_features(strings: dict) -> list[tuple[str, str, str]]:
    out = []
    for key, title in strings.items():
        if key.endswith("_Title") and (body := strings.get(key[:-6] + "_Body")):
            out.append((key, title, body))
    return out


def page_heroes(strings: dict) -> list[str]:
    return [v for k, v in strings.items() if re.search(r"_Hero_[A-Za-z]+$", k)]


# --------------------------------------------------------------------------- rendering

def group_block(name: str, entries: list, cap: int, hero: bool = False) -> str:
    v = verdict(entries)
    icon = {"mixed": "🔀"}.get(v, EMOJI.get(v, "▫️"))
    buffs = sum(1 for k, _ in entries if k == "buff")
    nerfs = sum(1 for k, _ in entries if k == "nerf")
    tally = " · ".join(p for p in (f"🟢 {buffs}" if buffs else "", f"🔴 {nerfs}" if nerfs else "") if p)
    if hero:
        words = {"buff": "buffed", "nerf": "nerfed", "mixed": "mixed", "fix": "fixes",
                 "change": "changed"}
        head = f"### {hero_label(name)} — {icon} {words[v]}"
    else:
        head = f"### {icon} {name}"
    if len(entries) == 1 and not hero:
        return f"{EMOJI[entries[0][0]]} **{name}** — {clip(entries[0][1], 220)}"
    lines = [head + (f"  ({tally})" if buffs and nerfs else "")]
    lines += [f"{EMOJI[k]} {clip(t, 220)}" for k, t in entries[:cap]]
    if len(entries) > cap:
        lines.append(f"*…+{len(entries) - cap} more*")
    return "\n".join(lines)


def section_block(entries: list, cap: int) -> list[str]:
    blocks, shown = [], 0
    for kind, text in entries:
        if kind == "sub":
            blocks.append(f"**{text}**")
            continue
        if shown >= cap:
            continue
        shown += 1
        icon = EMOJI[kind] if kind in ("fix", "add", "remove") else "•"
        blocks.append(f"{icon} {clip(text, 260)}")
    total = sum(1 for k, _ in entries if k != "sub")
    if total > shown:
        blocks.append(f"*…+{total - shown} more in the full notes*")
    return blocks


def pack(title: str, blocks: list[str], color: int) -> list[dict]:
    """Split blocks across as many embeds as Discord's size limit needs."""
    chunks, current = [], ""
    for block in blocks:
        block = clip(block, EMBED_LIMIT)
        if current and len(current) + len(block) + 1 > EMBED_LIMIT:
            chunks.append(current)
            current = ""
        current = f"{current}\n{block}" if current else block
    if current:
        chunks.append(current)
    return [{"title": title if len(chunks) == 1 else f"{title} ({i}/{len(chunks)})",
             "description": c, "color": color} for i, c in enumerate(chunks, 1)]


def names_by_verdict(groups: OrderedDict, hero: bool = False) -> str:
    buckets = {"buff": [], "nerf": [], "mixed": [], "fix": [], "change": []}
    for name, entries in groups.items():
        buckets[verdict(entries)].append(hero_label(name) if hero else name)
    labels = [("buff", "🟢 **Buffed:**"), ("nerf", "🔴 **Nerfed:**"), ("mixed", "🔀 **Mixed:**"),
              ("change", "🔄 **Changed:**"), ("fix", "🔧 **Fixes only:**")]
    def short(names: list[str]) -> str:
        extra = f" *+{len(names) - 10} more*" if len(names) > 10 else ""
        return ", ".join(names[:10]) + extra

    return "\n".join(f"> {label} {short(buckets[k])}" for k, label in labels if buckets[k])


def render_patch(post: dict, notes: Notes, cfg: dict, updated: bool = False) -> list[dict]:
    link, total = post_link(post), notes.count()
    tags = list(notes.all_tagged())
    size = ("Tiny hotfix" if total <= 15 else "Small patch" if total <= 60
            else "Medium patch" if total <= 200 else "BIG patch")
    tally = " · ".join(
        f"{EMOJI[k]} {tags.count(k)} {one if tags.count(k) == 1 else many}" for k, one, many in
        (("buff", "buff", "buffs"), ("nerf", "nerf", "nerfs"), ("fix", "fix", "fixes"),
         ("add", "added", "added"), ("remove", "removed", "removed")) if tags.count(k))

    tl = [f"📏 **{size}** — {total} changes", tally]
    general_text = "\n".join(f"[{name}] {t}" for name, entries in notes.sections.items()
                             for k, t in entries if k not in ("fix", "sub"))
    big = ai_big_picture(cfg, post["title"], general_text.replace("**", "")) \
        if len(general_text) > 400 else []
    if big:
        tl.append("\n🧠 **Big picture**\n" + "\n".join(f"• {b}" for b in big))
    else:
        top = [t for entries in notes.sections.values() for k, t in entries
               if k not in ("fix", "sub")][:5]
        if top:
            tl.append("\n🌍 **Key changes**\n" + "\n".join(f"• {clip(t, 150)}" for t in top))
    for kind, label in (("add", "✨ **Added**"), ("remove", "🗑️ **Removed**")):
        found = [t for entries in notes.sections.values() for k, t in entries if k == kind][:4]
        if found:
            tl.append(f"\n{label}\n" + "\n".join(f"• {clip(t, 150)}" for t in found))
    if notes.heroes:
        tl.append(f"\n🦸 **Heroes changed ({len(notes.heroes)})**\n" + names_by_verdict(notes.heroes, hero=True))
    if notes.items:
        tl.append(f"\n🎒 **Items changed ({len(notes.items)})**\n" + names_by_verdict(notes.items))
    tl.append(f"\n👉 **[Read the full patch notes]({link})**")

    prefix = "🔁 Updated: " if updated else "🚨 "
    embeds = pack(clip(f"{prefix}Deadlock — {post['title']}", 250),
                  [p for p in tl if p], COLOR_MAIN)
    embeds[0]["url"] = link
    footer = "🟢 buff  🔴 nerf  🔀 mixed  🔧 fix  ✨ added  🗑️ removed  ·  tags are automatic"
    embeds[0]["footer"] = {"text": footer + ("  ·  Big picture is AI-written" if big else "")}
    embeds[0]["timestamp"] = dt.datetime.fromtimestamp(post["date"], dt.timezone.utc).isoformat()

    icons = {"general": "🌍", "street brawl": "🥊", "soul urn": "⚱️", "map": "🗺️"}
    for name, entries in notes.sections.items():
        icon = next((v for k, v in icons.items() if k in name.lower()), "📌")
        embeds += pack(f"{icon} {name}", section_block(entries, cfg["max_lines_per_section"]),
                       COLOR_SECTION)
    cap = cfg["max_lines_per_group"] if total <= 200 else min(cfg["max_lines_per_group"], 6)
    if notes.items:
        embeds += pack("🎒 Items", [group_block(n, e, cap) for n, e in notes.items.items()],
                       COLOR_SECTION)
    if notes.heroes:
        embeds += pack("🦸 Heroes", [group_block(n, e, cap, hero=True) for n, e in notes.heroes.items()],
                       COLOR_SECTION)
    return embeds


def render_announcement(post: dict, lines: list, cfg: dict) -> list[dict]:
    raw, link = post.get("contents", ""), post_link(post)
    prose = [t for k, t in lines if k in ("text", "bullet")]
    page = fetch_update_page(post)
    strings = page["strings"] if page else {}
    features, heroes = page_features(strings), page_heroes(strings)

    digest = ai_major_digest(cfg, post["title"], prose, features) \
        if features or sum(map(len, prose)) > 800 else []

    intro = next((v for k, v in strings.items() if k.endswith("Header_Description")), "") \
        or (prose[0] if prose else "")
    body = [clip(intro, 600)] if intro else []
    if heroes:
        body.append(f"\n🦸 **New heroes ({len(heroes)})**\n> " + " · ".join(hero_label(h) for h in heroes))
    if not digest and features:
        body.append(f"\n✨ **What's new ({len(features)} things)**\n"
                    + "\n".join(f"• **{t}** — {clip(b, 90)}" for _, t, b in features[:12]))
    elif not digest and len(prose) > 1:
        body.append("\n" + "\n\n".join(clip(p, 400) for p in prose[1:3]))
    links = f"\n👉 **[Read the announcement]({link})**"
    if page:
        links += f"\n🌐 **[See the full update page]({page['url']})**"

    major = bool(page)
    embeds = pack(clip(f"{'🎉' if major else '📣'} Deadlock — {post['title']}", 250),
                  body + ([] if digest else [links]), COLOR_MAJOR if major else COLOR_MAIN)
    embeds[0]["url"] = link
    embeds[0]["timestamp"] = dt.datetime.fromtimestamp(post["date"], dt.timezone.utc).isoformat()
    image = first_image(raw)
    if image:
        embeds[0]["image"] = {"url": image}
    if digest:
        blocks = [f"### {s['title']}\n" + "\n".join(f"• {b}" for b in s["bullets"])
                  for s in digest]
        tail = pack("⚡ What changed", blocks + [links], COLOR_SECTION)
        tail[-1]["footer"] = {"text": "Summary is AI-written — check the links for exact details"}
        embeds += tail
    return embeds


def render_post(post: dict, cfg: dict, lexicon: dict, only_lines: list | None = None) -> list[dict]:
    lines = only_lines if only_lines is not None else clean_lines(post.get("contents", ""))
    if is_patch_notes(lines) or only_lines is not None:
        return render_patch(post, parse_notes(lines, lexicon), cfg, updated=only_lines is not None)
    return render_announcement(post, lines, cfg)


# --------------------------------------------------------------------------- discord

def discord_send(webhook: str, payload: dict) -> None:
    data = json.dumps(payload).encode()
    for _ in range(5):
        req = urllib.request.Request(webhook + "?wait=true", data=data, headers={
            "Content-Type": "application/json", "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=30):
                return
        except urllib.error.HTTPError as e:
            if e.code != 429:
                raise RuntimeError(f"Discord rejected the message (HTTP {e.code}): "
                                   f"{e.read().decode('utf-8', 'replace')[:300]}") from None
            wait = float(json.loads(e.read() or b"{}").get("retry_after", 2))
            time.sleep(min(wait, 30) + 0.25)
    raise RuntimeError("Discord kept rate-limiting; gave up after 5 tries")


def deliver(embeds: list[dict], cfg: dict, webhook: str, dry_run: bool) -> None:
    if dry_run:
        text = "\n\n".join(
            f"━━━ {e['title']} ━━━\n{e['description']}"
            + (f"\n[image] {e['image']['url']}" if e.get("image") else "")
            + (f"\n[footer] {e['footer']['text']}" if e.get("footer") else "")
            for e in embeds)
        print(text + "\n")
        with PREVIEW_PATH.open("a", encoding="utf-8") as f:
            f.write(text + "\n\n")
        return
    for i, embed in enumerate(embeds):
        payload = {"username": cfg["bot_name"], "embeds": [embed],
                   "allowed_mentions": {"parse": ["roles", "everyone"]}}
        if i == 0 and cfg.get("mention"):
            payload["content"] = cfg["mention"]
        discord_send(webhook, payload)
        time.sleep(0.6)


# --------------------------------------------------------------------------- commands

def fingerprint(post: dict) -> str:
    return hashlib.sha256(post.get("contents", "").encode("utf-8")).hexdigest()[:16]


def line_keys(post: dict) -> list[str]:
    return [f"{k}|{t}" for k, t in clean_lines(post.get("contents", ""))]


def added_lines(post: dict, old_keys: list[str]) -> list[tuple[str, str]]:
    """Lines new since the last time we saw this post, keeping their section headers."""
    old, out, header, header_used = set(old_keys), [], None, True
    for kind, text in clean_lines(post.get("contents", "")):
        if kind == "header":
            header, header_used = (kind, text), False
        elif f"{kind}|{text}" not in old:
            if header and not header_used:
                out.append(header)
                header_used = True
            out.append((kind, text))
    return out


def is_major(post: dict) -> bool:
    raw = post.get("contents", "")
    return bool(own_update_page(post) and not is_patch_notes(clean_lines(raw))) or (
        len(raw) > 15000 and "minor" not in post["title"].lower())


def cmd_list(posts: list[dict]) -> None:
    for p in posts:
        kind = "MAJOR" if is_major(p) else "notes" if is_patch_notes(clean_lines(p["contents"])) else "news "
        print(f"{dt.datetime.fromtimestamp(p['date']):%Y-%m-%d}  {kind}  {p['gid']}  {p['title']}")


def cmd_timing(posts: list[dict]) -> None:
    """Show when Valve has historically published, in this PC's local time."""
    times = [dt.datetime.fromtimestamp(p["date"]) for p in posts]
    print(f"{len(times)} official posts, {min(times):%Y-%m-%d} to {max(times):%Y-%m-%d} (local time)\n")
    print("By day of week")
    for i, day in enumerate(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")):
        n = sum(1 for t in times if t.weekday() == i)
        print(f"  {day}  {n:>2}  {'#' * n}")
    print("\nBy hour of day")
    for hour in range(min(t.hour for t in times), max(t.hour for t in times) + 1):
        n = sum(1 for t in times if t.hour == hour)
        print(f"  {hour:02d}:00  {n:>2}  {'#' * n}")
    print(f"\nEarliest {min(t.time() for t in times):%H:%M}, latest {max(t.time() for t in times):%H:%M}")


def cmd_check(cfg: dict, webhook: str, dry_run: bool) -> None:
    state = load_json(STATE_PATH, {})
    first_run = "posts" not in state
    posts = fetch_posts(60 if first_run else cfg["fetch_count"])
    state["lexicon"] = learn_lexicon(posts, state.get("lexicon", {}))
    seen = state.setdefault("posts", {})
    sent = 0
    for post in sorted(posts, key=lambda p: p["date"]):
        gid, fp = post["gid"], fingerprint(post)
        record = seen.get(gid)
        if first_run:
            seen[gid] = {"fp": fp, "lines": line_keys(post)}
            continue
        if record and record["fp"] == fp:
            continue
        if record:
            new = added_lines(post, record.get("lines", []))
            if sum(1 for k, _ in new if k == "bullet") == 0:
                seen[gid] = {"fp": fp, "lines": line_keys(post)}
                continue
            embeds = render_post(post, cfg, state["lexicon"], only_lines=new)
        else:
            embeds = render_post(post, cfg, state["lexicon"])
        log(f"{'Preview' if dry_run else 'Posting'}: {post['title']} ({len(embeds)} messages)")
        deliver(embeds, cfg, webhook, dry_run)
        sent += 1
        if not dry_run:
            seen[gid] = {"fp": fp, "lines": line_keys(post)}
            STATE_PATH.write_text(json.dumps(state, indent=1), encoding="utf-8")
    if not dry_run:
        STATE_PATH.write_text(json.dumps(state, indent=1), encoding="utf-8")
    if first_run:
        log(f"First run: remembered {len(seen)} existing posts. New ones will be posted from now on.")
    elif not sent:
        log("No new Deadlock updates.")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:   # pythonw (scheduled runs) has no console
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Post Deadlock update summaries to Discord.")
    ap.add_argument("--list", action="store_true", help="show recent official posts and exit")
    ap.add_argument("--timing", action="store_true",
                    help="show which days and hours Valve usually posts")
    ap.add_argument("--post", metavar="GID", help="send one post by its id (see --list)")
    ap.add_argument("--latest-major", action="store_true", help="send the most recent major update")
    ap.add_argument("--latest-notes", action="store_true", help="send the most recent patch notes")
    ap.add_argument("--dry-run", action="store_true", help="print the messages instead of sending")
    args = ap.parse_args()

    cfg, webhook = load_config(), load_webhook()
    if args.list:
        cmd_list(fetch_posts(40))
        return 0
    if args.timing:
        cmd_timing(fetch_posts(100))
        return 0
    if not webhook and not args.dry_run:
        print("No webhook set. Put DISCORD_WEBHOOK_URL=... in the .env file next to this "
              "script (see README), or add --dry-run to preview.")
        return 2
    if args.dry_run:
        PREVIEW_PATH.write_text("", encoding="utf-8")

    if args.post or args.latest_major or args.latest_notes:
        posts = fetch_posts(60)
        lexicon = learn_lexicon(posts, load_json(STATE_PATH, {}).get("lexicon", {}))
        if args.post:
            picked = [p for p in posts if p["gid"] == args.post]
        elif args.latest_major:
            picked = [p for p in posts if is_major(p)][:1]
        else:
            picked = [p for p in posts if is_patch_notes(clean_lines(p["contents"]))][:1]
        if not picked:
            print("Could not find that post. Run with --list to see what is available.")
            return 1
        embeds = render_post(picked[0], cfg, lexicon)
        log(f"{'Preview' if args.dry_run else 'Posting'}: {picked[0]['title']} ({len(embeds)} messages)")
        deliver(embeds, cfg, webhook, args.dry_run)
        return 0

    cmd_check(cfg, webhook, args.dry_run)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        log(f"ERROR: {type(e).__name__}: {e}")
        sys.exit(1)
