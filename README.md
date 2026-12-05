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

4. Schedule it (PowerShell). This checks five times a day, at 12:00, 13:00, 17:00, 20:00
   and 22:00:

   ```powershell
   $py = (Get-Command pythonw).Source
   $action = New-ScheduledTaskAction -Execute $py -Argument "deadlock_patch_bot.py" -WorkingDirectory (Get-Location).Path
   $triggers = "12:00", "13:00", "17:00", "20:00", "22:00" | ForEach-Object { New-ScheduledTaskTrigger -Daily -At $_ }
   Register-ScheduledTask -TaskName "DeadlockPatchBot" -Action $action -Trigger $triggers
   ```

The bot only runs while this PC is on. Anything published while it was off is
posted on the next run.

### Why those hours

Valve posts in the afternoon and evening, US Eastern time. Of the 40 official
posts from October 2024 to October 2026, every one landed between 12:28 and
20:59 Eastern, and 28 of them between 15:00 and 18:00. Every day of the week
has had posts, so the schedule runs daily. The five check times cover that
window and match when the channel is actually read; a post waits at most until
the next check. Run `python deadlock_patch_bot.py --timing` to see the current
numbers and adjust the times if the pattern shifts.

## Commands

| Command | What it does |
| --- | --- |
| `python deadlock_patch_bot.py` | Check for new posts and send them |
| `python deadlock_patch_bot.py --list` | Show recent official posts and their ids |
| `python deadlock_patch_bot.py --timing` | Show which days and hours Valve usually posts |
| `python deadlock_patch_bot.py --latest-major` | Send the most recent major update |
| `python deadlock_patch_bot.py --latest-notes` | Send the most recent patch notes |
| `python deadlock_patch_bot.py --post GID` | Send one specific post |

Add `--dry-run` to any command to print the messages (and save them to
`preview.md`) instead of sending them.

## Overwatch

`overwatch_patch_bot.py` does the same job for Overwatch and posts to its own
channel. It shares the formatting and Discord code in `deadlock_patch_bot.py`.

- **Source:** Blizzard's official patch notes page
  (https://overwatch.blizzard.com/en-us/news/patch-notes/). The Steam feed for
  Overwatch is mostly marketing and leaves out hotfix notes.
- **Webhook:** `OVERWATCH_WEBHOOK_URL=` in `.env`.
- **State:** `overwatch_state.json`.

| Command | What it does |
| --- | --- |
| `python overwatch_patch_bot.py` | Check for new patches and send them |
| `python overwatch_patch_bot.py --list` | Show the patches on the current page |
| `python overwatch_patch_bot.py --latest` | Send the most recent patch |
| `python overwatch_patch_bot.py --post patch-2026-10-06` | Send one specific patch |
| `python overwatch_patch_bot.py --timing` | Show which weekdays patches land on |

Posts follow the page's own sections (season content, general, competitive,
heroes by role, Stadium, maps, bug fixes). Hero entries include a one-line
developer comment when Blizzard gives one. Hit-volume changes are listed without
buff/nerf tags.

Schedule (13 checks a week): weekdays at 14:30 and 18:00, an extra 21:00 check
on Tuesday and Thursday, and a Saturday 12:00 catch-up for late-Friday hotfixes.

```powershell
$action = New-ScheduledTaskAction -Execute (Get-Command pythonw).Source -Argument "overwatch_patch_bot.py" -WorkingDirectory (Get-Location).Path
$weekdays = "Monday", "Tuesday", "Wednesday", "Thursday", "Friday"
$triggers = @(
  (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $weekdays -At "14:30"),
  (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $weekdays -At "18:00"),
  (New-ScheduledTaskTrigger -Weekly -DaysOfWeek "Tuesday", "Thursday" -At "21:00"),
  (New-ScheduledTaskTrigger -Weekly -DaysOfWeek "Saturday" -At "12:00")
)
Register-ScheduledTask -TaskName "OverwatchPatchBot" -Action $action -Trigger $triggers
```

Why: patches average about one a week, and of 112 patches from October 2024 to October 2026, none landed on a weekend
(Tue 47, Thu 27, Wed 16, Fri 15, Mon 7). Blizzard's page gives dates only; the
14 patch-note threads on the official forum were posted between 12:01 and 17:07
Eastern, 11 of them between 12:59 and 14:12.

Settings in `config.json`: `overwatch_bot_name`, `overwatch_mention`,
`overwatch_hero_emoji` (same shape as `hero_emoji`).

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

## Contributing

Pull requests are welcome: bug fixes, better parsing of patch notes, new hero emojis,
or support for other games. Open an issue first for bigger changes. Never commit a
`.env` file or a webhook URL.

## License

[MIT](LICENSE)
