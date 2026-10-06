# Deadlock Patch Bot

Posts a short, easy-to-scan summary in a Discord channel whenever Valve publishes
a Deadlock update: patch notes, major updates, new heroes, and announcements.

- **Source:** Steam's public news feed for Deadlock (no account or key needed).
- **Delivery:** a Discord channel webhook (no bot hosting or token needed).
- **Requirements:** Python 3.10+. No packages to install.

## What a post looks like

1. **TL;DR card** - patch size, buff/nerf counts, the big changes, what was added
   or removed, which heroes and items were buffed / nerfed / mixed, and the link
   to the full notes.
2. **General** (and any other sections such as Street Brawl) - one change per line.
3. **Items** and **Heroes** - grouped by name, numbers shown as `65 → 70`.

Legend: 🟢 buff · 🔴 nerf · 🔀 mixed · 🔧 fix · ✨ added · 🗑️ removed · 🔄 changed

Buff/nerf tags are worked out automatically from the wording (for example, a longer
cooldown counts as a nerf), so an odd line can be tagged wrong. The link to the
full notes is always included.

## Setup

1. In Discord: **channel ▸ Edit Channel ▸ Integrations ▸ Webhooks ▸ New Webhook ▸ Copy Webhook URL**.
2. Copy `.env.example` to `.env` and paste the URL after `DISCORD_WEBHOOK_URL=`.
3. Run it once so it remembers the posts that already exist (nothing is sent):

   ```
   python deadlock_patch_bot.py
   ```

4. Schedule it to run every 15 minutes (PowerShell):

   ```powershell
   $py = (Get-Command pythonw).Source
   $action = New-ScheduledTaskAction -Execute $py -Argument "deadlock_patch_bot.py" -WorkingDirectory (Get-Location).Path
   $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 15)
   Register-ScheduledTask -TaskName "DeadlockPatchBot" -Action $action -Trigger $trigger
   ```

The bot only runs while this PC is on. Anything published while it was off is
posted on the next run.

## Commands

| Command | What it does |
| --- | --- |
| `python deadlock_patch_bot.py` | Check for new posts and send them |
| `python deadlock_patch_bot.py --list` | Show recent official posts and their ids |
| `python deadlock_patch_bot.py --latest-major` | Send the most recent major update |
| `python deadlock_patch_bot.py --latest-notes` | Send the most recent patch notes |
| `python deadlock_patch_bot.py --post GID` | Send one specific post |

Add `--dry-run` to any command to print the messages (and save them to
`preview.md`) instead of sending them.

## Edited posts

Valve often adds follow-up hotfixes to an existing post. When a post changes, the
bot sends a "🔁 Updated" message containing only the new lines.

## AI summaries (optional)

If [Ollama](https://ollama.com) is running locally, the bot uses it for two things,
both labelled as AI-written in the message footer:

- the "Big picture" bullets on large patches
- the digest of major updates and long announcements, which are prose, not bullet lists

Without Ollama the bot still works and falls back to plain rule-based summaries.
Every hero, item and number line in a patch post is taken directly from Valve's
text, never from the AI.

## Settings

Optional. Create `config.json` next to the script with any of these:

```json
{
  "bot_name": "Deadlock Patch Bot",
  "mention": "",
  "max_lines_per_group": 8,
  "max_lines_per_section": 25,
  "ai_summary": "auto",
  "ollama_model": "qwen2.5:7b-instruct"
}
```

- `mention` - text placed above the first message, e.g. `<@&ROLE_ID>` to ping a role.
- `hero_emoji` - change or add a hero's emoji, e.g. `{"Haze": "😴", "New Hero": "🦊"}`.
  Heroes without one get 🦸.
- `ai_summary` - `"auto"` or `"off"`.
- `ollama_model` - a larger model gives better major-update digests.

## Files the bot creates

- `state.json` - which posts it has already seen
- `bot.log` - one line per run
- `preview.md` - output of the last `--dry-run`
