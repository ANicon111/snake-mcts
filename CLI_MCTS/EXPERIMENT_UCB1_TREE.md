# Full UCB1 Tree Search with Exploration Constant ($C$) Sweep

- **Agent Script**: `cli_mcts/snake_cli_ucb1_tree.py` (minimal diff from `cli_mcts/snake_cli_mcts.py` — search for `# CHANGE [UCB1_TREE]`)
- **Baseline Script**: `cli_mcts/snake_cli_mcts.py`
- **Quick-Test Option**: `ucb1_tree` (alias: `ucb1`)
- **Environment**: `11×11` Battlesnake CLI (`standard` ruleset, full observability, `500 ms` HTTP deadline)

---

## Hypothesis & Minimal Change

- **What Changed**:
  1. Adds a lightweight `_UCB1TreeNode` class (`move`, `parent`, `visits`, `reward`, `children`).
  2. Replaces ONLY the flat 1-ply random rollout block in `select_move` with a multi-ply **UCB1 search tree**: recursive child selection via $\text{UCB1}(s, a) = \bar{Q}(s, a) + C \sqrt{\frac{\ln N(s)}{N(s, a)}}$, expansion of one unvisited legal child, a `ROLLOUT_HORIZON_STEPS`-step random playout from the leaf, and backpropagation of survival reward (`1.0` if alive else `0.0`).
  3. Logs per-game search depth, iterations, and latency to a timestamped CSV file on `/end`.
- **Inspect Exact Diff**:
  ```bash
  diff -u cli_mcts/snake_cli_mcts.py cli_mcts/snake_cli_ucb1_tree.py
  ```
- **Hypothesis**: Replacing flat 1-ply rollouts (which only average independent random walks from root branches) with a multi-ply UCB1 tree focuses simulation effort on forced tactical continuations and outperforms the flat-rollout baseline in tight corridors when $C$ is well tuned.
  - **`UCB1_EXPLORATION_C` ($C$, default `1.414`, float)**: Lowering $C$ (`1.414` → `0.5`) concentrates visits on the highest-scoring early heuristic branch, reaching deeper plies (`avg_max_tree_depth` rises) but risking over-exploitation and missed counter-intuitive escape paths. Raising $C$ (`1.414` → `2.0`) widens exploration across unpromising branches, lowering average tree depth under a fixed time budget.
  - **`TOTAL_MOVE_TIME_BUDGET_SECONDS` (default `0.25`, float)**: Lowering the move time budget from `0.25` to `0.15` cuts the number of completed tree iterations (`avg_iterations_per_turn`) by ~40–50% and lowers `avg_max_tree_depth`, making high-$C$ (`2.0`) configurations more sensitive to shallow sampling noise while guaranteeing safer latency margins under `500 ms`.
  - **`MAX_UCB1_ITERATIONS` (default `0`, integer)**: Setting `0` uses the full wall-clock budget `TOTAL_MOVE_TIME_BUDGET_SECONDS`; setting a positive integer (e.g., `250` or `500`) enforces deterministic iteration counts across hardware speeds at the cost of variable wall-clock latency.
  - **`ROLLOUT_HORIZON_STEPS` ($H$, default `10`, integer)**: Increasing $H$ (`10` → `14`) checks deeper end-of-horizon survival from each leaf, reducing `avg_iterations_per_turn` slightly due to longer playouts; decreasing $H$ (`10` → `6`) increases iteration throughput at the risk of missing deeper enclosures.

---

## Parameters & What to Change

Override via environment variables or edit the `DEFAULT_*` constants at the top of `cli_mcts/snake_cli_ucb1_tree.py`.

| Parameter | Env Variable | Default | Suggested Values |
| :--- | :--- | :--- | :--- |
| **Exploration Constant ($C$)** | `UCB1_EXPLORATION_C` | `1.414` | `0.5`, `1.414`, `2.0` |
| **Time Search Budget (s)** | `TOTAL_MOVE_TIME_BUDGET_SECONDS` | `0.25` | `0.15`, `0.25`, `0.35` (stay `< 0.50`s) |
| **Fixed UCB1 Iteration Cap** | `MAX_UCB1_ITERATIONS` | `0` (wall-clock) | `0` for time budget; e.g. `100`, `250`, `500` |
| **Rollout Horizon ($H$)** | `ROLLOUT_HORIZON_STEPS` | `10` | `10`, `12`, `14` |
| **Enable CSV Logging** | `LOG_TO_CSV` | `1` | `1` (on) or `0` (off) |
| **CSV Output Directory** | `LOG_DIR` | `logs` | Root `logs/` directory |

---

## How to Run

### Quick Test (single command)

```bash
# UCB1 Tree (C=1.414, port 8080) vs. Baseline CLI MCTS (port 8081)
UCB1_EXPLORATION_C=1.414 PRIMARY_TYPE=ucb1_tree OPPONENT_TYPE=mcts python3 cli_mcts/quick_test_cli.py

# UCB1 Tree (C=0.5, port 8080) vs. Random Baseline (port 8081)
UCB1_EXPLORATION_C=0.5 PRIMARY_TYPE=ucb1_tree OPPONENT_TYPE=random python3 cli_mcts/quick_test_cli.py

# Swap ports: Baseline CLI MCTS (8080) vs. UCB1 Tree (C=1.414, 8081)
UCB1_EXPLORATION_C=1.414 PRIMARY_TYPE=mcts OPPONENT_TYPE=ucb1_tree python3 cli_mcts/quick_test_cli.py
```

### Manual 3-Terminal Run (recommended for sweeping $C \in \{0.5, 1.414, 2.0\}$)

```bash
# Terminal 1 (change UCB1_EXPLORATION_C to 0.5, 1.414, or 2.0)
PORT=8080 UCB1_EXPLORATION_C=1.414 python3 cli_mcts/snake_cli_ucb1_tree.py

# Terminal 2 (opponent: cli_mcts/snake_cli_mcts.py or snake_random.py)
PORT=8081 python3 cli_mcts/snake_cli_mcts.py

# Terminal 3 (runs match + appends match row to logs/cli_match_results_<YYYYMMDD>.csv)
python3 cli_mcts/run_battlesnake_cli.py
```

### Automated 20-Game Sweep (with Halfway Port Swaps)

```bash
# Runs 20 games per C setting (10 on port 8080, 10 on port 8081) vs. Baseline CLI MCTS
python3 cli_mcts/run_cli_experiments.py --experiment ucb1_tree --opponent mcts --games 20
```

---

## CSV Log Output

1. **Per-Agent Telemetry** (appended on `/end`):
   ```text
   logs/cli_ucb1_tree_c<C>_<YYYYMMDD_HHMMSS>.csv
   ```
   Columns: `timestamp, game_id, turns, final_length, final_health, status, exploration_c, horizon_steps, time_budget_s, max_ucb1_iters, avg_iterations_per_turn, avg_max_tree_depth, avg_move_ms, max_move_ms, timeouts_over_500ms`

2. **Match Results Log** (appended by `cli_mcts/run_battlesnake_cli.py`):
   ```text
   logs/cli_match_results_<YYYYMMDD>.csv
   ```
   Columns: `timestamp, snake_1_name, snake_1_url, snake_2_name, snake_2_url, winner, outcome, turns, snake_1_alive, snake_1_elimination, snake_1_final_length, snake_1_final_health, snake_1_avg_latency_ms, snake_2_alive, snake_2_elimination, snake_2_final_length, snake_2_final_health, snake_2_avg_latency_ms, duration_s`

---

## Expected Results

| Configuration | `UCB1_EXPLORATION_C` ($C$) | `TOTAL_MOVE_TIME_BUDGET_SECONDS` | Expected Win Rate vs. Baseline | Expected Max Tree Depth | Expected Behavior |
| :--- | :---: | :---: | :--- | :--- | :--- |
| Baseline (`snake_cli_mcts.py`) | — | `0.25` | `50%` (reference) | `1` (flat 1-ply) | Uniformly evaluates top-3 branches |
| UCB1 Tree (`C=0.5`, lower) | `0.5` | `0.25` | Moderate (below `1.414`) | Highest | Over-exploits early favorite; misses side escapes |
| UCB1 Tree (`C=1.414`, default) *(expected best)* | `1.414` | `0.25` | Highest (`+5 to +12 pp`) | Balanced (`~4–7`) | Best tactical focus vs. branch coverage |
| UCB1 Tree (`C=1.414`, lower budget) | `1.414` | `0.15` | Slightly below `0.25s` | Lower (`~3–5`) | Fewer iterations (`~40%` less) with safer latency |
| UCB1 Tree (`C=2.0`) | `2.0` | `0.25` | Between `0.5` and `1.414` | Lowest UCB1 | Over-explores weak corridors; shallower depth |

---

## How to Collect & Fill Actual Results

1. Run at least `10–20` games per setting ($C \in \{0.5, 1.414, 2.0\}$ and optional `TOTAL_MOVE_TIME_BUDGET_SECONDS=0.15`) against `cli_mcts/snake_cli_mcts.py` (swap ports `8080`/`8081` halfway through).
2. Open `logs/cli_match_results_<YYYYMMDD>.csv` to record **Wins**, **Losses**, **Draws**, and **Mean Turns**.
3. Open `logs/cli_ucb1_tree_c<C>_<timestamp>.csv` to record **Avg Iters / Turn**, **Avg Max Tree Depth**, **Avg / Max Move (ms)**, and **Timeouts (`>500 ms`)**.

### Actual Results Form

- **Date**: `YYYY-MM-DD`
- **Match CSV File**: `logs/cli_match_results_________________.csv`
- **Agent CSV File(s)**: `________________________________________`
- **Opponent**: `[ ] snake_random.py` `[ ] cli_mcts/snake_cli_mcts.py` `[ ] Other: ________`
- **Games per Setting**: `____` (half on port `8080`, half on port `8081`)

| $C$ | Time Budget (s) | Games | Wins | Losses | Draws | Win Rate (%) | $\Delta$pp vs. Baseline | Mean Turns | Avg Iters / Turn | Avg Max Depth | Avg / Max Move (ms) | Timeouts (`>500 ms`) |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Baseline | `0.25` | | | | | | `0.0` | | — | `1.0` | / | |
| `0.5` | `0.25` | | | | | | | | | | / | |
| `1.414` | `0.25` | | | | | | | | | | / | |
| `1.414` | `0.15` | | | | | | | | | | / | |
| `2.0` | `0.25` | | | | | | | | | | / | |

### Notes
- **Best $C$ vs. Flat-Rollout Baseline**: `Win rate changed from ___% to ___% (___ pp, ___% relative).`
- **Depth vs. exploration effect ($C = 0.5 \to 2.0$)**: `Avg max tree depth shifted from ___ to ___.`
- **Observations**: `________________________________________`
