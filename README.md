# WhaleFollow

Follows a handful of Polymarket sports bettors, only in the sport and bet type each one has an edge in, and grades every
copy bet on Kalshi: pre-game fills only, Kalshi price one minute after his buying must be at most 3¢ worse, results after
Kalshi's taker fee, units relative to each bettor's normal bet size.

- `run_once.py` does one refresh and writes `docs/state.json`. GitHub Actions runs it every ~15 minutes (`.github/workflows/refresh.yml`).
- `docs/index.html` is the dashboard GitHub Pages serves.
- `whale_live.py` is the engine (also runs on its own as a local dashboard: `python3 whale_live.py`).
- Set repository variables or edit the workflow to pin a week with `WF_FROM` / `WF_TO`; otherwise it tracks the current Wednesday-to-Tuesday week.
