"""
Automated batch runner for the CLI MCTS experiments.
Runs 20 games per variable setting by default, swapping ports halfway
(10 games with primary on :8080, 10 games with primary on :8081),
logs every match to a timestamped CSV in root logs/, and prints a summary table.

Examples:
    # Run all 3 CLI experiments (20 games per setting, 10/10 port swap) vs. Baseline CLI MCTS
    python3 cli_mcts/run_cli_experiments.py

    # Run a single experiment against Random Baseline
    python3 cli_mcts/run_cli_experiments.py --experiment search_budget --opponent random

    # Run UCB1 Tree sweep with 20 games per C setting
    python3 cli_mcts/run_cli_experiments.py --experiment ucb1_tree --games 20

    # Run Epsilon-Greedy Rollout sweep
    python3 cli_mcts/run_cli_experiments.py --experiment epsilon_greedy --games 20
"""

import argparse
import csv
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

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
    append_match_result_csv,
    disambiguate_snake_names,
    fetch_snake_display_name,
    parse_battlesnake_output_log,
    resolve_battlesnake_cli_executable_path,
)


EXPERIMENT_SWEEPS: Dict[str, List[Tuple[str, str, Dict[str, str]]]] = {
    "search_budget": [
        (
            "N=10 (uncapped)",
            "search_budget",
            {"ROLLOUT_ITERATIONS_BUDGET": "10", "ENFORCE_TIME_BUDGET": "0"},
        ),
        (
            "N=50 (uncapped)",
            "search_budget",
            {"ROLLOUT_ITERATIONS_BUDGET": "50", "ENFORCE_TIME_BUDGET": "0"},
        ),
        (
            "N=100 (default, uncapped)",
            "search_budget",
            {"ROLLOUT_ITERATIONS_BUDGET": "100", "ENFORCE_TIME_BUDGET": "0"},
        ),
        (
            "N=500 (uncapped)",
            "search_budget",
            {"ROLLOUT_ITERATIONS_BUDGET": "500", "ENFORCE_TIME_BUDGET": "0"},
        ),
        (
            "N=1000 (uncapped)",
            "search_budget",
            {"ROLLOUT_ITERATIONS_BUDGET": "1000", "ENFORCE_TIME_BUDGET": "0"},
        ),
        (
            "N=1000 (0.15s capped)",
            "search_budget",
            {
                "ROLLOUT_ITERATIONS_BUDGET": "1000",
                "ENFORCE_TIME_BUDGET": "1",
                "TOTAL_MOVE_TIME_BUDGET_SECONDS": "0.15",
            },
        ),
    ],
    "ucb1_tree": [
        (
            "C=0.5 (0.25s)",
            "ucb1_tree",
            {"UCB1_EXPLORATION_C": "0.5", "TOTAL_MOVE_TIME_BUDGET_SECONDS": "0.25"},
        ),
        (
            "C=1.414 (default, 0.25s)",
            "ucb1_tree",
            {"UCB1_EXPLORATION_C": "1.414", "TOTAL_MOVE_TIME_BUDGET_SECONDS": "0.25"},
        ),
        (
            "C=1.414 (0.15s)",
            "ucb1_tree",
            {"UCB1_EXPLORATION_C": "1.414", "TOTAL_MOVE_TIME_BUDGET_SECONDS": "0.15"},
        ),
        (
            "C=2.0 (0.25s)",
            "ucb1_tree",
            {"UCB1_EXPLORATION_C": "2.0", "TOTAL_MOVE_TIME_BUDGET_SECONDS": "0.25"},
        ),
    ],
    "epsilon_greedy": [
        (
            "eps=1.0 (0.040s uniform)",
            "epsilon_greedy",
            {
                "ROLLOUT_EPSILON": "1.0",
                "ROLLOUT_BUDGET_PER_CANDIDATE_SECONDS": "0.040",
                "ROLLOUT_ITERATIONS_BUDGET": "0",
            },
        ),
        (
            "eps=0.2 (default, 0.040s)",
            "epsilon_greedy",
            {
                "ROLLOUT_EPSILON": "0.2",
                "ROLLOUT_BUDGET_PER_CANDIDATE_SECONDS": "0.040",
                "ROLLOUT_ITERATIONS_BUDGET": "0",
            },
        ),
        (
            "eps=0.05 (0.040s)",
            "epsilon_greedy",
            {
                "ROLLOUT_EPSILON": "0.05",
                "ROLLOUT_BUDGET_PER_CANDIDATE_SECONDS": "0.040",
                "ROLLOUT_ITERATIONS_BUDGET": "0",
            },
        ),
        (
            "eps=0.2 (0.020s)",
            "epsilon_greedy",
            {
                "ROLLOUT_EPSILON": "0.2",
                "ROLLOUT_BUDGET_PER_CANDIDATE_SECONDS": "0.020",
                "ROLLOUT_ITERATIONS_BUDGET": "0",
            },
        ),
        (
            "eps=0.2 (fixed N=100)",
            "epsilon_greedy",
            {
                "ROLLOUT_EPSILON": "0.2",
                "ROLLOUT_ITERATIONS_BUDGET": "100",
            },
        ),
    ],
}


def start_configured_snake(
    script_path: Path,
    listen_port: int,
    extra_env: Dict[str, str],
) -> subprocess.Popen:
    env = {**os.environ, **extra_env, "PORT": str(listen_port)}
    return subprocess.Popen(
        [sys.executable, str(script_path)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def run_single_cli_game(
    battlesnake_exe: str,
    snake_urls: List[str],
    snake_names: List[str],
    verbose: bool = False,
) -> Tuple[Dict[str, Any], float]:
    started = time.perf_counter()
    with tempfile.NamedTemporaryFile(
        prefix="battlesnake_batch_", suffix=".json", delete=False
    ) as tmp:
        temp_output_path = Path(tmp.name)

    try:
        cmd = [
            battlesnake_exe,
            "play",
            "-W",
            str(STANDARD_BOARD_WIDTH),
            "-H",
            str(STANDARD_BOARD_HEIGHT),
            "-o",
            str(temp_output_path),
            "--name",
            snake_names[0],
            "--url",
            snake_urls[0],
            "--name",
            snake_names[1],
            "--url",
            snake_urls[1],
        ]
        if verbose:
            cmd.append("-v")
            proc = subprocess.run(cmd, check=False, cwd=str(ROOT_DIR))
        else:
            proc = subprocess.run(
                cmd,
                check=False,
                cwd=str(ROOT_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            if proc.returncode != 0:
                print(
                    f"  Warning: battlesnake CLI exited with code {proc.returncode}: "
                    f"{proc.stderr.strip()}"
                )

        duration_s = time.perf_counter() - started
        parsed = parse_battlesnake_output_log(temp_output_path, snake_names)
        return parsed, duration_s
    finally:
        if temp_output_path.exists():
            temp_output_path.unlink()


def append_summary_csv(csv_path: Path, rows: List[List[object]]) -> None:
    headers = [
        "experiment",
        "configuration",
        "opponent",
        "games",
        "wins",
        "losses",
        "draws",
        "win_rate_pct",
        "mean_turns",
        "mean_final_length",
        "mean_avg_latency_ms",
        "elimination_counts",
    ]
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not csv_path.exists()
    with csv_path.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        if write_header:
            writer.writerow(headers)
        for row in rows:
            writer.writerow(row)


def run_experiment_sweep(
    experiment_name: str,
    opponent_type: str,
    games_per_setting: int,
    log_dir: Path,
    verbose: bool,
) -> None:
    configs = EXPERIMENT_SWEEPS[experiment_name]
    opponent_script = resolve_snake_script_path(CLI_DIR, opponent_type)
    battlesnake_exe = resolve_battlesnake_cli_executable_path()
    session_ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    match_csv_path = log_dir / f"cli_sweep_{experiment_name}_matches_{session_ts}.csv"
    summary_csv_path = log_dir / f"cli_sweep_{experiment_name}_summary_{session_ts}.csv"

    first_half_games = games_per_setting - (games_per_setting // 2)
    second_half_games = games_per_setting // 2

    print(f"\n=== Running CLI Sweep: {experiment_name} ({games_per_setting} games/setting: "
          f"{first_half_games} on :{PRIMARY_SNAKE_PORT}, {second_half_games} on :{OPPONENT_SNAKE_PORT}) ===")
    print(f"Opponent: {opponent_script.name} | Match CSV: {match_csv_path}")

    summary_rows: List[List[object]] = []
    http_session = requests.Session()

    for label, primary_type, primary_env in configs:
        primary_script = resolve_snake_script_path(CLI_DIR, primary_type)
        shared_env = {**primary_env, "LOG_DIR": str(log_dir)}

        wins = 0
        losses = 0
        draws = 0
        turns_list: List[int] = []
        lengths_list: List[int] = []
        latencies_list: List[float] = []
        elim_counts: Dict[str, int] = {}

        halves = [
            (PRIMARY_SNAKE_PORT, OPPONENT_SNAKE_PORT, first_half_games),
            (OPPONENT_SNAKE_PORT, PRIMARY_SNAKE_PORT, second_half_games),
        ]

        print(f"\n--- {label} ---")
        game_counter = 0

        for primary_port, opponent_port, num_games in halves:
            if num_games <= 0:
                continue
            processes: List[subprocess.Popen] = []
            try:
                processes.append(
                    start_configured_snake(primary_script, primary_port, shared_env)
                )
                processes.append(
                    start_configured_snake(
                        opponent_script,
                        opponent_port,
                        {"LOG_TO_CSV": "0"},
                    )
                )
                wait_until_snake_servers_are_ready(processes, [primary_port, opponent_port])

                # Keep port order 8080, 8081 for battlesnake CLI
                urls = [
                    f"http://localhost:{PRIMARY_SNAKE_PORT}",
                    f"http://localhost:{OPPONENT_SNAKE_PORT}",
                ]
                raw_names = [
                    fetch_snake_display_name(http_session, url, idx)
                    for idx, url in enumerate(urls)
                ]
                snake_names = disambiguate_snake_names(raw_names, urls)
                primary_is_snake_1 = primary_port == PRIMARY_SNAKE_PORT

                for _ in range(num_games):
                    game_counter += 1
                    parsed, duration_s = run_single_cli_game(
                        battlesnake_exe, urls, snake_names, verbose=verbose
                    )
                    s1 = parsed["snake_1"]
                    s2 = parsed["snake_2"]
                    outcome = parsed["outcome"]

                    append_match_result_csv(
                        match_csv_path,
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

                    primary_stats = s1 if primary_is_snake_1 else s2
                    if outcome == "draw":
                        draws += 1
                    elif (primary_is_snake_1 and outcome == "win_snake_1") or (
                        not primary_is_snake_1 and outcome == "win_snake_2"
                    ):
                        wins += 1
                    else:
                        losses += 1

                    turns_list.append(int(parsed["turns"]))
                    lengths_list.append(int(primary_stats["length"]))
                    latencies_list.append(float(primary_stats["avg_latency_ms"]))
                    elim_key = str(primary_stats["elimination"])
                    elim_counts[elim_key] = elim_counts.get(elim_key, 0) + 1

                    print(
                        f"  [{game_counter:02d}/{games_per_setting:02d}] "
                        f"primary_port={primary_port} outcome={outcome} "
                        f"turns={parsed['turns']} primary_elim={elim_key}"
                    )
            finally:
                stop_snake_subprocesses(processes)

        total = wins + losses + draws
        win_rate = round((wins / total) * 100.0, 2) if total > 0 else 0.0
        mean_turns = round(sum(turns_list) / total, 2) if total > 0 else 0.0
        mean_len = round(sum(lengths_list) / total, 2) if total > 0 else 0.0
        mean_lat = round(sum(latencies_list) / total, 3) if total > 0 else 0.0
        elim_summary = ", ".join(f"{k}:{v}" for k, v in sorted(elim_counts.items()))

        summary_rows.append(
            [
                experiment_name,
                label,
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

    append_summary_csv(summary_csv_path, summary_rows)

    print(f"\n=== Summary ({experiment_name} vs {opponent_type}) ===")
    print(
        f"{'Configuration':<28} {'Games':>5} {'W':>4} {'L':>4} {'D':>4} "
        f"{'Win%':>7} {'Turns':>7} {'Len':>6} {'Avg ms':>8}"
    )
    for row in summary_rows:
        print(
            f"{str(row[1]):<28} {row[3]:>5} {row[4]:>4} {row[5]:>4} {row[6]:>4} "
            f"{row[7]:>6.1f}% {row[8]:>7.1f} {row[9]:>6.1f} {row[10]:>8.2f}"
        )
    print(f"\nSummary CSV written -> {summary_csv_path}")
    print(f"Matches CSV written -> {match_csv_path}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run CLI MCTS experiments N times per variable setting with port swaps halfway."
    )
    parser.add_argument(
        "--experiment",
        choices=("all", "search_budget", "ucb1_tree", "epsilon_greedy"),
        default="all",
        help="Which CLI experiment sweep to run (default: all).",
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
        help="Total games per variable setting, split evenly across ports 8080/8081 (default: 20).",
    )
    parser.add_argument(
        "--log-dir",
        type=Path,
        default=ROOT_DIR / "logs",
        help="Output directory for CSV logs (default: root logs/).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Show per-turn Battlesnake CLI board output during matches.",
    )
    args = parser.parse_args()

    if args.games < 1:
        raise ValueError("--games must be >= 1.")

    targets = (
        list(EXPERIMENT_SWEEPS.keys())
        if args.experiment == "all"
        else [args.experiment]
    )
    for exp in targets:
        run_experiment_sweep(
            experiment_name=exp,
            opponent_type=args.opponent,
            games_per_setting=args.games,
            log_dir=args.log_dir,
            verbose=args.verbose,
        )


if __name__ == "__main__":
    main()
