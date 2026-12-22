# AI Cost & Waste Report — a Belay add-on

Turns Belay Local's findings into a one-page report for managers: how much
AI coding agents spend on wasted work, why it happens, what to fix, and what it
would cost across a whole team.

Built on [Belay](https://getbelay.vercel.app) (open source, MIT, © Doplex Labs).
Belay detects the issues; this add-on turns them into a business report.

## Setup after cloning

You need Python 3.9 or later. There are no Python packages to install.

1. Install Belay Local from https://getbelay.vercel.app. The script looks for `belay` on your `PATH`, then in `~/.local/bin`.
2. Scan your own coding agent sessions:

   ```bash
   belay scan
   ```

3. Build the report from the root of this repo:

   ```bash
   python3 report.py
   ```

4. Open `ai-cost-report.html` in a browser.

The report uses the sessions on **your** computer, so your numbers will be different from anyone else's.

## Options

```bash
python3 report.py --redact --out demo-report.html
python3 report.py --team-size 40 --inr-rate 84 --out team.html
```

| Option | Default | What it does |
|---|---|---|
| `--out` | `ai-cost-report.html` | Name of the report file |
| `--team-size` | `25` | Number of developers in the yearly projection |
| `--inr-rate` | `84` | Rupees per US dollar |
| `--redact` | Off | Shows "Project A", "Project B" and so on instead of project names |

The script reads data only through Belay's local MCP server (`belay mcp`) and doesn't upload anything.

**Before sharing a report, read it through.** `--redact` hides project names only. The "Recommended fix"
text comes from your sessions and can include parts of commands, and the costs are still your real figures.

## Files that are not in this repo

| Missing file | What it is | Needed to run? | How to get it |
|---|---|---|---|
| `ai-cost-report.html` | A generated report with real usage data | No | Run `python3 report.py` |
| `demo-report.html` | The same report with project names hidden | No | Run it with `--redact --out demo-report.html` |
| Belay's session data | What the report is built from. Stored by Belay, not in this folder | **Yes** | Run `belay scan` |

`.gitignore` keeps all `.html` files out of git. Don't force-add them.

## Troubleshooting

- **`Belay not found`**: install Belay, or add it to your `PATH`.
- **The report is empty or shows ₹0**: run `belay scan` first. Belay may also have found no recurring issues yet.

## What it shows

- Measured waste in ₹ / tokens / agent hours
- Breakdown by cause and by project
- Top recurring issues with an 8-week trend and the recommended fix
- A team-level yearly projection (a linear estimate, labelled as such)
