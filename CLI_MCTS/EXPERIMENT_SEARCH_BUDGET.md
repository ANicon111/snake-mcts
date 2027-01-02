# Search Budget Scaling (`10, 50, 100, 500, 1000` Rollout Iterations)

- **Agent Script**: `cli_mcts/snake_cli_search_budget.py` (minimal diff from `cli_mcts/snake_cli_mcts.py` — search for `# CHANGE [SEARCH_BUDGET]`)
- **Baseline Script**: `cli_mcts/snake_cli_mcts.py`
- **Quick-Test Option**: `search_budget` (alias: `budget`)
- **Environment**: `11×11` Battlesnake CLI (`standard` ruleset, full observability, `500 ms` HTTP deadline)

---

## Hypothesis & Minimal Change

- **What Changed**:
  1. Replaces the wall-clock rollout cap (`rollout_budget_per_candidate_seconds = 0.040`) in `select_move` with a deterministic iteration budget `ROLLOUT_ITERATIONS_BUDGET` ($N \in \{10, 50, 100, 500, 1000\}$) distributed evenly across the top candidate branches (`maximum_candidate_branches_for_rollout = 3`).
  2. Adds an optional `ENFORCE_TIME_BUDGET` guard (`0` = always complete all $N$ iterations; `1` = stop early at `TOTAL_MOVE_TIME_BUDGET_SECONDS`) and appends per-game metrics to a timestamped CSV file on `/end`.
- **Inspect Exact Diff**:
  ```bash
  diff -u cli_mcts/snake_cli_mcts.py cli_mcts/snake_cli_search_budget.py
  ```
- **Hypothesis**: Increasing fixed rollout iterations from `10` to `500` improves dead-end trap detection and raises win rate monotonically, while pushing to `1000` iterations yields diminishing tactical returns and risks exceeding the `500 ms` HTTP deadline on dense boards.
  - **`ROLLOUT_ITERATIONS_BUDGET` ($N$, default `100`, integer)**: Lowering $N$ (`100` → `50` → `10`) increases Monte Carlo variance in survival estimates, causing occasional blind turns into multi-step self-enclosure traps. Raising $N$ (`100` → `500` → `1000`) stabilizes survival estimates and improves win rate up to a Pareto knee around `100–500`, after which latency rises linearly with minimal win-rate gain.
  - **`ROLLOUT_HORIZON_STEPS` ($H$, default `10`, integer)**: Increasing $H$ (e.g., `10` → `14`) checks deeper self-enclosure traps per rollout, increasing per-move latency linearly when $N$ is fixed; decreasing $H$ (e.g., `10` → `6`) speeds up each iteration at the cost of missing mid-corridor traps.
  - **`TOTAL_MOVE_TIME_BUDGET_SECONDS` (default `0.25`, float)**: When `ENFORCE_TIME_BUDGET=1`, lowering the move budget from `0.25` to `0.15` caps worst-case latency well under the `500 ms` deadline, but truncates high-$N$ runs (`500` or `1000`) early—reducing effective search depth on dense boards.
  - **`ROLLOUT_BUDGET_PER_CANDIDATE_SECONDS` (default `0.040`, float)**: Used only when `ROLLOUT_ITERATIONS_BUDGET=0` (wall-clock fallback). Lowering from `0.040` to `0.020` halves rollout count per branch (~50% fewer simulations) and reduces move latency, slightly lowering trap-avoidance accuracy.
  - **`ENFORCE_TIME_BUDGET` (default `0`, categorical `0` / `1`)**: Keeping `0` guarantees exact iteration counts ($N$) so latency scaling and `>500 ms` timeout rates can be measured cleanly; switching to `1` prevents HTTP timeouts at `N = 1000` by cutting off unfinished iterations at `TOTAL_MOVE_TIME_BUDGET_SECONDS`.

---

## Parameters & What to Change

Override via environment variables or edit the `DEFAULT_*` constants at the top of `cli_mcts/snake_cli_search_budget.py`.

| Parameter | Env Variable | Default | Suggested Values |
| :--- | :--- | :--- | :--- |
| **Rollout Iteration Budget ($N$)** | `ROLLOUT_ITERATIONS_BUDGET` | `100` | `10`, `50`, `100`, `500`, `1000` (`0` = wall-clock) |
| **Rollout Horizon ($H$)** | `ROLLOUT_HORIZON_STEPS` | `10` | `10`, `12`, `14` |
| **Move Time Budget (s)** | `TOTAL_MOVE_TIME_BUDGET_SECONDS` | `0.25` | `0.15`, `0.25`, `0.35` (stay `< 0.50`s) |
| **Per-Branch Wall-Clock Fallback (s)** | `ROLLOUT_BUDGET_PER_CANDIDATE_SECONDS` | `0.040` | `0.020`, `0.040` (used if $N=0$) |
| **Enforce Wall-Clock Cutoff** | `ENFORCE_TIME_BUDGET` | `0` | `0` (fixed $N$) or `1` (hard cutoff) |
| **Enable CSV Logging** | `LOG_TO_CSV` | `1` | `1` (on) or `0` (off) |
| **CSV Output Directory** | `LOG_DIR` | `logs` | Root `logs/` directory |

---

## How to Run

### Quick Test (single command)

```bash
# Search Budget (N=100, port 8080) vs. Random Baseline (port 8081)
ROLLOUT_ITERATIONS_BUDGET=100 PRIMARY_TYPE=search_budget OPPONENT_TYPE=random python3 cli_mcts/quick_test_cli.py

# Search Budget (N=500, port 8080) vs. Baseline CLI MCTS (port 8081)
ROLLOUT_ITERATIONS_BUDGET=500 PRIMARY_TYPE=search_budget OPPONENT_TYPE=mcts python3 cli_mcts/quick_test_cli.py

# Swap ports: Baseline CLI MCTS (8080) vs. Search Budget (N=100, 8081)
ROLLOUT_ITERATIONS_BUDGET=100 PRIMARY_TYPE=mcts OPPONENT_TYPE=search_budget python3 cli_mcts/quick_test_cli.py
```

### Manual 3-Terminal Run (recommended for sweeping $N \in \{10, 50, 100, 500, 1000\}$)

```bash
# Terminal 1 (change ROLLOUT_ITERATIONS_BUDGET to 10, 50, 100, 500, or 1000)
PORT=8080 ROLLOUT_ITERATIONS_BUDGET=100 python3 cli_mcts/snake_cli_search_budget.py

# Terminal 2 (constant opponent: cli_mcts/snake_cli_mcts.py or snake_random.py)
PORT=8081 python3 cli_mcts/snake_cli_mcts.py

# Terminal 3 (runs match + appends match row to logs/cli_match_results_<YYYYMMDD>.csv)
python3 cli_mcts/run_battlesnake_cli.py
```

### Automated 20-Game Sweep (with Halfway Port Swaps)

```bash
# Runs 20 games per N setting (10 on port 8080, 10 on port 8081) vs. Baseline CLI MCTS
python3 cli_mcts/run_cli_experiments.py --experiment search_budget --opponent mcts --games 20
```

---

## CSV Log Output

1. **Per-Agent Telemetry** (appended on `/end`):
   ```text
   logs/cli_search_budget_n<N>_<YYYYMMDD_HHMMSS>.csv
   ```
   Columns: `timestamp, game_id, turns, final_length, final_health, status, rollout_iterations_budget, horizon_steps, time_budget_s, enforce_time_budget, avg_completed_rollouts_per_turn, avg_move_ms, max_move_ms, timeouts_over_500ms`

2. **Match Results Log** (appended by `cli_mcts/run_battlesnake_cli.py`):
   ```text
   logs/cli_match_results_<YYYYMMDD>.csv
   ```
   Columns: `timestamp, snake_1_name, snake_1_url, snake_2_name, snake_2_url, winner, outcome, turns, snake_1_alive, snake_1_elimination, snake_1_final_length, snake_1_final_health, snake_1_avg_latency_ms, snake_2_alive, snake_2_elimination, snake_2_final_length, snake_2_final_health, snake_2_avg_latency_ms, duration_s`

---

## Expected Results

| Rollout Budget ($N$) | Time Budget Example (`TOTAL_MOVE_TIME_BUDGET_SECONDS`) | Expected Win Rate vs. `snake_cli_mcts.py` | Expected Mean Latency (`avg_move_ms`) | Expected `>500 ms` Timeouts |
| :---: | :---: | :--- | :--- | :--- |
| `10` | `0.25` (or `0.15` w/ cutoff) | Lowest (noisy trap estimates) | `~1–3 ms` | `0` |
| `50` | `0.25` (or `0.15` w/ cutoff) | Moderate improvement over `10` | `~5–10 ms` | `0` |
| `100` *(default)* | `0.25` | Strong balance (Pareto knee) | `~10–25 ms` | `0` |
| `500` | `0.25` | Highest or near-highest | `~45–120 ms` | Rare (`0%`) |
| `1000` | `0.25` (`ENFORCE_TIME_BUDGET=0`) | Similar to `500` (diminishing returns) | `~90–240 ms` | Occasional spikes near `500 ms` |
| `1000` | `0.15` (`ENFORCE_TIME_BUDGET=1`) | Slightly below uncapped `500` (truncated) | `~150 ms` capped | `0` |

---

## How to Collect & Fill Actual Results

1. Run at least `10–20` games per budget $N \in \{10, 50, 100, 500, 1000\}$ against the same fixed opponent (swap ports `8080`/`8081` halfway through to avoid spawn bias).
2. Open `logs/cli_match_results_<YYYYMMDD>.csv` to count **Wins**, **Losses**, **Draws**, and **Mean Turns** for each configuration (`snake_1_name` / `snake_2_name` includes `N=...`).
3. Open `logs/cli_search_budget_n<N>_<timestamp>.csv` to read **Avg Completed Rollouts**, **Avg / Max Move (ms)**, and **Timeouts (`>500 ms`)**.

### Actual Results Form

- **Date**: `YYYY-MM-DD`
- **Match CSV File**: `logs/cli_match_results_________________.csv`
- **Agent CSV File(s)**: `________________________________________`
- **Opponent**: `[ ] snake_random.py` `[ ] cli_mcts/snake_cli_mcts.py` `[ ] Other: ________`
- **Games per Setting**: `____` (half on port `8080`, half on port `8081`)

| Budget ($N$) | `ENFORCE_TIME_BUDGET` | Games | Wins | Losses | Draws | Win Rate (%) | Mean Turns | Avg Rollouts / Turn | Avg / Max Move (ms) | Timeouts (`>500 ms`) |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `10` | `0` | | | | | | | | / | |
| `50` | `0` | | | | | | | | / | |
| `100` | `0` | | | | | | | | / | |
| `500` | `0` | | | | | | | | / | |
| `1000` | `0` | | | | | | | | / | |
| `1000` | `1` (`0.15s`) | | | | | | | | / | |

### Notes
- **Pareto knee observed**: `Best trade-off at N = ____ (win rate ___%, avg move ___ ms).`
- **Latency scaling**: `10 -> 1000 iterations increased avg_move_ms from ___ ms to ___ ms.`
- **Observations**: `________________________________________`
