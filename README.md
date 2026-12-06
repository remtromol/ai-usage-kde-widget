<div align="center">

# AI Usage — KDE Plasma Widget (Antigravity & Claude Edition)

**Antigravity & Claude usage limits, burn-rate statistics, and reset forecasts — native in your Plasma panel.**

[![KDE Plasma 6](https://img.shields.io/badge/KDE%20Plasma-6-1d99f3?logo=kde&logoColor=white)](https://kde.org/plasma-desktop/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab?logo=python&logoColor=white)](https://www.python.org/)
![stdlib only](https://img.shields.io/badge/deps-stdlib%20only-44cc11)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

<br>

<img src="docs/preview.jpg" alt="AI Usage KDE Plasma widget showing Antigravity Session, Weekly, Claude, and Claude Weekly quotas along with the Usage Statistics & Forecast panel." width="480">

</div>

A focused fork of [burakgon/ai-usage-kde-widget](https://github.com/burakgon/ai-usage-kde-widget) tailored specifically for **Antigravity** and **Claude**, with built-in local usage history tracking, burn-rate analytics, and reset-time usage forecasting.

## Supported tools

| Tool | What you see | Where the login comes from |
| --- | --- | --- |
| **Antigravity** | Session, Weekly, Argon Weekly, Claude, and Claude Weekly limits | Antigravity's Google login, or the running app / `agy` (`ANTIGRAVITY_CSRF_TOKEN` & `ANTIGRAVITY_SERVER_CSRF_TOKEN`) |
| **Claude Code** | Session, Weekly, Sonnet, and Fable limits, extra usage, banked resets | Claude Code's saved login |

Only installed tools are shown. All other providers from upstream have been removed to keep the popup fast and clutter-free.

## Features

- **Usage Statistics & Forecast panel.** Switch between any active quota window (`Session`, `Weekly`, `Claude`, `Claude Weekly`) to view:
  - **Run-out ETA**: Estimates when you'll hit 100% at your current pace, or confirms you're on track to last until reset.
  - **Estimated usage/left at reset**: Shows the projected percentage when the reset arrives along with a shaded likely range band (respecting the **Left / Used** toggle).
  - **Rolling 24h Daily Budget & Allowance warnings**: Weekly windows warn at `14.3%/day` on Day 1 after reset, then switch on Day 2+ to a dynamic remaining daily allowance (`remaining % / remaining days`) measured over the rolling last 24 hours.
  - **Bayesian Daily Pace vs. Hourly Session Burn**: Weekly quotas forecast in `%/day` (shrinking early-week bursts toward historical weekly pace), while 5-hour session windows track active `%/h` burn rate vs. safe pace.
  - **Usage Trend & Projection chart**: Live sparkline of recorded readings, uniform even-pace guide line, schedule buffer/deficit readout, and dashed projection trajectory.
- **Local SQLite history.** Readings are stored locally in `~/.local/share/ai-usage-kde/usage_history.db` (deduplicated, automatic 30-day retention, zero external dependencies) so forecasts improve over time.
- **Left or used.** Toggle between remaining and used percentages from the popup header. Bars turn orange at 60% used and red at 85%.
- **Panel metrics & native styling.** Pick which metrics appear in the panel (`S`, `W`, `Cl`, `ClW`, etc.) with native Plasma/Kirigami theming and locale formatting.
- **Calm about failures.** Temporary errors or rate limits keep the last good reading visible and back off automatically.

## Install

```bash
git clone https://github.com/remtromol/ai-usage-kde-widget.git
cd ai-usage-kde-widget
./scripts/install.sh --restart-plasma
```

The script installs the dependency-free Python helper into the user Python site, installs or upgrades the plasmoid, and optionally reloads Plasma.

Then right-click your panel, choose **Add Widgets…**, search for **AI Usage**, and add it.

Manual installation:

```bash
python3 -m pip install --user --break-system-packages .
kpackagetool6 -t Plasma/Applet -i plasmoid
```

Use `-u plasmoid` instead of `-i` when upgrading an existing install.

## Helper CLI

```bash
ai-usage-kde --json
ai-usage-kde --providers=antigravity,claude
ai-usage-kde --providers=claude --reset-details=claude --login-tags=claude
ai-usage-kde --catalog
```

The JSON v2 response includes detected providers, quota windows, reset times, and per-window `analytics` (`burn_rate_per_hour`, `safe_pace_per_hour`, `projected_used_clamped`, `projected_used_low`, `projected_used_high`, `estimated_exhaustion_at`, `history_points`). It never contains credentials.

## Requirements

- KDE Plasma 6 and Qt 6
- Python 3.11 or newer (standard library only)
- `secret-tool` when credentials are stored in the Linux Secret Service

## Privacy

- No tokens, credentials, or raw API responses are logged or printed.
- Usage percentages and timestamps are stored **locally only** in `~/.local/share/ai-usage-kde/usage_history.db` (pruned after 30 days) solely to compute burn-rate statistics and trend charts.
- Short-lived renewed access tokens for Antigravity are cached with mode `0600` under `$XDG_CACHE_HOME/ai-usage-kde`. See [Privacy](docs/privacy.md) for details.

## Testing

```bash
PYTHONPATH=src python3 -m unittest tests/test_history_and_analytics.py -v
```

## Credits

Forked from [burakgon/ai-usage-kde-widget](https://github.com/burakgon/ai-usage-kde-widget) (Linux companion of [ai-usage-menubar](https://github.com/burakgon/ai-usage-menubar), adapting provider contracts from [OpenUsage](https://github.com/robinebers/openusage)).

## License

[MIT](LICENSE)
