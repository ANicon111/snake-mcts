"""
Parallel batch runner for the CLI MCTS experiments.
Runs 20 games per variable setting by default with balanced port swaps halfway
(10 games with the experiment snake on the first port, 10 swapped to the second),
executes games concurrently across dedicated worker port pairs, and supports
skipping the search budget sweep (or any other experiment).

Examples:
    # Run all 3 experiments (20 games/setting) across 4 parallel workers (ports 8080..8087)
    python3 cli_mcts/run_cli_experiments_parallel.py

    # Run UCB1 Tree and Epsilon-Greedy only, skipping Search Budget
    python3 cli_mcts/run_cli_experiments_parallel.py --skip-search-budget

    # Run with 6 parallel workers against Random Baseline, skipping Search Budget
    python3 cli_mcts/run_cli_experiments_parallel.py --skip-search-budget --workers 6 --opponent random

    # Run only a single experiment with custom game count
    python3 cli_mcts/run_cli_experiments_parallel.py --experiment ucb1_tree --games 20 --workers 4
"""

from __future__ import annotations

import argparse
import math
import os
import queue
import subprocess
import sys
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
    PRIMARY_SNAKE_PORT,
    resolve_snake_script_path,
    stop_snake_subprocesses,
    wait_until_snake_servers_are_ready,
)
from run_battlesnake_cli import (  # noqa: E402
    append_match_result_csv,
    disambiguate_snake_names,
    fetch_snake_display_name,
    resolve_battlesnake_cli_executable_path,
)
from run_cli_experiments import (  # noqa: E402
    EXPERIMENT_SWEEPS,
    append_summary_csv,
    run_single_cli_game,
    start_configured_snake,
)


@dataclass(frozen=True)
class ChunkTask:
    experiment_name: str
    config_idx: int
    label: str
    primary_type: str
    primary_env: Dict[str, str]
    primary_is_snake_1: bool
    num_games: int


def resolve_selected_experiments(
    experiment: str,
    skip_search_budget: bool,
    skip_csv: str,
) -> List[str]:
    """Resolve the ordered list of experiments to run after applying skips."""
    all_names = list(EXPERIMENT_SWEEPS.keys())
    candidates = all_names if experiment == "all" else [experiment]

    skip_set = {
        item.strip().lower()
        for item in skip_csv.split(",")
        if item.strip()
    }
    if skip_search_budget:
        skip_set.add("search_budget")

    unknown_skips = skip_set - set(all_names)
    if unknown_skips:
        raise ValueError(
            f"Unknown experiment(s) in --skip: {', '.join(sorted(unknown_skips))}. "
            f"Valid options: {', '.join(all_names)}."
        )

    selected = [name for name in candidates if name not in skip_set]
    if not selected:
        raise ValueError(
            "No experiments left to run after applying --experiment and skip flags."
        )
    return selected


def build_chunk_tasks(
    selected_experiments: List[str],
    games_per_setting: int,
    workers: int,
) -> List[ChunkTask]:
    """Build port-swapped game chunks, splitting batches so parallel workers stay busy."""
    first_half = games_per_setting - (games_per_setting // 2)
    second_half = games_per_setting // 2

    halves: List[ChunkTask] = []
    for exp_name in selected_experiments:
        for cfg_idx, (label, primary_type, primary_env) in enumerate(
            EXPERIMENT_SWEEPS[exp_name]
        ):
            if first_half > 0:
                halves.append(
                    ChunkTask(
                        experiment_name=exp_name,
                        config_idx=cfg_idx,
                        label=label,
                        primary_type=primary_type,
                        primary_env=primary_env,
                        primary_is_snake_1=True,
                        num_games=first_half,
                    )
                )
            if second_half > 0:
                halves.append(
                    ChunkTask(
                        experiment_name=exp_name,
                        config_idx=cfg_idx,
                        label=label,
                        primary_type=primary_type,
                        primary_env=primary_env,
                        primary_is_snake_1=False,
                        num_games=second_half,
                    )
                )

    if workers <= 1 or not halves:
        return halves

    # Split halves if needed so all workers get useful work right away
    # and larger chunks don't create long tail waits.
    target_splits = max(1, math.ceil((workers * 2) / len(halves)))
    chunks: List[ChunkTask] = []
    for task in halves:
        splits = min(task.num_games, target_splits)
        base_count, remainder = divmod(task.num_games, splits)
        for idx in range(splits):
            chunk_games = base_count + (1 if idx < remainder else 0)
            if chunk_games > 0:
                chunks.append(
                    ChunkTask(
                        experiment_name=task.experiment_name,
                        config_idx=task.config_idx,
                        label=task.label,
                        primary_type=task.primary_type,
                        primary_env=task.primary_env,
                        primary_is_snake_1=task.primary_is_snake_1,
                        num_games=chunk_games,
                    )
                )
    return chunks


def run_parallel_experiments(
    selected_experiments: List[str],
    opponent_type: str,
    games_per_setting: int,
    workers: int,
    base_port: int,
    log_dir: Path,
    agent_logs: bool,
    verbose: bool,
) -> Dict[str, List[List[object]]]:
    if games_per_setting < 1:
        raise ValueError("--games must be >= 1.")
    if workers < 1:
        raise ValueError("--workers must be >= 1.")

    battlesnake_exe = resolve_battlesnake_cli_executable_path()
    opponent_script = resolve_snake_script_path(CLI_DIR, opponent_type)
    session_ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_dir.mkdir(parents=True, exist_ok=True)

    first_half = games_per_setting - (games_per_setting // 2)
    second_half = games_per_setting // 2
    port_end = base_port + (2 * workers) - 1

    match_csv_paths: Dict[str, Path] = {
        exp: log_dir / f"cli_sweep_{exp}_matches_{session_ts}.csv"
        for exp in selected_experiments
    }
    summary_csv_paths: Dict[str, Path] = {
        exp: log_dir / f"cli_sweep_{exp}_summary_{session_ts}.csv"
        for exp in selected_experiments
    }

    total_settings = sum(len(EXPERIMENT_SWEEPS[exp]) for exp in selected_experiments)
    total_games = total_settings * games_per_setting

    print(
        f"\n=== Parallel CLI Experiment Runner ({len(selected_experiments)} experiment(s), "
        f"{total_settings} settings × {games_per_setting} games = {total_games} total games) ==="
    )
    print(f"Experiments : {', '.join(selected_experiments)}")
    print(
        f"Opponent    : {opponent_script.name} | Port swap: {first_half} first / {second_half} swapped"
    )
    print(f"Concurrency : workers={workers} (ports {base_port}..{port_end})")
    cpu_count = os.cpu_count() or 4
    if workers > max(1, cpu_count // 2):
        print(
            f"  Note: running {workers} workers ({2 * workers} snakes) on {cpu_count} logical CPUs; "
            f"if move latency spikes, try --workers {max(1, cpu_count // 2)}."
        )
    if verbose and workers > 1:
        print("  Note: --verbose with --workers > 1 may interleave turn output from multiple games.")

    for exp in selected_experiments:
        print(f"  Match CSV [{exp}]: {match_csv_paths[exp]}")

    accumulators: Dict[str, Dict[int, Dict[str, Any]]] = {}
    exp_remaining_games: Dict[str, int] = {}
    for exp in selected_experiments:
        accumulators[exp] = {}
        exp_remaining_games[exp] = len(EXPERIMENT_SWEEPS[exp]) * games_per_setting
        for cfg_idx, (label, _, _) in enumerate(EXPERIMENT_SWEEPS[exp]):
            accumulators[exp][cfg_idx] = {
                "label": label,
                "wins": 0,
                "losses": 0,
                "draws": 0,
                "turns": [],
                "lengths": [],
                "latencies": [],
                "elim_counts": {},
                "games_done": 0,
            }

    chunks = build_chunk_tasks(selected_experiments, games_per_setting, workers)
    port_pool: "queue.Queue[Tuple[int, int]]" = queue.Queue()
    for w_idx in range(workers):
        port_pool.put((base_port + 2 * w_idx, base_port + 2 * w_idx + 1))

    state_lock = threading.Lock()
    completed_total = 0
    written_summaries: Dict[str, List[List[object]]] = {}
    started_at = time.perf_counter()

    def _finalize_experiment(exp_name: str) -> None:
        summary_rows: List[List[object]] = []
        for cfg_idx in sorted(accumulators[exp_name].keys()):
            acc = accumulators[exp_name][cfg_idx]
            wins = acc["wins"]
            losses = acc["losses"]
            draws = acc["draws"]
            total = wins + losses + draws
            win_rate = round((wins / total) * 100.0, 2) if total > 0 else 0.0
            mean_turns = round(sum(acc["turns"]) / total, 2) if total > 0 else 0.0
            mean_len = round(sum(acc["lengths"]) / total, 2) if total > 0 else 0.0
            mean_lat = round(sum(acc["latencies"]) / total, 3) if total > 0 else 0.0
            elim_summary = ", ".join(
                f"{k}:{v}" for k, v in sorted(acc["elim_counts"].items())
            )
            summary_rows.append(
                [
                    exp_name,
                    acc["label"],
                    opponent_type,
                    total,
                    wins,
                    losses,
                    draws,
                    win_rate,
                    mean_turns,
                    mean_len,
                    mean_lat,
                    elim_summary,
                ]
            )

        append_summary_csv(summary_csv_paths[exp_name], summary_rows)
        written_summaries[exp_name] = summary_rows

        print(f"\n=== Summary ({exp_name} vs {opponent_type}) ===")
        print(
            f"{'Configuration':<28} {'Games':>5} {'W':>4} {'L':>4} {'D':>4} "
            f"{'Win%':>7} {'Turns':>7} {'Len':>6} {'Avg ms':>8}"
        )
        for row in summary_rows:
            print(
                f"{str(row[1]):<28} {row[3]:>5} {row[4]:>4} {row[5]:>4} {row[6]:>4} "
                f"{row[7]:>6.1f}% {row[8]:>7.1f} {row[9]:>6.1f} {row[10]:>8.2f}"
            )
        print(f"Summary CSV written -> {summary_csv_paths[exp_name]}")
        print(f"Matches CSV written -> {match_csv_paths[exp_name]}\n")

    def _run_chunk(task: ChunkTask) -> None:
        nonlocal completed_total
        p1, p2 = port_pool.get()
        primary_port, opponent_port = (p1, p2) if task.primary_is_snake_1 else (p2, p1)
        primary_script = resolve_snake_script_path(CLI_DIR, task.primary_type)

        # Isolate per-worker internal agent CSV logs when parallel so concurrent
        # subprocesses never collide on the same timestamped filename.
        if not agent_logs:
            primary_env = {**task.primary_env, "LOG_TO_CSV": "0"}
        elif workers > 1:
            worker_log_dir = log_dir / "agent_logs" / f"worker_{p1}_{p2}"
            worker_log_dir.mkdir(parents=True, exist_ok=True)
            primary_env = {
                **task.primary_env,
                "LOG_TO_CSV": "1",
                "LOG_DIR": str(worker_log_dir),
            }
        else:
            primary_env = {
                **task.primary_env,
                "LOG_TO_CSV": "1",
                "LOG_DIR": str(log_dir),
            }

        opponent_env = {"LOG_TO_CSV": "0"}
        local_session = requests.Session()
        procs: List[subprocess.Popen] = []

        try:
            procs.append(start_configured_snake(primary_script, primary_port, primary_env))
            procs.append(start_configured_snake(opponent_script, opponent_port, opponent_env))
            wait_until_snake_servers_are_ready(procs, [primary_port, opponent_port])

            urls = [f"http://localhost:{p1}", f"http://localhost:{p2}"]
            raw_names = [
                fetch_snake_display_name(local_session, url, idx)
                for idx, url in enumerate(urls)
            ]
            snake_names = disambiguate_snake_names(raw_names, urls)

            for _ in range(task.num_games):
                parsed, duration_s = run_single_cli_game(
                    battlesnake_exe, urls, snake_names, verbose=verbose
                )
                s1 = parsed["snake_1"]
                s2 = parsed["snake_2"]
                outcome = parsed["outcome"]
                primary_stats = s1 if task.primary_is_snake_1 else s2
                turns_val = int(parsed["turns"])
                elim_key = str(primary_stats["elimination"])

                with state_lock:
                    append_match_result_csv(
                        match_csv_paths[task.experiment_name],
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

                    acc = accumulators[task.experiment_name][task.config_idx]
                    acc["games_done"] += 1
                    completed_total += 1
                    exp_remaining_games[task.experiment_name] -= 1

                    if outcome == "draw":
                        acc["draws"] += 1
                    elif (task.primary_is_snake_1 and outcome == "win_snake_1") or (
                        not task.primary_is_snake_1 and outcome == "win_snake_2"
                    ):
                        acc["wins"] += 1
                    else:
                        acc["losses"] += 1

                    acc["turns"].append(turns_val)
                    acc["lengths"].append(int(primary_stats["length"]))
                    acc["latencies"].append(float(primary_stats["avg_latency_ms"]))
                    acc["elim_counts"][elim_key] = acc["elim_counts"].get(elim_key, 0) + 1

                    print(
                        f"  [{completed_total:03d}/{total_games:03d} | :{p1}/{p2}] "
                        f"{task.experiment_name} | {task.label} "
                        f"({acc['games_done']:02d}/{games_per_setting:02d}) "
                        f"primary@:{primary_port} outcome={outcome} "
                        f"turns={turns_val} elim={elim_key}"
                    )

                    if exp_remaining_games[task.experiment_name] == 0:
                        _finalize_experiment(task.experiment_name)
        finally:
            local_session.close()
            stop_snake_subprocesses(procs)
            time.sleep(0.3)
            port_pool.put((p1, p2))

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(_run_chunk, chunk) for chunk in chunks]
        for fut in futures:
            fut.result()

    elapsed_s = time.perf_counter() - started_at
    print(f"All selected experiments finished in {elapsed_s:.1f}s ({total_games} games).")
    return written_summaries


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Run CLI MCTS experiment sweeps in parallel (20 games per setting with "
            "port swaps halfway), with an option to skip search_budget."
        )
    )
    parser.add_argument(
        "--experiment",
        choices=("all", *EXPERIMENT_SWEEPS.keys()),
        default="all",
        help="Experiment sweep to run (default: all).",
    )
    parser.add_argument(
        "--skip-search-budget",
        action="store_true",
        help="Skip the search_budget experiment sweep.",
    )
    parser.add_argument(
        "--skip",
        type=str,
        default="",
        help="Comma-separated list of experiment names to skip (e.g. 'search_budget').",
    )
    parser.add_argument(
        "--opponent",
        choices=("mcts", "random"),
        default="mcts",
        help="Constant opponent snake to play against (default: mcts).",
    )
    parser.add_argument(
        "--games",
        type=int,
        default=20,
        help="Total games per variable setting, split evenly across both ports (default: 20).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="Number of concurrent worker port pairs (each uses 2 ports, default: 4).",
    )
    parser.add_argument(
        "--base-port",
        type=int,
        default=PRIMARY_SNAKE_PORT,
        help=f"Starting port for worker port pairs (default: {PRIMARY_SNAKE_PORT}).",
    )
    parser.add_argument(
        "--log-dir",
        type=Path,
        default=ROOT_DIR / "logs",
        help="Output directory for CSV logs (default: root logs/).",
    )
    parser.add_argument(
        "--no-agent-logs",
        action="store_true",
        help="Disable per-agent internal CSV logs (sweep match & summary CSVs are always saved).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Show per-turn Battlesnake CLI board output during matches.",
    )
    args = parser.parse_args()

    selected = resolve_selected_experiments(
        experiment=args.experiment,
        skip_search_budget=args.skip_search_budget,
        skip_csv=args.skip,
    )
    run_parallel_experiments(
        selected_experiments=selected,
        opponent_type=args.opponent,
        games_per_setting=args.games,
        workers=args.workers,
        base_port=args.base_port,
        log_dir=args.log_dir,
        agent_logs=not args.no_agent_logs,
        verbose=args.verbose,
    )


if __name__ == "__main__":
    main()
