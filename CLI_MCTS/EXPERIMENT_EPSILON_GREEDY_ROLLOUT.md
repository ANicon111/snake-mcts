# Flood-Fill-Guided $\epsilon$-Greedy Rollout Policy

- **Agent Script**: `cli_mcts/snake_cli_epsilon_greedy_rollout.py` (minimal diff from `cli_mcts/snake_cli_mcts.py` — search for `# CHANGE [EPSILON_GREEDY]`)
- **Baseline Script**: `cli_mcts/snake_cli_mcts.py` (equivalent to `ROLLOUT_EPSILON=1.0` uniform random playout)
- **Quick-Test Option**: `epsilon_greedy` (alias: `greedy_rollout`)
- **Environment**: `11×11` Battlesnake CLI (`standard` ruleset, full observability, `500 ms` HTTP deadline)

---

## Hypothesis & Minimal Change

- **What Changed**:
  1. Replaces `random.choice(valid_rollout_next_coordinates)` inside the rollout simulation loop with `select_epsilon_greedy_rollout_next_coordinate(...)`.
  2. With probability $\epsilon$ (`ROLLOUT_EPSILON`), the playout picks uniformly at random; with probability $1 - \epsilon$, it selects among valid neighbors maximizing `(has_at_least_2_exits, local_flood_fill_space)` using `count_reachable_cells_via_flood_fill(..., maximum_cells_to_explore=ROLLOUT_GUIDED_FLOOD_FILL_CAP)`.
  3. Logs per-game completed rollout counts and move latencies to a timestamped CSV file on `/end`.
- **Inspect Exact Diff**:
  ```bash
  diff -u cli_mcts/snake_cli_mcts.py cli_mcts/snake_cli_epsilon_greedy_rollout.py
  ```
- **Hypothesis**: Uniform random rollouts frequently step into immediate 1-tile dead ends, injecting high noise into branch survival rates. Using a flood-fill-guided $\epsilon$-greedy playout policy ($\epsilon = 0.2$) prunes trivial dead ends during playouts, improving signal separation between open corridors and deceptive pockets—especially at fixed or limited iteration budgets—while reducing raw rollouts per second due to per-step flood-fill checks.
  - **`ROLLOUT_EPSILON` ($\epsilon$, default `0.2`, float)**: Lowering $\epsilon$ (`0.2` → `0.05`) makes rollouts almost purely greedy toward open space, further reducing estimator variance and dead-end noise, though at $\epsilon \approx 0.0$–`0.05` playouts may become overly deterministic and miss rare non-greedy trap scenarios. Raising $\epsilon$ toward `1.0` recovers the uniform random baseline (`snake_cli_mcts.py`).
  - **`ROLLOUT_GUIDED_FLOOD_FILL_CAP` (default `25`, integer)**: Lowering the cap (e.g., `25` → `10`) speeds up each guided step and increases total completed rollouts under fixed wall-clock time, while slightly weakening pocket-depth discrimination; raising it (`25` → `50`) sharpens pocket avoidance at a throughput cost.
  - **`ROLLOUT_BUDGET_PER_CANDIDATE_SECONDS` (default `0.040`, float)**: Lowering the per-branch wall-clock budget from `0.040` to `0.020` cuts rollout volume in half and lowers move latency; guided playouts ($\epsilon = 0.2$) retain stronger survival separation than uniform random playouts ($\epsilon = 1.0$) under tight `0.020s` budgets.
  - **`TOTAL_MOVE_TIME_BUDGET_SECONDS` (default `0.25`, float)**: Lowering from `0.25` to `0.15` tightens the outer move guard (requiring `remaining > 0.05s` to run rollouts), capping total decision time earlier while leaving less margin on slow turns.
  - **`ROLLOUT_ITERATIONS_BUDGET` (default `0`, integer)**: When `0`, rollouts use wall-clock `ROLLOUT_BUDGET_PER_CANDIDATE_SECONDS`; setting a positive cap (e.g., `100`) isolates pure policy quality (informed vs. uniform playouts) at identical rollout counts.
  - **`ROLLOUT_HORIZON_STEPS` ($H$, default `10`, integer)**: Longer horizons (`10` → `14`) amplify the difference between uniform random self-traps and guided survival at the expense of slower individual rollouts.

---

## Parameters & What to Change

Override via environment variables or edit the `DEFAULT_*` constants at the top of `cli_mcts/snake_cli_epsilon_greedy_rollout.py`.

| Parameter | Env Variable | Default | Suggested Values |
| :--- | :--- | :--- | :--- |
| **Exploration Probability ($\epsilon$)** | `ROLLOUT_EPSILON` | `0.2` | `0.05`, `0.2`, `0.5`, `1.0` |
| **Guided Flood-Fill Cap** | `ROLLOUT_GUIDED_FLOOD_FILL_CAP` | `25` | `10`, `25`, `50` |
| **Fixed Rollout Cap ($N$)** | `ROLLOUT_ITERATIONS_BUDGET` | `0` (wall-clock) | `0` for wall-clock; `100` for fixed-count check |
| **Per-Branch Budget (s)** | `ROLLOUT_BUDGET_PER_CANDIDATE_SECONDS` | `0.040` | `0.020`, `0.040` |
| **Move Time Budget (s)** | `TOTAL_MOVE_TIME_BUDGET_SECONDS` | `0.25` | `0.15`, `0.25`, `0.35` (stay `< 0.50`s) |
| **Rollout Horizon ($H$)** | `ROLLOUT_HORIZON_STEPS` | `10` | `10`, `12`, `14` |
| **Enable CSV Logging** | `LOG_TO_CSV` | `1` | `1` (on) or `0` (off) |
| **CSV Output Directory** | `LOG_DIR` | `logs` | Root `logs/` directory |

---

## How to Run

### Quick Test (single command)

```bash
# Guided Epsilon-Greedy (eps=0.2, port 8080) vs. Baseline CLI MCTS (port 8081)
ROLLOUT_EPSILON=0.2 PRIMARY_TYPE=epsilon_greedy OPPONENT_TYPE=mcts python3 cli_mcts/quick_test_cli.py

# Low-epsilon comparison (eps=0.05) at fixed 100 rollouts vs. Baseline CLI MCTS
ROLLOUT_EPSILON=0.05 ROLLOUT_ITERATIONS_BUDGET=100 PRIMARY_TYPE=epsilon_greedy OPPONENT_TYPE=mcts python3 cli_mcts/quick_test_cli.py

# Guided Epsilon-Greedy (eps=0.2, port 8080) vs. Random Baseline (port 8081)
ROLLOUT_EPSILON=0.2 PRIMARY_TYPE=epsilon_greedy OPPONENT_TYPE=random python3 cli_mcts/quick_test_cli.py
```

### Manual 3-Terminal Run (recommended for sweeping $\epsilon \in \{0.05, 0.2, 1.0\}$)

```bash
# Terminal 1 (change ROLLOUT_EPSILON to 0.05, 0.2, or 1.0)
PORT=8080 ROLLOUT_EPSILON=0.2 python3 cli_mcts/snake_cli_epsilon_greedy_rollout.py

# Terminal 2 (opponent: cli_mcts/snake_cli_mcts.py or snake_random.py)
PORT=8081 python3 cli_mcts/snake_cli_mcts.py

# Terminal 3 (runs match + appends match row to logs/cli_match_results_<YYYYMMDD>.csv)
python3 cli_mcts/run_battlesnake_cli.py
```

### Automated 20-Game Sweep (with Halfway Port Swaps)

```bash
# Runs 20 games per epsilon setting (10 on port 8080, 10 on port 8081) vs. Baseline CLI MCTS
python3 cli_mcts/run_cli_experiments.py --experiment epsilon_greedy --opponent mcts --games 20
```

---

## CSV Log Output

1. **Per-Agent Telemetry** (appended on `/end`):
   ```text
   logs/cli_epsilon_greedy_eps<eps>_<YYYYMMDD_HHMMSS>.csv
   ```
   Columns: `timestamp, game_id, turns, final_length, final_health, status, rollout_epsilon, guided_flood_fill_cap, horizon_steps, time_budget_s, rollout_budget_s, rollout_iterations_budget, avg_rollouts_per_turn, avg_move_ms, max_move_ms, timeouts_over_500ms`

2. **Match Results Log** (appended by `cli_mcts/run_battlesnake_cli.py`):
   ```text
   logs/cli_match_results_<YYYYMMDD>.csv
   ```
   Columns: `timestamp, snake_1_name, snake_1_url, snake_2_name, snake_2_url, winner, outcome, turns, snake_1_alive, snake_1_elimination, snake_1_final_length, snake_1_final_health, snake_1_avg_latency_ms, snake_2_alive, snake_2_elimination, snake_2_final_length, snake_2_final_health, snake_2_avg_latency_ms, duration_s`

---

## Expected Results

| $\epsilon$ (`ROLLOUT_EPSILON`) | Budget (`ROLLOUT_BUDGET_PER_CANDIDATE_SECONDS` / $N$) | Expected Win Rate vs. Baseline | Expected `avg_rollouts_per_turn` | Expected Signal Quality |
| :---: | :---: | :--- | :--- | :--- |
| `1.0` *(uniform baseline)* | `0.040` (`N=0`) | `50%` (reference) | Highest | Noisiest (walks into 1-tile dead ends) |
| `0.2` *(default)* | `0.040` (`N=0`) | Highest (`+4 to +10 pp`) | `~15–30%` fewer than `1.0` | Balanced guidance + exploration |
| `0.05` *(lower)* | `0.040` (`N=0`) | Strong (near `0.2`, slightly more greedy) | `~15–30%` fewer than `1.0` | Lowest variance; very deterministic |
| `0.2` *(default, lower budget)* | `0.020` (`N=0`) | Still beats `1.0` at `0.020s` | ~50% of `0.040s` | Holds quality better under tight time |
| `0.2` *(fixed $N=100$)* | `N=100` | Clearly higher than `1.0` at `N=100` | `~100` | Tests pure policy quality at equal $N$ |

---

## How to Collect & Fill Actual Results

1. Run at least `10–20` games per setting ($\epsilon \in \{0.05, 0.2, 1.0\}$ under wall-clock `0.040s`/`0.020s` or fixed `ROLLOUT_ITERATIONS_BUDGET=100`) against `cli_mcts/snake_cli_mcts.py` (swap ports `8080`/`8081` halfway through).
2. Open `logs/cli_match_results_<YYYYMMDD>.csv` to record **Wins**, **Losses**, **Draws**, and **Mean Turns**.
3. Open `logs/cli_epsilon_greedy_eps<eps>_<timestamp>.csv` to record **Avg Rollouts / Turn**, **Avg / Max Move (ms)**, and **Timeouts (`>500 ms`)**.

### Actual Results Form

- **Date**: `YYYY-MM-DD`
- **Match CSV File**: `logs/cli_match_results_________________.csv`
- **Agent CSV File(s)**: `________________________________________`
- **Opponent**: `[ ] snake_random.py` `[ ] cli_mcts/snake_cli_mcts.py` `[ ] Other: ________`
- **Games per Setting**: `____` (half on port `8080`, half on port `8081`)

| $\epsilon$ | Per-Branch Budget (s) / $N$ | Games | Wins | Losses | Draws | Win Rate (%) | $\Delta$pp vs. Baseline | Mean Turns | Avg Rollouts / Turn | Avg / Max Move (ms) | Timeouts (`>500 ms`) |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `1.0` | `0.040` / `0` | | | | | | `0.0` | | | / | |
| `0.2` | `0.040` / `0` | | | | | | | | | / | |
| `0.05` | `0.040` / `0` | | | | | | | | | / | |
| `0.2` | `0.020` / `0` | | | | | | | | | / | |
| `0.2` | `—` / `100` | | | | | | | | | / | |

### Notes
- **Throughput vs. accuracy trade-off ($\epsilon = 0.2$ vs. `1.0`)**: `Rollouts/turn changed from ___ to ___; win rate changed from ___% to ___%.`
- **Low-epsilon effect ($\epsilon = 0.05$ vs. `0.2`)**: `Win rate ___% vs. ___%; mean turns ___ vs. ___.`
- **Observations**: `________________________________________`
