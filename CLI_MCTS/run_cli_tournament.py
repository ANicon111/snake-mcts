"""
Head-to-head Round-Robin tournament runner comparing all 6 models:
  1) Random Baseline (`snake_random.py`)
  2) Baseline MCTS (`snake_cli_mcts.py`)
  3) Search Budget Optimal (`N=100`, uncapped)
  4) UCB1 Tree Optimal (`C=1.414`, `0.25s`)
  5) Epsilon-Greedy Optimal (`eps=0.2`, fixed `N=100`)
  6) Combined MCTS (`UCB1 C=1.414` + `eps=0.2` + `N=100` uncapped + `0.25s`)

With 6 models in Round-Robin (5 opponents each), `--games-per-model 400` runs
80 games per pairing (40 with Snake A on :8080 and 40 swapped to :8081) across
all 15 pairings (1,200 total matches, 400 matches per model).

Examples:
    # Full 6-model Round-Robin: 400 games per model (80/pair, 40/40 port swap)
    python3 cli_mcts/run_cli_tournament.py

    # Parallel Round-Robin with 4 concurrent worker port pairs (8080..8087)
    python3 cli_mcts/run_cli_tournament.py --workers 4

    # Resume from matchup 5 in parallel using 4 workers
    python3 cli_mcts/run_cli_tournament.py --workers 4 --resume-matches logs/cli_tournament_rr_matches_YYYYMMDD_HHMMSS.csv

    # Skip straight to the 5th matchup (and run matchups 5..15) in parallel
    python3 cli_mcts/run_cli_tournament.py --workers 4 --start-pair 5

    # Run ONLY the 5th matchup (random vs combined) split across 4 parallel workers
    python3 cli_mcts/run_cli_tournament.py --workers 4 --only-pairs 5
"""

from __future__ import annotations

import argparse
import csv
import itertools
import json
import math
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

CLI_DIR = Path(__file__).parent.resolve()
ROOT_DIR = CLI_DIR.parent.resolve()
if str(CLI_DIR) not in sys.path:
    sys.path.insert(0, str(CLI_DIR))

from quick_test_cli import (  # noqa: E402
    OPPONENT_SNAKE_PORT,
    PRIMARY_SNAKE_PORT,
    resolve_snake_script_path,
    stop_snake_subprocesses,
    wait_until_snake_servers_are_ready,
)
from run_battlesnake_cli import (  # noqa: E402
    STANDARD_BOARD_HEIGHT,
    STANDARD_BOARD_WIDTH,
    _infer_elimination_cause,
    append_match_result_csv,
    disambiguate_snake_names,
    fetch_snake_display_name,
    parse_battlesnake_output_log,
    resolve_battlesnake_cli_executable_path,
)
from run_cli_experiments import (  # noqa: E402
    run_single_cli_game,
    start_configured_snake,
)


@dataclass(frozen=True)
class TournamentContestant:
    key: str
    display_label: str
    script_key: str
    env: Dict[str, str]
    is_baseline: bool = False
    is_random: bool = False
    is_combined: bool = False


OPTIMAL_CONTESTANTS: List[TournamentContestant] = [
    TournamentContestant(
        key="random",
        display_label="Random Baseline",
        script_key="random",
        env={},
        is_random=True,
    ),
    TournamentContestant(
        key="baseline",
        display_label="Baseline MCTS (1-ply uniform)",
        script_key="mcts",
        env={},
        is_baseline=True,
    ),
    TournamentContestant(
        key="search_budget",
        display_label="Search Budget Optimal (N=100, uncapped)",
        script_key="search_budget",
        env={
            "ROLLOUT_ITERATIONS_BUDGET": "100",
            "ENFORCE_TIME_BUDGET": "0",
        },
    ),
    TournamentContestant(
        key="ucb1_tree",
        display_label="UCB1 Tree Optimal (C=1.414, 0.25s)",
        script_key="ucb1_tree",
        env={
            "UCB1_EXPLORATION_C": "1.414",
            "TOTAL_MOVE_TIME_BUDGET_SECONDS": "0.25",
            "MAX_UCB1_ITERATIONS": "0",
        },
    ),
    TournamentContestant(
        key="epsilon_greedy",
        display_label="Epsilon-Greedy Optimal (eps=0.2, N=100 uncapped)",
        script_key="epsilon_greedy",
        env={
            "ROLLOUT_EPSILON": "0.2",
            "ROLLOUT_ITERATIONS_BUDGET": "100",
            "ENFORCE_TIME_BUDGET": "0",
        },
    ),
    TournamentContestant(
        key="combined",
        display_label="Combined MCTS (UCB1 C=1.414 + eps=0.2 + N=100 uncapped + 0.25s)",
        script_key="combined",
        env={
            "UCB1_EXPLORATION_C": "1.414",
            "ROLLOUT_EPSILON": "0.2",
            "ROLLOUT_GUIDED_FLOOD_FILL_CAP": "25",
            "TOTAL_MOVE_TIME_BUDGET_SECONDS": "0.25",
            "MAX_UCB1_ITERATIONS": "100",
            "ENFORCE_TIME_BUDGET": "0",
        },
        is_combined=True,
    ),
]


def two_sided_binomial_p_value(wins: int, losses: int) -> float:
    """Exact two-sided binomial sign-test p-value (p=0.5) ignoring draws."""
    n = wins + losses
    if n == 0:
        return 1.0
    k = min(wins, losses)
    tail = sum(math.comb(n, i) for i in range(0, k + 1)) / (2 ** n)
    return min(1.0, 2.0 * tail)


def compute_elo_ratings(
    contestant_keys: List[str],
    pair_results: List[Tuple[str, str, int, int, int]],
    iterations: int = 200,
) -> Dict[str, float]:
    """
    Compute maximum-likelihood Bradley-Terry / Elo ratings centered at 1500
    from pairwise (key_a, key_b, wins_a, wins_b, draws) tuples.
    """
    ratings = {k: 1500.0 for k in contestant_keys}
    if not pair_results:
        return ratings

    for _ in range(iterations):
        deltas = {k: 0.0 for k in contestant_keys}
        for ka, kb, wa, wb, d in pair_results:
            total = wa + wb + d
            if total == 0:
                continue
            score_a = wa + 0.5 * d
            expected_a = total / (1.0 + 10.0 ** ((ratings[kb] - ratings[ka]) / 400.0))
            step = (score_a - expected_a) * 4.0
            deltas[ka] += step
            deltas[kb] -= step
        for k in contestant_keys:
            ratings[k] += deltas[k]
        mean_r = sum(ratings.values()) / len(ratings)
        for k in contestant_keys:
            ratings[k] += 1500.0 - mean_r
    return ratings


def write_csv(csv_path: Path, headers: List[str], rows: List[List[object]]) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        writer.writerows(rows)


def _display_name_to_contestant_key(name: str) -> Optional[str]:
    lowered = name.lower()
    if "simple random" in lowered:
        return "random"
    if "mcts baseline" in lowered:
        return "baseline"
    if "search budget" in lowered:
        return "search_budget"
    if "ucb1 tree" in lowered:
        return "ucb1_tree"
    if "epsilon-greedy" in lowered:
        return "epsilon_greedy"
    if "combined mcts" in lowered:
        return "combined"
    return None


def _load_existing_rr_matches(
    matches_csv: Path,
) -> Dict[frozenset, List[Dict[str, str]]]:
    grouped: Dict[frozenset, List[Dict[str, str]]] = {}
    if not matches_csv.exists():
        raise FileNotFoundError(f"Resume matches CSV not found: {matches_csv}")
    with matches_csv.open("r", newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            k1 = _display_name_to_contestant_key(row.get("snake_1_name", ""))
            k2 = _display_name_to_contestant_key(row.get("snake_2_name", ""))
            if k1 and k2 and k1 != k2:
                grouped.setdefault(frozenset({k1, k2}), []).append(row)
    return grouped


def run_round_robin_tournament(
    contestants: List[TournamentContestant],
    games_per_pair: int,
    log_dir: Path,
    verbose: bool,
    start_pair: int = 1,
    end_pair: Optional[int] = None,
    only_pairs: Optional[List[int]] = None,
    resume_matches_csv: Optional[Path] = None,
    workers: int = 1,
    base_port: int = PRIMARY_SNAKE_PORT,
) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    if workers < 1:
        raise ValueError("--workers must be >= 1.")

    battlesnake_exe = resolve_battlesnake_cli_executable_path()
    session_ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    matches_csv = (
        resume_matches_csv
        if resume_matches_csv is not None
        else log_dir / f"cli_tournament_rr_matches_{session_ts}.csv"
    )
    h2h_csv = log_dir / f"cli_tournament_rr_h2h_{session_ts}.csv"
    standings_csv = log_dir / f"cli_tournament_rr_standings_{session_ts}.csv"

    existing_by_pair = (
        _load_existing_rr_matches(matches_csv) if resume_matches_csv is not None else {}
    )

    first_half = games_per_pair - (games_per_pair // 2)
    second_half = games_per_pair // 2
    pairs = list(itertools.combinations(contestants, 2))
    selected_pair_indices = set(
        only_pairs
        if only_pairs
        else range(
            max(1, start_pair),
            min(len(pairs), end_pair if end_pair is not None else len(pairs)) + 1,
        )
    )
    total_selected_games = len(selected_pair_indices) * games_per_pair

    port_end = base_port + (2 * workers) - 1
    print(
        f"\n=== 1v1 Double Round-Robin Tournament ({len(contestants)} snakes, "
        f"{len(selected_pair_indices)}/{len(pairs)} pairings × {games_per_pair} games = {total_selected_games} target games) ==="
    )
    print(
        f"Port swap per pairing: {first_half} games primary-first, {second_half} swapped | "
        f"workers={workers} (ports {base_port}..{port_end})"
    )
    cpu_count = os.cpu_count() or 4
    if workers > max(1, cpu_count // 2):
        print(
            f"  Note: running {workers} workers ({2 * workers} snakes) on {cpu_count} logical CPUs; "
            f"if move latency spikes, try --workers {max(1, cpu_count // 2)}."
        )
    print(f"Match CSV: {matches_csv}")
    if resume_matches_csv is not None:
        loaded_count = sum(len(v) for v in existing_by_pair.values())
        print(f"Resuming from {loaded_count} existing match rows in {matches_csv}")

    overall: Dict[str, Dict[str, Any]] = {
        c.key: {
            "contestant": c,
            "games": 0,
            "wins": 0,
            "losses": 0,
            "draws": 0,
            "turns": [],
            "lengths": [],
            "latencies": [],
            "win_pct_vs_baseline": None,
            "win_pct_vs_random": None,
        }
        for c in contestants
    }

    pair_accum: Dict[int, Dict[str, Any]] = {}
    halves_todo: List[Tuple[int, TournamentContestant, TournamentContestant, bool, int]] = []

    for pair_idx, (a, b) in enumerate(pairs, start=1):
        prior_rows = existing_by_pair.get(frozenset({a.key, b.key}), [])
        should_run_pair = pair_idx in selected_pair_indices

        if not should_run_pair and not prior_rows:
            print(f"[{pair_idx}/{len(pairs)}] {a.key} vs {b.key} -> skipped")
            continue

        acc: Dict[str, Any] = {
            "a": a,
            "b": b,
            "a_wins": 0,
            "b_wins": 0,
            "draws": 0,
            "a8080_w": 0,
            "a8080_n": 0,
            "a8081_w": 0,
            "a8081_n": 0,
            "turns": [],
            "a_lats": [],
            "b_lats": [],
            "games_done": 0,
        }
        pair_accum[pair_idx] = acc

        for row in prior_rows:
            k1 = _display_name_to_contestant_key(row.get("snake_1_name", ""))
            a_is_s1 = k1 == a.key
            turns_val = int(row.get("turns", 0) or 0)
            len_a = int(row.get("snake_1_final_length" if a_is_s1 else "snake_2_final_length", 0) or 0)
            len_b = int(row.get("snake_2_final_length" if a_is_s1 else "snake_1_final_length", 0) or 0)
            lat_a = float(row.get("snake_1_avg_latency_ms" if a_is_s1 else "snake_2_avg_latency_ms", 0) or 0.0)
            lat_b = float(row.get("snake_2_avg_latency_ms" if a_is_s1 else "snake_1_avg_latency_ms", 0) or 0.0)
            outcome = row.get("outcome", "")

            acc["games_done"] += 1
            acc["turns"].append(turns_val)
            acc["a_lats"].append(lat_a)
            acc["b_lats"].append(lat_b)
            overall[a.key]["games"] += 1
            overall[b.key]["games"] += 1
            overall[a.key]["turns"].append(turns_val)
            overall[b.key]["turns"].append(turns_val)
            overall[a.key]["lengths"].append(len_a)
            overall[b.key]["lengths"].append(len_b)
            overall[a.key]["latencies"].append(lat_a)
            overall[b.key]["latencies"].append(lat_b)

            if outcome == "draw":
                acc["draws"] += 1
                overall[a.key]["draws"] += 1
                overall[b.key]["draws"] += 1
                a_won = False
            elif (a_is_s1 and outcome == "win_snake_1") or (not a_is_s1 and outcome == "win_snake_2"):
                acc["a_wins"] += 1
                overall[a.key]["wins"] += 1
                overall[b.key]["losses"] += 1
                a_won = True
            else:
                acc["b_wins"] += 1
                overall[b.key]["wins"] += 1
                overall[a.key]["losses"] += 1
                a_won = False

            if a_is_s1:
                acc["a8080_n"] += 1
                if a_won:
                    acc["a8080_w"] += 1
            else:
                acc["a8081_n"] += 1
                if a_won:
                    acc["a8081_w"] += 1

        rem_first = max(0, first_half - acc["a8080_n"]) if should_run_pair else 0
        rem_second = max(0, second_half - acc["a8081_n"]) if should_run_pair else 0

        if rem_first == 0 and rem_second == 0:
            print(
                f"[{pair_idx}/{len(pairs)}] {a.key} vs {b.key} "
                f"(loaded {len(prior_rows)} completed games from resume CSV)"
            )
        else:
            print(
                f"[{pair_idx}/{len(pairs)}] {a.key} vs {b.key} "
                f"(queued {rem_first} A-first + {rem_second} B-first)"
            )

        if rem_first > 0:
            halves_todo.append((pair_idx, a, b, True, rem_first))
        if rem_second > 0:
            halves_todo.append((pair_idx, a, b, False, rem_second))

    # Split halves into smaller chunks when fewer halves exist than workers so all workers stay busy
    chunk_tasks: List[Tuple[int, TournamentContestant, TournamentContestant, bool, int]] = []
    if halves_todo:
        if workers > 1 and len(halves_todo) < workers * 2:
            target_splits = max(1, math.ceil((workers * 2) / len(halves_todo)))
        else:
            target_splits = 1
        for pair_idx, a, b, a_is_s1, count in halves_todo:
            splits = min(count, target_splits)
            base_c, rem_c = divmod(count, splits)
            for s_idx in range(splits):
                chunk_n = base_c + (1 if s_idx < rem_c else 0)
                if chunk_n > 0:
                    chunk_tasks.append((pair_idx, a, b, a_is_s1, chunk_n))

    port_pool: "queue.Queue[Tuple[int, int]]" = queue.Queue()
    for w_idx in range(workers):
        port_pool.put((base_port + 2 * w_idx, base_port + 2 * w_idx + 1))

    state_lock = threading.Lock()

    def _run_chunk(task: Tuple[int, TournamentContestant, TournamentContestant, bool, int]) -> None:
        pair_idx, a, b, a_is_s1, chunk_count = task
        p1, p2 = port_pool.get()
        port_a, port_b = (p1, p2) if a_is_s1 else (p2, p1)
        script_a = resolve_snake_script_path(CLI_DIR, a.script_key)
        script_b = resolve_snake_script_path(CLI_DIR, b.script_key)
        env_a = {**a.env, "LOG_TO_CSV": "0", "LOG_DIR": str(log_dir)}
        env_b = {**b.env, "LOG_TO_CSV": "0", "LOG_DIR": str(log_dir)}
        local_session = requests.Session()
        procs: List[subprocess.Popen] = []

        try:
            procs.append(start_configured_snake(script_a, port_a, env_a))
            procs.append(start_configured_snake(script_b, port_b, env_b))
            wait_until_snake_servers_are_ready(procs, [port_a, port_b])

            urls = [f"http://localhost:{p1}", f"http://localhost:{p2}"]
            raw_names = [
                fetch_snake_display_name(local_session, url, idx)
                for idx, url in enumerate(urls)
            ]
            snake_names = disambiguate_snake_names(raw_names, urls)

            for _ in range(chunk_count):
                parsed, duration_s = run_single_cli_game(
                    battlesnake_exe, urls, snake_names, verbose=verbose
                )
                s1 = parsed["snake_1"]
                s2 = parsed["snake_2"]
                outcome = parsed["outcome"]
                stats_a = s1 if a_is_s1 else s2
                stats_b = s2 if a_is_s1 else s1
                turns_val = int(parsed["turns"])

                with state_lock:
                    append_match_result_csv(
                        matches_csv,
                        [
                            datetime.now().isoformat(timespec="seconds"),
                            snake_names[0],
                            urls[0],
                            snake_names[1],
                            urls[1],
                            parsed["winner"],
                            outcome,
                            parsed["turns"],
                            s1["alive"],
                            s1["elimination"],
                            s1["length"],
                            s1["health"],
                            s1["avg_latency_ms"],
                            s2["alive"],
                            s2["elimination"],
                            s2["length"],
                            s2["health"],
                            s2["avg_latency_ms"],
                            round(duration_s, 3),
                        ],
                    )

                    acc = pair_accum[pair_idx]
                    acc["games_done"] += 1
                    acc["turns"].append(turns_val)
                    acc["a_lats"].append(float(stats_a["avg_latency_ms"]))
                    acc["b_lats"].append(float(stats_b["avg_latency_ms"]))

                    overall[a.key]["games"] += 1
                    overall[b.key]["games"] += 1
                    overall[a.key]["turns"].append(turns_val)
                    overall[b.key]["turns"].append(turns_val)
                    overall[a.key]["lengths"].append(int(stats_a["length"]))
                    overall[b.key]["lengths"].append(int(stats_b["length"]))
                    overall[a.key]["latencies"].append(float(stats_a["avg_latency_ms"]))
                    overall[b.key]["latencies"].append(float(stats_b["avg_latency_ms"]))

                    if outcome == "draw":
                        acc["draws"] += 1
                        overall[a.key]["draws"] += 1
                        overall[b.key]["draws"] += 1
                        a_won = False
                    elif (a_is_s1 and outcome == "win_snake_1") or (
                        not a_is_s1 and outcome == "win_snake_2"
                    ):
                        acc["a_wins"] += 1
                        overall[a.key]["wins"] += 1
                        overall[b.key]["losses"] += 1
                        a_won = True
                    else:
                        acc["b_wins"] += 1
                        overall[b.key]["wins"] += 1
                        overall[a.key]["losses"] += 1
                        a_won = False

                    if a_is_s1:
                        acc["a8080_n"] += 1
                        if a_won:
                            acc["a8080_w"] += 1
                    else:
                        acc["a8081_n"] += 1
                        if a_won:
                            acc["a8081_w"] += 1

                    g_done = acc["games_done"]
                    res_label = "DRAW" if outcome == "draw" else (a.key if a_won else b.key)
                    print(
                        f"  [pair {pair_idx:02d}/{len(pairs):02d} | {g_done:02d}/{games_per_pair:02d} | :{p1}/{p2}] "
                        f"{a.key}@:{port_a} vs {b.key}@:{port_b} -> {res_label} ({turns_val}t)"
                    )
        finally:
            local_session.close()
            stop_snake_subprocesses(procs)
            time.sleep(0.3)
            port_pool.put((p1, p2))

    if chunk_tasks:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [executor.submit(_run_chunk, t) for t in chunk_tasks]
            for fut in futures:
                fut.result()

    pair_summaries: List[Dict[str, Any]] = []
    elo_input: List[Tuple[str, str, int, int, int]] = []

    print("\n=== Completed Pair Results ===")
    for pair_idx in sorted(pair_accum.keys()):
        acc = pair_accum[pair_idx]
        a = acc["a"]
        b = acc["b"]
        a_wins = acc["a_wins"]
        b_wins = acc["b_wins"]
        draws = acc["draws"]
        games_played = a_wins + b_wins + draws
        if games_played == 0:
            continue

        if a.is_baseline:
            overall[b.key]["win_pct_vs_baseline"] = round((b_wins / games_played) * 100.0, 2)
        elif b.is_baseline:
            overall[a.key]["win_pct_vs_baseline"] = round((a_wins / games_played) * 100.0, 2)

        if a.is_random:
            overall[b.key]["win_pct_vs_random"] = round((b_wins / games_played) * 100.0, 2)
        elif b.is_random:
            overall[a.key]["win_pct_vs_random"] = round((a_wins / games_played) * 100.0, 2)

        p_val = two_sided_binomial_p_value(a_wins, b_wins)
        a_win_pct = round((a_wins / games_played) * 100.0, 2)
        b_win_pct = round((b_wins / games_played) * 100.0, 2)
        print(
            f"  [{pair_idx:02d}] {a.key} vs {b.key}: {a_wins}W-{b_wins}L-{draws}D "
            f"({a_win_pct:.1f}%) | p={p_val:.4f}"
        )
        elo_input.append((a.key, b.key, a_wins, b_wins, draws))
        pair_summaries.append(
            {
                "snake_a": a.key,
                "snake_b": b.key,
                "games": games_played,
                "a_wins": a_wins,
                "b_wins": b_wins,
                "draws": draws,
                "a_win_pct": a_win_pct,
                "b_win_pct": b_win_pct,
                "a_8080_win_pct": round((acc["a8080_w"] / acc["a8080_n"]) * 100.0, 1) if acc["a8080_n"] else 0.0,
                "a_8081_win_pct": round((acc["a8081_w"] / acc["a8081_n"]) * 100.0, 1) if acc["a8081_n"] else 0.0,
                "mean_turns": round(sum(acc["turns"]) / len(acc["turns"]), 2) if acc["turns"] else 0.0,
                "a_avg_ms": round(sum(acc["a_lats"]) / len(acc["a_lats"]), 2) if acc["a_lats"] else 0.0,
                "b_avg_ms": round(sum(acc["b_lats"]) / len(acc["b_lats"]), 2) if acc["b_lats"] else 0.0,
                "p_value": round(p_val, 4),
            }
        )

    elos = compute_elo_ratings([c.key for c in contestants], elo_input)
    for key, rec in overall.items():
        rec["elo"] = round(elos[key], 1)
        g = rec["games"]
        rec["win_pct"] = round((rec["wins"] / g) * 100.0, 2) if g else 0.0
        rec["score_pct"] = round(((rec["wins"] + 0.5 * rec["draws"]) / g) * 100.0, 2) if g else 0.0
        rec["mean_turns"] = round(sum(rec["turns"]) / len(rec["turns"]), 2) if rec["turns"] else 0.0
        rec["mean_length"] = round(sum(rec["lengths"]) / len(rec["lengths"]), 2) if rec["lengths"] else 0.0
        rec["mean_ms"] = round(sum(rec["latencies"]) / len(rec["latencies"]), 2) if rec["latencies"] else 0.0

    # Write H2H CSV
    write_csv(
        h2h_csv,
        [
            "snake_a",
            "snake_b",
            "games",
            "a_wins",
            "b_wins",
            "draws",
            "a_win_pct",
            "b_win_pct",
            "a_port_8080_win_pct",
            "a_port_8081_win_pct",
            "mean_turns",
            "a_avg_ms",
            "b_avg_ms",
            "binomial_p_value",
        ],
        [
            [
                p["snake_a"],
                p["snake_b"],
                p["games"],
                p["a_wins"],
                p["b_wins"],
                p["draws"],
                p["a_win_pct"],
                p["b_win_pct"],
                p["a_8080_win_pct"],
                p["a_8081_win_pct"],
                p["mean_turns"],
                p["a_avg_ms"],
                p["b_avg_ms"],
                p["p_value"],
            ]
            for p in pair_summaries
        ],
    )

    ranked = sorted(
        overall.values(),
        key=lambda r: (r["score_pct"], r["wins"], r["elo"]),
        reverse=True,
    )
    write_csv(
        standings_csv,
        [
            "rank",
            "key",
            "label",
            "games",
            "wins",
            "losses",
            "draws",
            "win_pct",
            "score_pct",
            "elo",
            "win_pct_vs_baseline",
            "win_pct_vs_random",
            "mean_turns",
            "mean_final_length",
            "mean_avg_latency_ms",
        ],
        [
            [
                idx,
                r["contestant"].key,
                r["contestant"].display_label,
                r["games"],
                r["wins"],
                r["losses"],
                r["draws"],
                r["win_pct"],
                r["score_pct"],
                r["elo"],
                r["win_pct_vs_baseline"] if r["win_pct_vs_baseline"] is not None else "",
                r["win_pct_vs_random"] if r["win_pct_vs_random"] is not None else "",
                r["mean_turns"],
                r["mean_length"],
                r["mean_ms"],
            ]
            for idx, r in enumerate(ranked, start=1)
        ],
    )

    print("\n=== Round-Robin Leaderboard (Most Worthwhile Changes) ===")
    print(
        f"{'Rank':<5} {'Snake':<16} {'Games':>5} {'W-L-D':<13} {'Win%':>7} {'Score%':>7} "
        f"{'Elo':>7} {'vs Base':>8} {'vs Rand':>8} {'Avg ms':>8}"
    )
    for idx, r in enumerate(ranked, start=1):
        wld = f"{r['wins']}-{r['losses']}-{r['draws']}"
        vs_b = f"{r['win_pct_vs_baseline']:5.1f}%" if r["win_pct_vs_baseline"] is not None else "  anchor"
        vs_r = f"{r['win_pct_vs_random']:5.1f}%" if r["win_pct_vs_random"] is not None else "  anchor"
        print(
            f"{idx:<5} {r['contestant'].key:<16} {r['games']:>5} {wld:<13} {r['win_pct']:>6.1f}% "
            f"{r['score_pct']:>6.1f}% {r['elo']:>7.1f} {vs_b:>8} {vs_r:>8} {r['mean_ms']:>8.2f}"
        )

    print("\n=== Combined vs. Individual Optimal Snakes (Direct Head-to-Head) ===")
    for p in pair_summaries:
        if "combined" not in (p["snake_a"], p["snake_b"]):
            continue
        if p["snake_a"] == "combined":
            opp = p["snake_b"]
            cw, ow, c_pct, o_pct = p["a_wins"], p["b_wins"], p["a_win_pct"], p["b_win_pct"]
        else:
            opp = p["snake_a"]
            cw, ow, c_pct, o_pct = p["b_wins"], p["a_wins"], p["b_win_pct"], p["a_win_pct"]
        verdict = "BETTER" if cw > ow else ("WORSE" if cw < ow else "TIED")
        print(
            f"  combined vs {opp:<16}: {cw:02d}W-{ow:02d}L-{p['draws']:02d}D "
            f"({c_pct:5.1f}% vs {o_pct:5.1f}%) | p={p['p_value']:.4f} -> {verdict}"
        )

    print(f"\nRound-Robin Standings CSV -> {standings_csv}")
    print(f"Round-Robin H2H CSV       -> {h2h_csv}")
    print(f"Round-Robin Matches CSV   -> {matches_csv}")
    return overall, pair_summaries


def parse_ffa_output_log(
    output_path: Path, snake_names: List[str]
) -> Dict[str, Any]:
    """Parse multi-snake NDJSON output produced by `battlesnake play -o`."""
    if len(snake_names) == 2:
        return parse_battlesnake_output_log(output_path, snake_names)

    frames: List[Dict[str, Any]] = []
    summary: Optional[Dict[str, Any]] = None
    if output_path.exists():
        for raw_line in output_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            if "board" in obj and "turn" in obj:
                frames.append(obj)
            elif "isDraw" in obj or "winnerName" in obj or "snakes" in obj:
                summary = obj

    turns = max((int(f.get("turn", 0) or 0) for f in frames), default=0)
    winner_name = "unknown"
    is_draw = False
    if summary and ("isDraw" in summary or "winnerName" in summary):
        is_draw = bool(summary.get("isDraw", False))
        winner_name = "draw" if is_draw else (str(summary.get("winnerName", "") or "").strip() or "unknown")

    per_snake: Dict[str, Dict[str, Any]] = {}
    last_frame = frames[-1] if frames else {}

    for name in snake_names:
        latencies: List[float] = []
        last_rec: Optional[Dict[str, Any]] = None
        last_you: Optional[Dict[str, Any]] = None
        elim_turn: Optional[int] = None
        prev_alive = True

        for frame in frames:
            t_num = int(frame.get("turn", 0) or 0)
            snakes_in_frame = (frame.get("board") or {}).get("snakes") or []
            found = next((s for s in snakes_in_frame if s.get("name") == name), None)
            if found is not None:
                last_rec = found
                if t_num > 0 and found.get("latency") not in (None, ""):
                    try:
                        latencies.append(float(str(found["latency"]).rstrip("ms")))
                    except ValueError:
                        pass
            elif prev_alive and t_num > 0:
                elim_turn = t_num
                prev_alive = False
            you_obj = frame.get("you")
            if isinstance(you_obj, dict) and you_obj.get("name") == name:
                last_you = you_obj

        final_rec = last_you if last_you is not None else last_rec
        alive = (not is_draw) and (winner_name == name)
        if alive:
            cause = "alive"
        elif final_rec is not None and frames:
            cause = _infer_elimination_cause(final_rec, last_frame, name)
        else:
            cause = "eliminated"

        per_snake[name] = {
            "alive": alive,
            "elimination": cause,
            "survival_turns": turns if alive else (elim_turn if elim_turn is not None else turns),
            "length": int((final_rec or {}).get("length", 0) or 0),
            "avg_latency_ms": round(sum(latencies) / len(latencies), 3) if latencies else 0.0,
        }

    return {
        "turns": turns,
        "winner": winner_name,
        "is_draw": is_draw,
        "per_snake": per_snake,
    }


def run_ffa_arena(
    contestants: List[TournamentContestant],
    num_games: int,
    log_dir: Path,
    verbose: bool,
    base_port: int = 8080,
) -> None:
    battlesnake_exe = resolve_battlesnake_cli_executable_path()
    session_ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    ffa_matches_csv = log_dir / f"cli_tournament_ffa_matches_{session_ts}.csv"
    ffa_standings_csv = log_dir / f"cli_tournament_ffa_standings_{session_ts}.csv"

    n_snakes = len(contestants)
    ports = [base_port + i for i in range(n_snakes)]
    http_session = requests.Session()
    procs: List[subprocess.Popen] = []

    print(
        f"\n=== {n_snakes}-Snake Free-For-All Arena ({num_games} games, ports {ports[0]}..{ports[-1]}) ==="
    )

    stats: Dict[str, Dict[str, Any]] = {
        c.key: {
            "contestant": c,
            "games": 0,
            "wins": 0,
            "draws": 0,
            "survival_turns": [],
            "lengths": [],
            "latencies": [],
        }
        for c in contestants
    }

    try:
        for c, port in zip(contestants, ports):
            script = resolve_snake_script_path(CLI_DIR, c.script_key)
            env = {**c.env, "LOG_TO_CSV": "0", "LOG_DIR": str(log_dir)}
            procs.append(start_configured_snake(script, port, env))
        wait_until_snake_servers_are_ready(procs, ports)

        urls = [f"http://localhost:{p}" for p in ports]
        raw_names = [
            fetch_snake_display_name(http_session, url, idx)
            for idx, url in enumerate(urls)
        ]
        snake_names = disambiguate_snake_names(raw_names, urls)
        name_to_key = {name: c.key for name, c in zip(snake_names, contestants)}

        match_rows: List[List[object]] = []
        for g_idx in range(num_games):
            # Rotate spawn registration order so every snake gets equal slot positions
            shift = g_idx % n_snakes
            order = list(range(shift, n_snakes)) + list(range(0, shift))
            cmd = [
                battlesnake_exe,
                "play",
                "-W",
                str(STANDARD_BOARD_WIDTH),
                "-H",
                str(STANDARD_BOARD_HEIGHT),
            ]
            with tempfile.NamedTemporaryFile(
                prefix="battlesnake_ffa_", suffix=".json", delete=False
            ) as tmp:
                tmp_path = Path(tmp.name)

            try:
                cmd.extend(["-o", str(tmp_path)])
                for slot in order:
                    cmd.extend(["--name", snake_names[slot], "--url", urls[slot]])
                if verbose:
                    cmd.append("-v")
                    subprocess.run(cmd, check=False, cwd=str(ROOT_DIR))
                else:
                    subprocess.run(
                        cmd,
                        check=False,
                        cwd=str(ROOT_DIR),
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                parsed = parse_ffa_output_log(tmp_path, snake_names)
            finally:
                if tmp_path.exists():
                    tmp_path.unlink()

            winner_name = parsed["winner"]
            winner_key = "draw" if parsed["is_draw"] else name_to_key.get(winner_name, winner_name)
            turns = int(parsed["turns"])

            for name, c in zip(snake_names, contestants):
                ps = parsed["per_snake"][name]
                stats[c.key]["games"] += 1
                if parsed["is_draw"]:
                    stats[c.key]["draws"] += 1
                elif winner_key == c.key:
                    stats[c.key]["wins"] += 1
                stats[c.key]["survival_turns"].append(ps["survival_turns"])
                stats[c.key]["lengths"].append(ps["length"])
                stats[c.key]["latencies"].append(ps["avg_latency_ms"])

            match_rows.append(
                [
                    datetime.now().isoformat(timespec="seconds"),
                    g_idx + 1,
                    turns,
                    winner_key,
                    int(parsed["is_draw"]),
                    ",".join(contestants[i].key for i in order),
                    *[parsed["per_snake"][n]["survival_turns"] for n in snake_names],
                    *[parsed["per_snake"][n]["avg_latency_ms"] for n in snake_names],
                ]
            )
            print(f"  [{g_idx + 1:02d}/{num_games:02d}] winner={winner_key} turns={turns}")

        write_csv(
            ffa_matches_csv,
            [
                "timestamp",
                "game",
                "turns",
                "winner",
                "is_draw",
                "spawn_order",
                *[f"{c.key}_survival_turns" for c in contestants],
                *[f"{c.key}_avg_ms" for c in contestants],
            ],
            match_rows,
        )
    finally:
        stop_snake_subprocesses(procs)

    ffa_ranked = sorted(
        stats.values(),
        key=lambda r: (
            r["wins"] / max(1, r["games"]),
            sum(r["survival_turns"]) / max(1, len(r["survival_turns"])),
        ),
        reverse=True,
    )
    write_csv(
        ffa_standings_csv,
        [
            "rank",
            "key",
            "label",
            "games",
            "wins",
            "draws",
            "win_pct",
            "mean_survival_turns",
            "mean_final_length",
            "mean_avg_latency_ms",
        ],
        [
            [
                idx,
                r["contestant"].key,
                r["contestant"].display_label,
                r["games"],
                r["wins"],
                r["draws"],
                round((r["wins"] / max(1, r["games"])) * 100.0, 2),
                round(sum(r["survival_turns"]) / max(1, len(r["survival_turns"])), 2),
                round(sum(r["lengths"]) / max(1, len(r["lengths"])), 2),
                round(sum(r["latencies"]) / max(1, len(r["latencies"])), 2),
            ]
            for idx, r in enumerate(ffa_ranked, start=1)
        ],
    )

    print(f"\n=== {n_snakes}-Snake Free-For-All Leaderboard ===")
    print(f"{'Rank':<5} {'Snake':<16} {'Wins':>5} {'Draws':>5} {'Win%':>7} {'Surv Turns':>11} {'Avg ms':>8}")
    for idx, r in enumerate(ffa_ranked, start=1):
        g = max(1, r["games"])
        win_p = (r["wins"] / g) * 100.0
        surv = sum(r["survival_turns"]) / len(r["survival_turns"])
        lat = sum(r["latencies"]) / len(r["latencies"])
        print(f"{idx:<5} {r['contestant'].key:<16} {r['wins']:>5} {r['draws']:>5} {win_p:>6.1f}% {surv:>11.1f} {lat:>8.2f}")

    print(f"\nFFA Standings CSV -> {ffa_standings_csv}")
    print(f"FFA Matches CSV   -> {ffa_matches_csv}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run a 6-model Round-Robin tournament (400 games/model by default) across Random, Baseline MCTS, optimal variants, and Combined MCTS."
    )
    parser.add_argument(
        "--mode",
        choices=("round_robin", "ffa", "both"),
        default="round_robin",
        help="Tournament format: 1v1 double round-robin, multi-snake FFA, or both (default: round_robin).",
    )
    parser.add_argument(
        "--games-per-model",
        type=int,
        default=400,
        help="Total Round-Robin games each model plays across all opponents (default: 400 -> 80/pair across 6 models).",
    )
    parser.add_argument(
        "--games",
        type=int,
        default=None,
        help="Explicit games per pairing override in Round-Robin mode (overrides --games-per-model).",
    )
    parser.add_argument(
        "--ffa-games",
        type=int,
        default=30,
        help="Total simultaneous multi-snake games when --mode is ffa or both (default: 30).",
    )
    parser.add_argument(
        "--no-baseline",
        action="store_true",
        help="Exclude the baseline MCTS control snake.",
    )
    parser.add_argument(
        "--no-random",
        action="store_true",
        help="Exclude the random baseline snake.",
    )
    parser.add_argument(
        "--log-dir",
        type=Path,
        default=ROOT_DIR / "logs",
        help="Directory for tournament CSV outputs (default: root logs/).",
    )
    parser.add_argument(
        "--start-pair",
        type=int,
        default=1,
        help="1-indexed Round-Robin matchup to start at (e.g. --start-pair 5 skips matchups 1..4).",
    )
    parser.add_argument(
        "--end-pair",
        type=int,
        default=None,
        help="Optional 1-indexed last Round-Robin matchup to run.",
    )
    parser.add_argument(
        "--only-pairs",
        type=str,
        default="",
        help="Comma-separated 1-indexed matchup numbers to run exclusively (e.g. '5' or '5,6').",
    )
    parser.add_argument(
        "--resume-matches",
        type=Path,
        default=None,
        help="Existing Round-Robin matches CSV to load prior matchups from and append remaining games into.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Number of concurrent 1v1 matchup workers in Round-Robin mode (each uses 2 dedicated ports, e.g. --workers 4).",
    )
    parser.add_argument(
        "--base-port",
        type=int,
        default=PRIMARY_SNAKE_PORT,
        help=f"Starting port for worker port pairs (default: {PRIMARY_SNAKE_PORT}).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print full Battlesnake CLI turn output during games.",
    )
    args = parser.parse_args()

    contestants = [
        c
        for c in OPTIMAL_CONTESTANTS
        if not (args.no_baseline and c.is_baseline) and not (args.no_random and c.is_random)
    ]

    opponents_count = len(contestants) - 1
    if opponents_count < 1:
        raise ValueError("At least 2 contestants are required.")

    if args.games is not None:
        games_per_pair = args.games
    else:
        if args.games_per_model % opponents_count != 0:
            raise ValueError(
                f"--games-per-model ({args.games_per_model}) must be divisible by number of opponents ({opponents_count}), or pass --games directly."
            )
        games_per_pair = args.games_per_model // opponents_count

    only_pairs_list = (
        [int(x.strip()) for x in args.only_pairs.split(",") if x.strip()]
        if args.only_pairs.strip()
        else None
    )

    if args.mode in ("both", "round_robin"):
        run_round_robin_tournament(
            contestants=contestants,
            games_per_pair=games_per_pair,
            log_dir=args.log_dir,
            verbose=args.verbose,
            start_pair=args.start_pair,
            end_pair=args.end_pair,
            only_pairs=only_pairs_list,
            resume_matches_csv=args.resume_matches,
            workers=args.workers,
            base_port=args.base_port,
        )
    if args.mode in ("both", "ffa"):
        run_ffa_arena(
            contestants=contestants,
            num_games=args.ffa_games,
            log_dir=args.log_dir,
            verbose=args.verbose,
            base_port=args.base_port,
        )


if __name__ == "__main__":
    main()
