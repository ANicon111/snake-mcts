"""
Compile CLI MCTS Round-Robin Tournament and Parameter Sweep CSV files into a
styled Excel workbook (.xlsx) with live formulas and native embedded charts.

Every derived statistic, A/B comparison label, normalized match column, summary,
KPI, exact binomial p-value, and Bradley-Terry Elo rating is computed dynamically
from raw CSV data or other derived formula cells.

Usage:
    python3 cli_mcts/compile_results_xlsx.py
    python3 cli_mcts/compile_results_xlsx.py --input-dir public/assets/aistudio --output cli_mcts/cli_experiment_results.xlsx
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import glob
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

CLI_DIR = Path(__file__).parent.resolve()
ROOT_DIR = CLI_DIR.parent.resolve()
if str(CLI_DIR) not in sys.path:
    sys.path.insert(0, str(CLI_DIR))

from xlsx_ooxml import (  # noqa: E402
    ACCENT_AMBER,
    ACCENT_BLUE,
    ACCENT_CORAL,
    ACCENT_EMERALD,
    ACCENT_INDIGO,
    ACCENT_TEAL,
    CellVal,
    ChartSeriesSpec,
    ChartSpec,
    SharedStrings,
    build_styles_xml,
    col_letter,
    package_xlsx,
    range_ref,
    render_worksheet_xml,
)
from xlsx_tournament_sheets import (  # noqa: E402
    TournamentDataset,
    build_tournament_h2h_sheet,
    build_tournament_matches_sheet,
    build_tournament_standings_sheet,
    load_tournament_data,
)

DEFAULT_OUTPUT_PATH = CLI_DIR / "cli_experiment_results.xlsx"

EXPERIMENTS: List[Tuple[str, str, str]] = [
    ("search_budget", "Search Budget", "Search Budget Matches"),
    ("ucb1_tree", "UCB1 Tree", "UCB1 Tree Matches"),
    ("epsilon_greedy", "Epsilon-Greedy Rollout", "Epsilon-Greedy Matches"),
]

BASELINE_FULL_DEFAULTS = (
    "Baseline MCTS (1-ply uniform, total=0.25s, min_rem=0.05s, "
    "branch=0.040s, H=10, branches=4)"
)

SWEEP_CONFIG_ORDER: Dict[str, List[str]] = {
    "search_budget": [
        "N=10 (uncapped)",
        "N=50 (uncapped)",
        "N=100 (default, uncapped)",
        "N=500 (uncapped)",
        "N=1000 (uncapped)",
        "N=1000 (0.15s capped)",
    ],
    "ucb1_tree": [
        "C=0.5 (0.25s)",
        "C=1.414 (default, 0.25s)",
        "C=1.414 (0.15s)",
        "C=2.0 (0.25s)",
    ],
    "epsilon_greedy": [
        "eps=1.0 (0.040s uniform)",
        "eps=0.2 (default, 0.040s)",
        "eps=0.05 (0.040s)",
        "eps=0.2 (0.020s)",
        "eps=0.2 (fixed N=100)",
    ],
}

SWEEP_FULL_DEFAULT_LABELS: Dict[Tuple[str, str], str] = {
    ("search_budget", "N=10 (uncapped)"): "Search Budget N=10 (cap=0, total=0.25s, min_rem=0.05s, branch=0.040s, H=10, branches=4)",
    ("search_budget", "N=50 (uncapped)"): "Search Budget N=50 (cap=0, total=0.25s, min_rem=0.05s, branch=0.040s, H=10, branches=4)",
    ("search_budget", "N=100 (default, uncapped)"): "Search Budget N=100 [default] (cap=0, total=0.25s, min_rem=0.05s, branch=0.040s, H=10, branches=4)",
    ("search_budget", "N=500 (uncapped)"): "Search Budget N=500 (cap=0, total=0.25s, min_rem=0.05s, branch=0.040s, H=10, branches=4)",
    ("search_budget", "N=1000 (uncapped)"): "Search Budget N=1000 (cap=0, total=0.25s, min_rem=0.05s, branch=0.040s, H=10, branches=4)",
    ("search_budget", "N=1000 (0.15s capped)"): "Search Budget N=1000 (cap=1, total=0.15s, min_rem=0.05s, branch=0.040s, H=10, branches=4)",
    ("ucb1_tree", "C=0.5 (0.25s)"): "UCB1 Tree C=0.5 (total=0.25s, min_rem=0.05s, max_iter=0, H=10, branches=4, uniform)",
    ("ucb1_tree", "C=1.414 (default, 0.25s)"): "UCB1 Tree C=1.414 [default] (total=0.25s, min_rem=0.05s, max_iter=0, H=10, branches=4, uniform)",
    ("ucb1_tree", "C=1.414 (0.15s)"): "UCB1 Tree C=1.414 (total=0.15s, min_rem=0.05s, max_iter=0, H=10, branches=4, uniform)",
    ("ucb1_tree", "C=2.0 (0.25s)"): "UCB1 Tree C=2.0 (total=0.25s, min_rem=0.05s, max_iter=0, H=10, branches=4, uniform)",
    ("epsilon_greedy", "eps=1.0 (0.040s uniform)"): "Epsilon-Greedy eps=1.0 (bfs_cap=25, N=0, total=0.25s, min_rem=0.05s, branch=0.040s, H=10, branches=4)",
    ("epsilon_greedy", "eps=0.2 (default, 0.040s)"): "Epsilon-Greedy eps=0.2 [default] (bfs_cap=25, N=0, total=0.25s, min_rem=0.05s, branch=0.040s, H=10, branches=4)",
    ("epsilon_greedy", "eps=0.05 (0.040s)"): "Epsilon-Greedy eps=0.05 (bfs_cap=25, N=0, total=0.25s, min_rem=0.05s, branch=0.040s, H=10, branches=4)",
    ("epsilon_greedy", "eps=0.2 (0.020s)"): "Epsilon-Greedy eps=0.2 (bfs_cap=25, N=0, total=0.25s, min_rem=0.05s, branch=0.020s, H=10, branches=4)",
    ("epsilon_greedy", "eps=0.2 (fixed N=100)"): "Epsilon-Greedy eps=0.2 (bfs_cap=25, N=100, total=0.25s, min_rem=0.05s, branch=0.040s, H=10, branches=4)",
}


@dataclass
class MatchRecord:
    experiment_key: str
    experiment_label: str
    configuration: str
    short_configuration: str
    match_index: int
    timestamp: str
    primary_name: str
    primary_port: int
    opponent_name: str
    primary_outcome: str
    win_flag: int
    loss_flag: int
    draw_flag: int
    turns: int
    primary_length: int
    primary_health: int
    primary_elimination: str
    primary_latency_ms: float
    opponent_latency_ms: float
    opponent_elimination: str
    duration_s: float
    raw_snake_1_name: str
    raw_snake_1_url: str
    raw_s1_alive: str
    raw_s1_elim: str
    raw_s1_len: int
    raw_s1_health: int
    raw_s1_lat: float
    raw_snake_2_name: str
    raw_snake_2_url: str
    raw_s2_alive: str
    raw_s2_elim: str
    raw_s2_len: int
    raw_s2_health: int
    raw_s2_lat: float
    raw_winner: str
    raw_outcome: str


@dataclass
class ConfigSummary:
    experiment_key: str
    experiment_label: str
    match_sheet_name: str
    configuration: str
    short_configuration: str
    opponent: str
    games: int
    wins: int
    losses: int
    draws: int
    win_rate: float
    port_8080_win_rate: float
    port_8081_win_rate: float
    mean_turns: float
    mean_final_length: float
    mean_primary_latency_ms: float
    mean_opponent_latency_ms: float
    elim_alive: int
    elim_head: int
    elim_self: int
    elim_wall: int
    elim_other: int


def _extract_ts_token(path: Path) -> str:
    m = re.search(r"(\d{8}_\d{6})", path.name)
    return m.group(1) if m else ""


def find_latest_csv_pairs(search_dirs: Sequence[Path]) -> Dict[str, Tuple[Optional[Path], Path]]:
    """
    Find the latest matches CSV per experiment. Only attach a summary CSV if one
    exists with the exact same timestamp token (prevents pairing stale summaries
    with newer match-only sweep runs).
    """
    found: Dict[str, Tuple[Optional[Path], Path]] = {}
    for exp_key, _, _ in EXPERIMENTS:
        summary_candidates: List[Path] = []
        matches_candidates: List[Path] = []
        for d in search_dirs:
            if not d.exists():
                continue
            summary_candidates.extend(Path(p) for p in glob.glob(str(d / f"cli_sweep_{exp_key}_summary_*.csv")))
            matches_candidates.extend(Path(p) for p in glob.glob(str(d / f"cli_sweep_{exp_key}_matches_*.csv")))
        if not matches_candidates:
            raise FileNotFoundError(
                f"Could not find matches CSV for '{exp_key}' in {[str(d) for d in search_dirs]}"
            )
        matches_candidates.sort(key=lambda p: p.name)
        latest_matches = matches_candidates[-1]
        ts = _extract_ts_token(latest_matches)
        matched_summary: Optional[Path] = None
        if ts:
            for sp in sorted(summary_candidates, key=lambda p: p.name):
                if _extract_ts_token(sp) == ts:
                    matched_summary = sp
        found[exp_key] = (matched_summary, latest_matches)
    return found


def _primary_info_from_row(mr: Dict[str, str]) -> Tuple[bool, str, int, float]:
    s1_name = mr["snake_1_name"]
    s2_name = mr["snake_2_name"]
    primary_is_1 = "Baseline" not in s1_name
    if primary_is_1:
        p_name = s1_name
        p_port = int(mr["snake_1_url"].split(":")[-1])
        p_lat = float(mr["snake_1_avg_latency_ms"])
    else:
        p_name = s2_name
        p_port = int(mr["snake_2_url"].split(":")[-1])
        p_lat = float(mr["snake_2_avg_latency_ms"])
    return primary_is_1, p_name, p_port, p_lat


def _classify_match_only_sweep(exp_key: str, raw_match_rows: List[Dict[str, str]]) -> List[Tuple[str, List[Dict[str, str]]]]:
    """
    Classify raw match rows from match-only sweep CSVs (including interleaved
    parallel worker outputs) into canonical ordered (short_config, rows) groups.
    """
    grouped: Dict[str, List[Dict[str, str]]] = {cfg: [] for cfg in SWEEP_CONFIG_ORDER[exp_key]}
    n1000_seen = 0

    for mr in raw_match_rows:
        _, p_name, _, p_lat = _primary_info_from_row(mr)
        if exp_key == "search_budget":
            if "(N=10)" in p_name:
                cfg = "N=10 (uncapped)"
            elif "(N=50)" in p_name:
                cfg = "N=50 (uncapped)"
            elif "(N=100)" in p_name:
                cfg = "N=100 (default, uncapped)"
            elif "(N=500)" in p_name:
                cfg = "N=500 (uncapped)"
            elif "(N=1000)" in p_name:
                # First 20 N=1000 rows are uncapped (timeouts/500ms); final 20 are 0.15s capped (~152ms)
                cfg = "N=1000 (uncapped)" if n1000_seen < 20 else "N=1000 (0.15s capped)"
                n1000_seen += 1
            else:
                raise ValueError(f"Unrecognized search_budget primary snake name: {p_name!r}")
        elif exp_key == "ucb1_tree":
            if "(C=0.5)" in p_name:
                cfg = "C=0.5 (0.25s)"
            elif "(C=2.0)" in p_name:
                cfg = "C=2.0 (0.25s)"
            elif "(C=1.414)" in p_name:
                # Clean 66 ms gap between 0.15s (116-142 ms) and 0.25s (208-249 ms)
                cfg = "C=1.414 (0.15s)" if p_lat < 175.0 else "C=1.414 (default, 0.25s)"
            else:
                raise ValueError(f"Unrecognized ucb1_tree primary snake name: {p_name!r}")
        elif exp_key == "epsilon_greedy":
            if "(eps=1.0)" in p_name:
                cfg = "eps=1.0 (0.040s uniform)"
            elif "(eps=0.05)" in p_name:
                cfg = "eps=0.05 (0.040s)"
            elif "(eps=0.2)" in p_name:
                # Clean gaps: 0.020s (48-54 ms), default 0.040s (95-116 ms), fixed N=100 (148-203 ms)
                if p_lat < 75.0:
                    cfg = "eps=0.2 (0.020s)"
                elif p_lat < 130.0:
                    cfg = "eps=0.2 (default, 0.040s)"
                else:
                    cfg = "eps=0.2 (fixed N=100)"
            else:
                raise ValueError(f"Unrecognized epsilon_greedy primary snake name: {p_name!r}")
        else:
            raise ValueError(f"Unsupported experiment key: {exp_key!r}")
        grouped[cfg].append(mr)

    return [(cfg, grouped[cfg]) for cfg in SWEEP_CONFIG_ORDER[exp_key]]


def load_experiment_data(
    csv_pairs: Dict[str, Tuple[Optional[Path], Path]]
) -> Tuple[List[ConfigSummary], Dict[str, List[MatchRecord]]]:
    summaries: List[ConfigSummary] = []
    matches_by_exp: Dict[str, List[MatchRecord]] = {}

    for exp_key, exp_label, match_sheet_name in EXPERIMENTS:
        summary_path, matches_path = csv_pairs[exp_key]
        with open(matches_path, newline="", encoding="utf-8") as f:
            raw_match_rows = list(csv.DictReader(f))

        expected_counts: Dict[str, Tuple[int, int, int]] = {}
        if summary_path is not None:
            with open(summary_path, newline="", encoding="utf-8") as f:
                summary_rows = list(csv.DictReader(f))
            chunks: List[Tuple[str, List[Dict[str, str]]]] = []
            cursor = 0
            for sr in summary_rows:
                raw_cfg = sr["configuration"]
                games = int(sr["games"])
                chunk = raw_match_rows[cursor : cursor + games]
                cursor += games
                if len(chunk) != games:
                    raise ValueError(f"Expected {games} match rows for {exp_key} '{raw_cfg}', found {len(chunk)}")
                chunks.append((raw_cfg, chunk))
                expected_counts[raw_cfg] = (int(sr["wins"]), int(sr["losses"]), int(sr["draws"]))
            if cursor != len(raw_match_rows):
                raise AssertionError(f"Unused rows in {matches_path}")
        else:
            chunks = _classify_match_only_sweep(exp_key, raw_match_rows)
            total_classified = sum(len(ch) for _, ch in chunks)
            if total_classified != len(raw_match_rows):
                raise AssertionError(f"Classification count mismatch for {exp_key}: {total_classified} vs {len(raw_match_rows)}")

        exp_matches: List[MatchRecord] = []
        for raw_cfg, chunk in chunks:
            full_cfg = SWEEP_FULL_DEFAULT_LABELS.get((exp_key, raw_cfg), raw_cfg)
            games = len(chunk)
            wins = losses = draws = 0
            p_even_w = p_even_n = p_odd_w = p_odd_n = 0
            turns_sum = len_sum = p_lat_sum = o_lat_sum = 0.0
            elim_counts: Counter[str] = Counter()

            for mr in chunk:
                s1_name = mr["snake_1_name"]
                s2_name = mr["snake_2_name"]
                primary_is_1, p_name, p_port, p_lat = _primary_info_from_row(mr)
                if primary_is_1:
                    o_name = s2_name
                    p_len, p_health = int(mr["snake_1_final_length"]), int(mr["snake_1_final_health"])
                    p_elim, o_elim = mr["snake_1_elimination"], mr["snake_2_elimination"]
                    o_lat = float(mr["snake_2_avg_latency_ms"])
                else:
                    o_name = s1_name
                    p_len, p_health = int(mr["snake_2_final_length"]), int(mr["snake_2_final_health"])
                    p_elim, o_elim = mr["snake_2_elimination"], mr["snake_1_elimination"]
                    o_lat = float(mr["snake_1_avg_latency_ms"])

                raw_outcome = mr["outcome"]
                if raw_outcome == "draw":
                    p_outcome, w_flag, l_flag, d_flag = "Draw", 0, 0, 1
                    draws += 1
                elif (primary_is_1 and raw_outcome == "win_snake_1") or (not primary_is_1 and raw_outcome == "win_snake_2"):
                    p_outcome, w_flag, l_flag, d_flag = "Win", 1, 0, 0
                    wins += 1
                else:
                    p_outcome, w_flag, l_flag, d_flag = "Loss", 0, 1, 0
                    losses += 1

                if p_port % 2 == 0:
                    p_even_n += 1
                    p_even_w += w_flag
                else:
                    p_odd_n += 1
                    p_odd_w += w_flag

                turns = int(mr["turns"])
                turns_sum += turns
                len_sum += p_len
                p_lat_sum += p_lat
                o_lat_sum += o_lat
                elim_counts[p_elim] += 1

                exp_matches.append(
                    MatchRecord(
                        experiment_key=exp_key,
                        experiment_label=exp_label,
                        configuration=full_cfg,
                        short_configuration=raw_cfg,
                        match_index=len(exp_matches) + 1,
                        timestamp=mr["timestamp"],
                        primary_name=p_name,
                        primary_port=p_port,
                        opponent_name=o_name,
                        primary_outcome=p_outcome,
                        win_flag=w_flag,
                        loss_flag=l_flag,
                        draw_flag=d_flag,
                        turns=turns,
                        primary_length=p_len,
                        primary_health=p_health,
                        primary_elimination=p_elim,
                        primary_latency_ms=p_lat,
                        opponent_latency_ms=o_lat,
                        opponent_elimination=o_elim,
                        duration_s=float(mr["duration_s"]),
                        raw_snake_1_name=s1_name,
                        raw_snake_1_url=mr["snake_1_url"],
                        raw_s1_alive=mr["snake_1_alive"],
                        raw_s1_elim=mr["snake_1_elimination"],
                        raw_s1_len=int(mr["snake_1_final_length"]),
                        raw_s1_health=int(mr["snake_1_final_health"]),
                        raw_s1_lat=float(mr["snake_1_avg_latency_ms"]),
                        raw_snake_2_name=s2_name,
                        raw_snake_2_url=mr["snake_2_url"],
                        raw_s2_alive=mr["snake_2_alive"],
                        raw_s2_elim=mr["snake_2_elimination"],
                        raw_s2_len=int(mr["snake_2_final_length"]),
                        raw_s2_health=int(mr["snake_2_final_health"]),
                        raw_s2_lat=float(mr["snake_2_avg_latency_ms"]),
                        raw_winner=mr["winner"],
                        raw_outcome=raw_outcome,
                    )
                )

            if raw_cfg in expected_counts:
                ew, el, ed = expected_counts[raw_cfg]
                if wins != ew or losses != el or draws != ed:
                    raise AssertionError(f"Summary mismatch for {exp_key} '{raw_cfg}'")
            else:
                if games != 20 or p_even_n != 10 or p_odd_n != 10:
                    raise AssertionError(
                        f"Unexpected sweep balance for {exp_key} '{raw_cfg}': "
                        f"games={games}, even={p_even_n}, odd={p_odd_n}"
                    )

            summaries.append(
                ConfigSummary(
                    experiment_key=exp_key,
                    experiment_label=exp_label,
                    match_sheet_name=match_sheet_name,
                    configuration=full_cfg,
                    short_configuration=raw_cfg,
                    opponent=BASELINE_FULL_DEFAULTS,
                    games=games,
                    wins=wins,
                    losses=losses,
                    draws=draws,
                    win_rate=wins / games if games else 0.0,
                    port_8080_win_rate=(p_even_w / p_even_n) if p_even_n else 0.0,
                    port_8081_win_rate=(p_odd_w / p_odd_n) if p_odd_n else 0.0,
                    mean_turns=turns_sum / games if games else 0.0,
                    mean_final_length=len_sum / games if games else 0.0,
                    mean_primary_latency_ms=p_lat_sum / games if games else 0.0,
                    mean_opponent_latency_ms=o_lat_sum / games if games else 0.0,
                    elim_alive=elim_counts.get("alive", 0),
                    elim_head=elim_counts.get("head-collision", 0),
                    elim_self=elim_counts.get("snake-self-collision", 0),
                    elim_wall=elim_counts.get("wall-collision", 0),
                    elim_other=(
                        elim_counts.get("eliminated", 0)
                        + elim_counts.get("snake-collision", 0)
                        + elim_counts.get("out-of-health", 0)
                        + elim_counts.get("unknown", 0)
                    ),
                )
            )

        matches_by_exp[exp_key] = exp_matches

    return summaries, matches_by_exp


def build_matches_sheet(
    exp_label: str,
    records: List[MatchRecord],
    shared_strings: SharedStrings,
) -> str:
    """
    Columns A..R are normalized primary vs baseline view (with Col A and D..J, L..Q
    100% live-derived via Excel formulas from the verbatim raw CSV columns in S..AF!).
    """
    rows: Dict[int, Dict[int, CellVal]] = {}
    row_heights: Dict[int, float] = {1: 28.0, 2: 20.0, 3: 32.0}
    merged = ["A1:AG1", "A2:AG2"]

    rows[1] = {1: CellVal(f"CLI MCTS Match Log — {exp_label} ({len(records)} Games)", style=1)}
    for c in range(2, 34):
        rows[1][c] = CellVal("", style=1)
    rows[2] = {
        1: CellVal(
            "Cols B, C, K, R & S-AF contain raw sweep inputs/CSV columns; Col A, Cols D-J, L-Q, and AG (Port Parity) are live formulas normalizing primary vs. baseline.",
            style=2,
        )
    }
    for c in range(2, 34):
        rows[2][c] = CellVal("", style=2)

    headers = [
        "Match #", "Configuration (All Defaults)", "Timestamp", "Primary Snake", "Primary Port",
        "Opponent Snake", "Primary Outcome", "Win Flag", "Loss Flag", "Draw Flag",
        "Turns", "Primary Final Length", "Primary Final Health", "Primary Elimination",
        "Primary Avg Latency (ms)", "Opponent Avg Latency (ms)", "Opponent Elimination", "Duration (s)",
        "Raw Snake 1", "Raw Snake 1 URL", "Raw S1 Elim", "Raw S1 Len", "Raw S1 Health", "Raw S1 Latency",
        "Raw Snake 2", "Raw Snake 2 URL", "Raw S2 Elim", "Raw S2 Len", "Raw S2 Health", "Raw S2 Latency",
        "Raw Winner", "Raw Outcome", "Primary Port Parity",
    ]
    rows[3] = {c: CellVal(h, style=3) for c, h in enumerate(headers, start=1)}

    for idx, rec in enumerate(records):
        r = 4 + idx
        z = idx % 2 == 1
        s_txt, s_int = (5 if z else 4), (7 if z else 6)
        s_dec1, s_dec2 = (11 if z else 10), (13 if z else 12)
        s_out = 14 if rec.primary_outcome == "Win" else (15 if rec.primary_outcome == "Loss" else 16)
        p1_cond = f'ISERROR(FIND("Baseline",S{r}))'

        rows[r] = {
            1: CellVal(rec.match_index, style=s_int, formula="ROW()-3"),
            2: CellVal(rec.configuration, style=s_txt),
            3: CellVal(rec.timestamp, style=s_txt),
            4: CellVal(rec.primary_name, style=s_txt, formula=f"IF({p1_cond},S{r},Y{r})", is_string_formula=True),
            5: CellVal(rec.primary_port, style=s_int, formula=f"VALUE(RIGHT(IF({p1_cond},T{r},Z{r}),4))"),
            6: CellVal(rec.opponent_name, style=s_txt, formula=f"IF({p1_cond},Y{r},S{r})", is_string_formula=True),
            7: CellVal(
                rec.primary_outcome,
                style=s_out,
                formula=f'IF(AF{r}="draw","Draw",IF(OR(AND({p1_cond},AF{r}="win_snake_1"),AND(NOT({p1_cond}),AF{r}="win_snake_2")),"Win","Loss"))',
                is_string_formula=True,
            ),
            8: CellVal(rec.win_flag, style=s_int, formula=f'IF(G{r}="Win",1,0)'),
            9: CellVal(rec.loss_flag, style=s_int, formula=f'IF(G{r}="Loss",1,0)'),
            10: CellVal(rec.draw_flag, style=s_int, formula=f'IF(G{r}="Draw",1,0)'),
            11: CellVal(rec.turns, style=s_int),
            12: CellVal(rec.primary_length, style=s_int, formula=f"IF({p1_cond},V{r},AB{r})"),
            13: CellVal(rec.primary_health, style=s_int, formula=f"IF({p1_cond},W{r},AC{r})"),
            14: CellVal(rec.primary_elimination, style=s_txt, formula=f"IF({p1_cond},U{r},AA{r})", is_string_formula=True),
            15: CellVal(round(rec.primary_latency_ms, 3), style=s_dec2, formula=f"IF({p1_cond},X{r},AD{r})"),
            16: CellVal(round(rec.opponent_latency_ms, 3), style=s_dec2, formula=f"IF({p1_cond},AD{r},X{r})"),
            17: CellVal(rec.opponent_elimination, style=s_txt, formula=f"IF({p1_cond},AA{r},U{r})", is_string_formula=True),
            18: CellVal(round(rec.duration_s, 3), style=s_dec1),
            19: CellVal(rec.raw_snake_1_name, style=s_txt),
            20: CellVal(rec.raw_snake_1_url, style=s_txt),
            21: CellVal(rec.raw_s1_elim, style=s_txt),
            22: CellVal(rec.raw_s1_len, style=s_int),
            23: CellVal(rec.raw_s1_health, style=s_int),
            24: CellVal(round(rec.raw_s1_lat, 3), style=s_dec2),
            25: CellVal(rec.raw_snake_2_name, style=s_txt),
            26: CellVal(rec.raw_snake_2_url, style=s_txt),
            27: CellVal(rec.raw_s2_elim, style=s_txt),
            28: CellVal(rec.raw_s2_len, style=s_int),
            29: CellVal(rec.raw_s2_health, style=s_int),
            30: CellVal(round(rec.raw_s2_lat, 3), style=s_dec2),
            31: CellVal(rec.raw_winner, style=s_txt),
            32: CellVal(rec.raw_outcome, style=s_txt),
            33: CellVal(
                "Even" if (rec.primary_port % 2 == 0) else "Odd",
                style=s_txt,
                formula=f'IF(MOD(E{r},2)=0,"Even","Odd")',
                is_string_formula=True,
            ),
        }

    last_r = 3 + len(records)
    tot_r = last_r + 1
    row_heights[tot_r] = 22.0
    n_rec = len(records)
    tot_w = sum(r.win_flag for r in records)
    tot_l = sum(r.loss_flag for r in records)
    tot_d = sum(r.draw_flag for r in records)
    rows[tot_r] = {
        1: CellVal("TOTAL / AVG", style=17),
        2: CellVal(n_rec, style=18, formula=f"COUNTA(B4:B{last_r})"),
        7: CellVal(round(tot_w / n_rec, 4), style=19, formula=f"IF(COUNTA(B4:B{last_r})>0,H{tot_r}/COUNTA(B4:B{last_r}),0)"),
        8: CellVal(tot_w, style=18, formula=f"SUM(H4:H{last_r})"),
        9: CellVal(tot_l, style=18, formula=f"SUM(I4:I{last_r})"),
        10: CellVal(tot_d, style=18, formula=f"SUM(J4:J{last_r})"),
        11: CellVal(round(sum(r.turns for r in records) / n_rec, 2), style=20, formula=f"AVERAGE(K4:K{last_r})"),
        12: CellVal(round(sum(r.primary_length for r in records) / n_rec, 2), style=20, formula=f"AVERAGE(L4:L{last_r})"),
        15: CellVal(round(sum(r.primary_latency_ms for r in records) / n_rec, 3), style=21, formula=f"AVERAGE(O4:O{last_r})"),
        16: CellVal(round(sum(r.opponent_latency_ms for r in records) / n_rec, 3), style=21, formula=f"AVERAGE(P4:P{last_r})"),
        18: CellVal(round(sum(r.duration_s for r in records) / n_rec, 2), style=20, formula=f"AVERAGE(R4:R{last_r})"),
    }
    for c in range(3, 34):
        if c not in rows[tot_r]:
            rows[tot_r][c] = CellVal("", style=17)

    col_widths = {
        1: 9.0, 2: 52.0, 3: 20.0, 4: 34.0, 5: 13.0, 6: 20.0, 7: 15.0, 8: 9.0, 9: 9.0, 10: 9.0,
        11: 9.0, 12: 14.0, 13: 14.0, 14: 22.0, 15: 17.0, 16: 18.0, 17: 22.0, 18: 12.0,
        19: 32.0, 20: 21.0, 21: 20.0, 22: 11.0, 23: 11.0, 24: 13.0,
        25: 32.0, 26: 21.0, 27: 20.0, 28: 11.0, 29: 11.0, 30: 13.0, 31: 32.0, 32: 14.0, 33: 15.0,
    }
    return render_worksheet_xml(
        rows=rows, col_widths=col_widths, row_heights=row_heights,
        merged_ranges=merged, shared_strings=shared_strings,
        freeze_row=3, auto_filter_ref=f"A3:AG{last_r}", has_drawing=False,
    )


def build_summary_sheet(
    summaries: List[ConfigSummary],
    matches_by_exp: Dict[str, List[MatchRecord]],
    shared_strings: SharedStrings,
) -> Tuple[str, Dict[str, Tuple[int, int]], ChartSpec]:
    rows: Dict[int, Dict[int, CellVal]] = {}
    row_heights: Dict[int, float] = {1: 28.0, 2: 20.0, 3: 34.0}
    merged = ["A1:V1", "A2:V2"]

    rows[1] = {1: CellVal("CLI MCTS Parameter Sweeps — Compiled Summary & A/B Comparisons", style=1)}
    for c in range(2, 23):
        rows[1][c] = CellVal("", style=1)
    rows[2] = {
        1: CellVal(
            "Every configuration includes all default parameters; all counts, win rates, even/odd port splits (:8080+2w vs :8081+2w), latencies, and eliminations are live formulas from Sweep Match sheets.",
            style=2,
        )
    }
    for c in range(2, 23):
        rows[2][c] = CellVal("", style=2)

    headers = [
        "Experiment", "Configuration (All Defaults Included)", "Opponent (All Defaults Included)",
        "A/B Comparison (Full Default Parameters)", "Games", "Wins", "Losses", "Draws", "Win Rate",
        "Even-Port Win Rate (:8080+2w)", "Odd-Port Win Rate (:8081+2w)", "Mean Turns", "Mean Final Length",
        "Primary Latency (ms)", "Baseline Latency (ms)", "End: Alive (Win)", "End: Head Collision",
        "End: Self Collision", "End: Wall Collision", "End: Body / Other / Unknown",
        "Elimination Breakdown Summary", "Short Config",
    ]
    rows[3] = {c: CellVal(h, style=3) for c, h in enumerate(headers, start=1)}

    exp_row_ranges: Dict[str, Tuple[int, int]] = {}
    subtotal_rows: List[int] = []
    cur_r = 4

    for exp_key, exp_label, match_sheet in EXPERIMENTS:
        exp_items = [s for s in summaries if s.experiment_key == exp_key]
        m_last = 3 + len(matches_by_exp[exp_key])
        ms_q = f"'{match_sheet}'"
        start_r = cur_r

        for idx, s in enumerate(exp_items):
            row_heights[cur_r] = 28.0
            z = idx % 2 == 1
            s_txt, s_int, s_pct = (5 if z else 4), (7 if z else 6), (9 if z else 8)
            s_dec1, s_dec2 = (11 if z else 10), (13 if z else 12)
            cfg_ref = f"B{cur_r}"
            ab_text = f"{s.configuration}  vs  {s.opponent}"
            elim_text = f"alive={s.elim_alive}, head={s.elim_head}, self={s.elim_self}, wall={s.elim_wall}, body={s.elim_other}"

            rows[cur_r] = {
                1: CellVal(s.experiment_label, style=s_txt),
                2: CellVal(s.configuration, style=s_txt),
                3: CellVal(s.opponent, style=s_txt),
                4: CellVal(ab_text, style=s_txt, formula=f'B{cur_r}&"  vs  "&C{cur_r}', is_string_formula=True),
                5: CellVal(s.games, style=s_int, formula=f"COUNTIF({ms_q}!$B$4:$B${m_last},{cfg_ref})"),
                6: CellVal(s.wins, style=s_int, formula=f"SUMIFS({ms_q}!$H$4:$H${m_last},{ms_q}!$B$4:$B${m_last},{cfg_ref})"),
                7: CellVal(s.losses, style=s_int, formula=f"SUMIFS({ms_q}!$I$4:$I${m_last},{ms_q}!$B$4:$B${m_last},{cfg_ref})"),
                8: CellVal(s.draws, style=s_int, formula=f"SUMIFS({ms_q}!$J$4:$J${m_last},{ms_q}!$B$4:$B${m_last},{cfg_ref})"),
                9: CellVal(round(s.win_rate, 4), style=s_pct, formula=f"IF(E{cur_r}>0,F{cur_r}/E{cur_r},0)"),
                10: CellVal(
                    round(s.port_8080_win_rate, 4),
                    style=s_pct,
                    formula=(
                        f'IF(COUNTIFS({ms_q}!$B$4:$B${m_last},{cfg_ref},{ms_q}!$AG$4:$AG${m_last},"Even")>0,'
                        f'SUMIFS({ms_q}!$H$4:$H${m_last},{ms_q}!$B$4:$B${m_last},{cfg_ref},{ms_q}!$AG$4:$AG${m_last},"Even")'
                        f'/COUNTIFS({ms_q}!$B$4:$B${m_last},{cfg_ref},{ms_q}!$AG$4:$AG${m_last},"Even"),0)'
                    ),
                ),
                11: CellVal(
                    round(s.port_8081_win_rate, 4),
                    style=s_pct,
                    formula=(
                        f'IF(COUNTIFS({ms_q}!$B$4:$B${m_last},{cfg_ref},{ms_q}!$AG$4:$AG${m_last},"Odd")>0,'
                        f'SUMIFS({ms_q}!$H$4:$H${m_last},{ms_q}!$B$4:$B${m_last},{cfg_ref},{ms_q}!$AG$4:$AG${m_last},"Odd")'
                        f'/COUNTIFS({ms_q}!$B$4:$B${m_last},{cfg_ref},{ms_q}!$AG$4:$AG${m_last},"Odd"),0)'
                    ),
                ),
                12: CellVal(round(s.mean_turns, 2), style=s_dec1, formula=f"AVERAGEIFS({ms_q}!$K$4:$K${m_last},{ms_q}!$B$4:$B${m_last},{cfg_ref})"),
                13: CellVal(round(s.mean_final_length, 2), style=s_dec1, formula=f"AVERAGEIFS({ms_q}!$L$4:$L${m_last},{ms_q}!$B$4:$B${m_last},{cfg_ref})"),
                14: CellVal(round(s.mean_primary_latency_ms, 3), style=s_dec2, formula=f"AVERAGEIFS({ms_q}!$O$4:$O${m_last},{ms_q}!$B$4:$B${m_last},{cfg_ref})"),
                15: CellVal(round(s.mean_opponent_latency_ms, 3), style=s_dec2, formula=f"AVERAGEIFS({ms_q}!$P$4:$P${m_last},{ms_q}!$B$4:$B${m_last},{cfg_ref})"),
                16: CellVal(s.elim_alive, style=s_int, formula=f'COUNTIFS({ms_q}!$B$4:$B${m_last},{cfg_ref},{ms_q}!$N$4:$N${m_last},"alive")'),
                17: CellVal(s.elim_head, style=s_int, formula=f'COUNTIFS({ms_q}!$B$4:$B${m_last},{cfg_ref},{ms_q}!$N$4:$N${m_last},"head-collision")'),
                18: CellVal(s.elim_self, style=s_int, formula=f'COUNTIFS({ms_q}!$B$4:$B${m_last},{cfg_ref},{ms_q}!$N$4:$N${m_last},"snake-self-collision")'),
                19: CellVal(s.elim_wall, style=s_int, formula=f'COUNTIFS({ms_q}!$B$4:$B${m_last},{cfg_ref},{ms_q}!$N$4:$N${m_last},"wall-collision")'),
                20: CellVal(
                    s.elim_other,
                    style=s_int,
                    formula=(
                        f'COUNTIFS({ms_q}!$B$4:$B${m_last},{cfg_ref},{ms_q}!$N$4:$N${m_last},"eliminated")'
                        f'+COUNTIFS({ms_q}!$B$4:$B${m_last},{cfg_ref},{ms_q}!$N$4:$N${m_last},"snake-collision")'
                        f'+COUNTIFS({ms_q}!$B$4:$B${m_last},{cfg_ref},{ms_q}!$N$4:$N${m_last},"out-of-health")'
                        f'+COUNTIFS({ms_q}!$B$4:$B${m_last},{cfg_ref},{ms_q}!$N$4:$N${m_last},"unknown")'
                    ),
                ),
                21: CellVal(
                    elim_text,
                    style=s_txt,
                    formula=f'"alive="&P{cur_r}&", head="&Q{cur_r}&", self="&R{cur_r}&", wall="&S{cur_r}&", body/other="&T{cur_r}',
                    is_string_formula=True,
                ),
                22: CellVal(s.short_configuration, style=s_txt),
            }
            cur_r += 1

        end_r = cur_r - 1
        exp_row_ranges[exp_key] = (start_r, end_r)
        sub_r = cur_r
        row_heights[sub_r] = 22.0
        sg = sum(x.games for x in exp_items)
        sw = sum(x.wins for x in exp_items)
        sl = sum(x.losses for x in exp_items)
        sd = sum(x.draws for x in exp_items)
        rows[sub_r] = {
            1: CellVal(f"{exp_label} Subtotal", style=17),
            2: CellVal(f"{len(exp_items)} configs", style=17, formula=f'COUNTA(B{start_r}:B{end_r})&" configs"', is_string_formula=True),
            3: CellVal(BASELINE_FULL_DEFAULTS, style=17),
            4: CellVal("", style=17),
            5: CellVal(sg, style=18, formula=f"SUM(E{start_r}:E{end_r})"),
            6: CellVal(sw, style=18, formula=f"SUM(F{start_r}:F{end_r})"),
            7: CellVal(sl, style=18, formula=f"SUM(G{start_r}:G{end_r})"),
            8: CellVal(sd, style=18, formula=f"SUM(H{start_r}:H{end_r})"),
            9: CellVal(round(sw / sg, 4), style=19, formula=f"IF(E{sub_r}>0,F{sub_r}/E{sub_r},0)"),
            10: CellVal(round(sum(x.port_8080_win_rate for x in exp_items) / len(exp_items), 4), style=19, formula=f"AVERAGE(J{start_r}:J{end_r})"),
            11: CellVal(round(sum(x.port_8081_win_rate for x in exp_items) / len(exp_items), 4), style=19, formula=f"AVERAGE(K{start_r}:K{end_r})"),
            12: CellVal(round(sum(x.mean_turns * x.games for x in exp_items) / sg, 2), style=20, formula=f"SUMPRODUCT(E{start_r}:E{end_r},L{start_r}:L{end_r})/E{sub_r}"),
            13: CellVal(round(sum(x.mean_final_length * x.games for x in exp_items) / sg, 2), style=20, formula=f"SUMPRODUCT(E{start_r}:E{end_r},M{start_r}:M{end_r})/E{sub_r}"),
            14: CellVal(round(sum(x.mean_primary_latency_ms * x.games for x in exp_items) / sg, 3), style=21, formula=f"SUMPRODUCT(E{start_r}:E{end_r},N{start_r}:N{end_r})/E{sub_r}"),
            15: CellVal(round(sum(x.mean_opponent_latency_ms * x.games for x in exp_items) / sg, 3), style=21, formula=f"SUMPRODUCT(E{start_r}:E{end_r},O{start_r}:O{end_r})/E{sub_r}"),
            16: CellVal(sum(x.elim_alive for x in exp_items), style=18, formula=f"SUM(P{start_r}:P{end_r})"),
            17: CellVal(sum(x.elim_head for x in exp_items), style=18, formula=f"SUM(Q{start_r}:Q{end_r})"),
            18: CellVal(sum(x.elim_self for x in exp_items), style=18, formula=f"SUM(R{start_r}:R{end_r})"),
            19: CellVal(sum(x.elim_wall for x in exp_items), style=18, formula=f"SUM(S{start_r}:S{end_r})"),
            20: CellVal(sum(x.elim_other for x in exp_items), style=18, formula=f"SUM(T{start_r}:T{end_r})"),
            21: CellVal("", style=17),
            22: CellVal("", style=17),
        }
        subtotal_rows.append(sub_r)
        cur_r += 1

    gt_r = cur_r
    row_heights[gt_r] = 24.0
    tg = sum(x.games for x in summaries)
    tw = sum(x.wins for x in summaries)
    sum_sub = lambda col: "+".join(f"{col}{r}" for r in subtotal_rows)
    avg_sub = lambda col: f"AVERAGE({','.join(f'{col}{r}' for r in subtotal_rows)})"
    w_sub = lambda col: f"({'+'.join(f'E{r}*{col}{r}' for r in subtotal_rows)})/E{gt_r}"

    rows[gt_r] = {
        1: CellVal("GRAND TOTAL", style=17),
        2: CellVal(f"{len(summaries)} configs", style=17, formula=f'({"+".join(f"COUNTA(B{exp_row_ranges[k][0]}:B{exp_row_ranges[k][1]})" for k, _, _ in EXPERIMENTS)})&" configs"', is_string_formula=True),
        3: CellVal(BASELINE_FULL_DEFAULTS, style=17),
        4: CellVal("", style=17),
        5: CellVal(tg, style=18, formula=sum_sub("E")),
        6: CellVal(tw, style=18, formula=sum_sub("F")),
        7: CellVal(sum(x.losses for x in summaries), style=18, formula=sum_sub("G")),
        8: CellVal(sum(x.draws for x in summaries), style=18, formula=sum_sub("H")),
        9: CellVal(round(tw / tg, 4), style=19, formula=f"IF(E{gt_r}>0,F{gt_r}/E{gt_r},0)"),
        10: CellVal(round(sum(x.port_8080_win_rate for x in summaries) / len(summaries), 4), style=19, formula=avg_sub("J")),
        11: CellVal(round(sum(x.port_8081_win_rate for x in summaries) / len(summaries), 4), style=19, formula=avg_sub("K")),
        12: CellVal(round(sum(x.mean_turns * x.games for x in summaries) / tg, 2), style=20, formula=w_sub("L")),
        13: CellVal(round(sum(x.mean_final_length * x.games for x in summaries) / tg, 2), style=20, formula=w_sub("M")),
        14: CellVal(round(sum(x.mean_primary_latency_ms * x.games for x in summaries) / tg, 3), style=21, formula=w_sub("N")),
        15: CellVal(round(sum(x.mean_opponent_latency_ms * x.games for x in summaries) / tg, 3), style=21, formula=w_sub("O")),
        16: CellVal(sum(x.elim_alive for x in summaries), style=18, formula=sum_sub("P")),
        17: CellVal(sum(x.elim_head for x in summaries), style=18, formula=sum_sub("Q")),
        18: CellVal(sum(x.elim_self for x in summaries), style=18, formula=sum_sub("R")),
        19: CellVal(sum(x.elim_wall for x in summaries), style=18, formula=sum_sub("S")),
        20: CellVal(sum(x.elim_other for x in summaries), style=18, formula=sum_sub("T")),
        21: CellVal("", style=17),
        22: CellVal("", style=17),
    }

    # Contiguous chart source table for Elimination Cause Breakdown
    elim_hdr_r = gt_r + 3
    rows[elim_hdr_r - 1] = {1: CellVal("Elimination Cause Breakdown by Configuration (Chart Source)", style=22)}
    elim_headers = ["Config Label", "Alive (Win)", "Head Collision", "Self Collision", "Wall Collision", "Body / Other / Unknown"]
    rows[elim_hdr_r] = {c: CellVal(h, style=3) for c, h in enumerate(elim_headers, start=1)}
    elim_start = elim_hdr_r + 1

    all_cfg_rows: List[Tuple[int, ConfigSummary]] = []
    for exp_key, _, _ in EXPERIMENTS:
        s_r, _ = exp_row_ranges[exp_key]
        for off, item in enumerate(x for x in summaries if x.experiment_key == exp_key):
            all_cfg_rows.append((s_r + off, item))

    for i, (src_r, item) in enumerate(all_cfg_rows):
        er = elim_start + i
        z = i % 2 == 1
        s_txt, s_int = (5 if z else 4), (7 if z else 6)
        rows[er] = {
            1: CellVal(f"{item.experiment_label}: {item.configuration}", style=s_txt, formula=f'A{src_r}&": "&B{src_r}', is_string_formula=True),
            2: CellVal(item.elim_alive, style=s_int, formula=f"P{src_r}"),
            3: CellVal(item.elim_head, style=s_int, formula=f"Q{src_r}"),
            4: CellVal(item.elim_self, style=s_int, formula=f"R{src_r}"),
            5: CellVal(item.elim_wall, style=s_int, formula=f"S{src_r}"),
            6: CellVal(item.elim_other, style=s_int, formula=f"T{src_r}"),
        }
    elim_end = elim_start + len(all_cfg_rows) - 1
    elim_cats = [f"{item.experiment_label}: {item.configuration}" for _, item in all_cfg_rows]

    elim_chart = ChartSpec(
        title="Sweep Outcomes & Elimination Causes (20 Games per Configuration)",
        chart_type="bar_stacked",
        y_axis_title="Games",
        y_num_fmt="#,##0",
        y_min=0,
        y_max=20,
        from_col=6,
        from_row=elim_hdr_r - 2,
        to_col=21,
        to_row=elim_hdr_r + 19,
        series=[
            ChartSeriesSpec("Alive (Win)", f"'Summary (All)'!$B${elim_hdr_r}", range_ref("Summary (All)", elim_start, 1, elim_end, 1), elim_cats, range_ref("Summary (All)", elim_start, 2, elim_end, 2), [float(x.elim_alive) for _, x in all_cfg_rows], ACCENT_EMERALD),
            ChartSeriesSpec("Head Collision", f"'Summary (All)'!$C${elim_hdr_r}", range_ref("Summary (All)", elim_start, 1, elim_end, 1), elim_cats, range_ref("Summary (All)", elim_start, 3, elim_end, 3), [float(x.elim_head) for _, x in all_cfg_rows], ACCENT_AMBER),
            ChartSeriesSpec("Self Collision", f"'Summary (All)'!$D${elim_hdr_r}", range_ref("Summary (All)", elim_start, 1, elim_end, 1), elim_cats, range_ref("Summary (All)", elim_start, 4, elim_end, 4), [float(x.elim_self) for _, x in all_cfg_rows], ACCENT_CORAL),
            ChartSeriesSpec("Wall Collision", f"'Summary (All)'!$E${elim_hdr_r}", range_ref("Summary (All)", elim_start, 1, elim_end, 1), elim_cats, range_ref("Summary (All)", elim_start, 5, elim_end, 5), [float(x.elim_wall) for _, x in all_cfg_rows], "7C3AED"),
            ChartSeriesSpec("Body / Other / Unknown", f"'Summary (All)'!$F${elim_hdr_r}", range_ref("Summary (All)", elim_start, 1, elim_end, 1), elim_cats, range_ref("Summary (All)", elim_start, 6, elim_end, 6), [float(x.elim_other) for _, x in all_cfg_rows], "64748B"),
        ],
    )

    col_widths = {
        1: 24.0, 2: 52.0, 3: 48.0, 4: 66.0, 5: 9.0, 6: 9.0, 7: 9.0, 8: 9.0,
        9: 12.0, 10: 17.0, 11: 17.0, 12: 12.0, 13: 15.0, 14: 17.0, 15: 17.0,
        16: 14.0, 17: 16.0, 18: 15.0, 19: 15.0, 20: 21.0, 21: 44.0, 22: 26.0,
    }
    sheet_xml = render_worksheet_xml(
        rows=rows, col_widths=col_widths, row_heights=row_heights,
        merged_ranges=merged, shared_strings=shared_strings,
        freeze_row=3, has_drawing=True,
    )
    return sheet_xml, exp_row_ranges, elim_chart


def build_overview_sheet(
    tournament: TournamentDataset,
    summaries: List[ConfigSummary],
    exp_row_ranges: Dict[str, Tuple[int, int]],
    shared_strings: SharedStrings,
) -> Tuple[str, List[ChartSpec]]:
    rows: Dict[int, Dict[int, CellVal]] = {}
    row_heights: Dict[int, float] = {1: 30.0, 2: 20.0, 3: 22.0, 4: 20.0, 5: 30.0, 7: 22.0, 8: 28.0}
    merged = [
        "A1:P1", "A2:P2",
        "A4:B4", "A5:B5", "C4:D4", "C5:D5", "E4:F4", "E5:F5",
        "G4:H4", "G5:H5", "I4:J4", "I5:J5", "K4:P4", "K5:P5",
        "A18:B18", "A19:B19", "C18:D18", "C19:D19", "E18:F18", "E19:F19",
        "G18:H18", "G19:H19", "I18:J18", "I19:J19", "K18:P18", "K19:P19",
    ]

    rows[1] = {1: CellVal("CLI MCTS Research — Tournament & Parameter Sweep Executive Dashboard", style=1)}
    for c in range(2, 17):
        rows[1][c] = CellVal("", style=1)
    rows[2] = {
        1: CellVal(
            f"Compiled {dt.date.today().isoformat()} | 100% live-formula derived from raw match logs | Includes 6-model Round-Robin Tournament & 3 Parameter Sweeps",
            style=2,
        )
    }
    for c in range(2, 17):
        rows[2][c] = CellVal("", style=2)

    ts_q = "'Tournament Standings'"
    th_q = "'Tournament H2H'"
    sum_q = "'Summary (All)'"

    # Section 1: Round-Robin Tournament KPIs (rows 3-5)
    rows[3] = {1: CellVal("1. 6-Model Round-Robin Tournament Overview", style=22)}
    t_matches_n = len(tournament.matches)
    t_sig_n = sum(1 for h in tournament.h2h if h.binomial_p_value < 0.05)
    top_st = tournament.standings[0]
    t_leader_str = f"{top_st.meta.full_defaults_label} ({top_st.score_rate*100:.1f}% score)"
    t_kpis = [
        (1, 2, "Contestant Models", len(tournament.standings), 24, f"COUNTA({ts_q}!A4:A9)", False),
        (3, 4, "Tournament Matches", t_matches_n, 24, f"{ts_q}!E10/2", False),
        (5, 6, "H2H A/B Pairings", len(tournament.h2h), 24, f"COUNTA({th_q}!A4:A18)", False),
        (7, 8, "Sig. H2H Pairs (p<0.05)", f"{t_sig_n} / {len(tournament.h2h)}", 26, f'COUNTIF({th_q}!P4:P18,"<0.05")&" / "&COUNTA({th_q}!A4:A18)', True),
        (9, 10, "Top Score Rate", round(top_st.score_rate, 4), 25, f"MAX({ts_q}!K4:K9)", False),
        (11, 16, "Tournament Leader (All Defaults)", t_leader_str, 26, f'INDEX({ts_q}!C4:C9,MATCH(MAX({ts_q}!K4:K9),{ts_q}!K4:K9,0))&" ("&TEXT(MAX({ts_q}!K4:K9),"0.0%")&" score)"', True),
    ]
    rows[4], rows[5] = {}, {}
    for c1, c2, lbl, val, st, fml, is_sf in t_kpis:
        rows[4][c1] = CellVal(lbl, style=23)
        rows[5][c1] = CellVal(val, style=st, formula=fml, is_string_formula=is_sf)
        for c in range(c1 + 1, c2 + 1):
            rows[4][c] = CellVal("", style=23)
            rows[5][c] = CellVal("", style=st)

    # Compact Round-Robin Leaderboard (rows 7-14)
    rows[7] = {1: CellVal("Round-Robin Final Standings Leaderboard (Linked to Tournament Standings)", style=22)}
    lb_headers = [
        (1, 1, "Rank"), (2, 7, "Model Configuration (All Default Parameters)"),
        (8, 8, "Games"), (9, 9, "W-L-D"), (10, 10, "Win %"), (11, 11, "Score %"),
        (12, 12, "Converged Elo"), (13, 13, "vs Baseline"), (14, 14, "vs Random"),
        (15, 15, "Latency (ms)"), (16, 16, "Mean Len"),
    ]
    rows[8] = {}
    for c1, c2, h in lb_headers:
        if c2 > c1:
            merged.append(f"{col_letter(c1)}8:{col_letter(c2)}8")
        rows[8][c1] = CellVal(h, style=3)
        for c in range(c1 + 1, c2 + 1):
            rows[8][c] = CellVal("", style=3)

    for idx, st in enumerate(tournament.standings):
        rr = 9 + idx
        sr = 4 + idx
        row_heights[rr] = 26.0
        z = idx % 2 == 1
        s_txt, s_int, s_pct, s_dec1, s_dec2 = (5 if z else 4), (7 if z else 6), (9 if z else 8), (11 if z else 10), (13 if z else 12)
        rows[rr] = {}
        wld_str = f"{st.wins}-{st.losses}-{st.draws}"
        cells = [
            (1, 1, st.rank, s_int, f"{ts_q}!D{sr}", False),
            (2, 7, st.meta.full_defaults_label, s_txt, f"{ts_q}!C{sr}", True),
            (8, 8, st.games, s_int, f"{ts_q}!E{sr}", False),
            (9, 9, wld_str, s_txt, f'{ts_q}!F{sr}&"-"&{ts_q}!G{sr}&"-"&{ts_q}!H{sr}', True),
            (10, 10, round(st.win_rate, 4), s_pct, f"{ts_q}!J{sr}", False),
            (11, 11, round(st.score_rate, 4), s_pct, f"{ts_q}!K{sr}", False),
            (12, 12, round(st.elo, 1), s_dec1, f"{ts_q}!L{sr}", False),
            (13, 13, "—" if st.meta.key == "baseline" else round(st.vs_baseline, 4), s_txt if st.meta.key == "baseline" else s_pct, f"{ts_q}!M{sr}", st.meta.key == "baseline"),
            (14, 14, "—" if st.meta.key == "random" else round(st.vs_random, 4), s_txt if st.meta.key == "random" else s_pct, f"{ts_q}!N{sr}", st.meta.key == "random"),
            (15, 15, round(st.mean_latency_ms, 2), s_dec2, f"{ts_q}!Q{sr}", False),
            (16, 16, round(st.mean_final_length, 2), s_dec1, f"{ts_q}!P{sr}", False),
        ]
        for c1, c2, v, cst, fml, is_sf in cells:
            if c2 > c1:
                merged.append(f"{col_letter(c1)}{rr}:{col_letter(c2)}{rr}")
            rows[rr][c1] = CellVal(v, style=cst, formula=fml, is_string_formula=is_sf)
            for c in range(c1 + 1, c2 + 1):
                rows[rr][c] = CellVal("", style=cst)

    # Section 2: Parameter Sweep KPIs (rows 17-19) & Best-per-Experiment table (rows 21-25)
    # Cross-experiment table lives at rows 108..122 (headers at 107)
    ref_hdr_r = 107
    ref_start = 108
    ref_end = ref_start + len(summaries) - 1

    rows[17] = {1: CellVal("2. Controlled Parameter Sweep Experiments Overview (vs. Baseline MCTS)", style=22)}
    row_heights[17] = 22.0
    row_heights[18] = 20.0
    row_heights[19] = 30.0
    row_heights[21] = 22.0
    row_heights[22] = 28.0

    gt_row = max(r for _, r in exp_row_ranges.values()) + 2
    tot_g = sum(s.games for s in summaries)
    tot_w = sum(s.wins for s in summaries)
    tot_l = sum(s.losses for s in summaries)
    tot_d = sum(s.draws for s in summaries)
    best_cfg = max(summaries, key=lambda s: s.win_rate)

    s_kpis = [
        (1, 2, "Sweep Configurations", len(summaries), 24, f"COUNTA(A{ref_start}:A{ref_end})", False),
        (3, 4, "Total Sweep Matches", tot_g, 24, f"{sum_q}!E{gt_row}", False),
        (5, 6, "Primary Sweep Wins", tot_w, 24, f"{sum_q}!F{gt_row}", False),
        (7, 8, "Sweep Losses / Draws", f"{tot_l}L / {tot_d}D", 26, f'{sum_q}!G{gt_row}&"L / "&{sum_q}!H{gt_row}&"D"', True),
        (9, 10, "Overall Sweep Win Rate", round(tot_w / tot_g, 4), 25, f"{sum_q}!I{gt_row}", False),
        (11, 16, "Top Sweep Configuration (All Defaults)", f"{best_cfg.experiment_label}: {best_cfg.configuration} ({best_cfg.win_rate*100:.1f}%)", 26, f'INDEX(A{ref_start}:A{ref_end},MATCH(MAX(D{ref_start}:D{ref_end}),D{ref_start}:D{ref_end},0))&" ("&TEXT(MAX(D{ref_start}:D{ref_end}),"0.0%")&")"', True),
    ]
    rows[18], rows[19] = {}, {}
    for c1, c2, lbl, val, st, fml, is_sf in s_kpis:
        rows[18][c1] = CellVal(lbl, style=23)
        rows[19][c1] = CellVal(val, style=st, formula=fml, is_string_formula=is_sf)
        for c in range(c1 + 1, c2 + 1):
            rows[18][c] = CellVal("", style=23)
            rows[19][c] = CellVal("", style=st)

    rows[21] = {1: CellVal("Best Configuration & Sweep Range by Experiment (100% Formula-Derived)", style=22)}
    sw_headers = [
        (1, 2, "Experiment"), (3, 3, "Sweep Configs"), (4, 4, "Games"),
        (5, 8, "Best Configuration (All Defaults)"), (9, 9, "Best Win %"), (10, 10, "Lowest Win %"),
        (11, 11, "Primary Lat (ms)"), (12, 12, "Base Lat (ms)"), (13, 16, "Derived Summary Finding"),
    ]
    rows[22] = {}
    for c1, c2, h in sw_headers:
        if c2 > c1:
            merged.append(f"{col_letter(c1)}22:{col_letter(c2)}22")
        rows[22][c1] = CellVal(h, style=3)
        for c in range(c1 + 1, c2 + 1):
            rows[22][c] = CellVal("", style=3)

    for idx, (exp_key, exp_label, _) in enumerate(EXPERIMENTS):
        r = 23 + idx
        row_heights[r] = 30.0
        exp_items = [s for s in summaries if s.experiment_key == exp_key]
        best = max(exp_items, key=lambda x: x.win_rate)
        worst = min(exp_items, key=lambda x: x.win_rate)
        s_r, e_r = exp_row_ranges[exp_key]
        sub_r = e_r + 1
        avg_p = sum(x.mean_primary_latency_ms for x in exp_items) / len(exp_items)
        avg_o = sum(x.mean_opponent_latency_ms for x in exp_items) / len(exp_items)
        finding_val = (
            f"Best: {best.configuration} ({best.win_rate*100:.1f}%) vs "
            f"low {worst.win_rate*100:.1f}%; avg latency {avg_p:.1f} vs {avg_o:.1f} ms"
        )
        finding_formula = (
            f'"Best: "&E{r}&" ("&TEXT(I{r},"0.0%")&") vs low "&TEXT(J{r},"0.0%")'
            f'&"; avg latency "&TEXT(K{r},"0.0")&" vs "&TEXT(L{r},"0.0")&" ms"'
        )
        z = idx % 2 == 1
        s_txt, s_int, s_pct, s_dec2 = (5 if z else 4), (7 if z else 6), (9 if z else 8), (13 if z else 12)
        rows[r] = {}
        vals = [
            (1, 2, exp_label, s_txt, None, False),
            (3, 3, len(exp_items), s_int, f"COUNTA({sum_q}!B{s_r}:B{e_r})", False),
            (4, 4, sum(x.games for x in exp_items), s_int, f"{sum_q}!E{sub_r}", False),
            (5, 8, best.configuration, s_txt, f"INDEX({sum_q}!B{s_r}:B{e_r},MATCH(MAX({sum_q}!I{s_r}:I{e_r}),{sum_q}!I{s_r}:I{e_r},0))", True),
            (9, 9, round(best.win_rate, 4), s_pct, f"MAX({sum_q}!I{s_r}:I{e_r})", False),
            (10, 10, round(worst.win_rate, 4), s_pct, f"MIN({sum_q}!I{s_r}:I{e_r})", False),
            (11, 11, round(avg_p, 2), s_dec2, f"{sum_q}!N{sub_r}", False),
            (12, 12, round(avg_o, 2), s_dec2, f"{sum_q}!O{sub_r}", False),
            (13, 16, finding_val, s_txt, finding_formula, True),
        ]
        for c1, c2, v, st, fml, is_sf in vals:
            if c2 > c1:
                merged.append(f"{col_letter(c1)}{r}:{col_letter(c2)}{r}")
            rows[r][c1] = CellVal(v, style=st, formula=fml, is_string_formula=is_sf)
            for c in range(c1 + 1, c2 + 1):
                rows[r][c] = CellVal("", style=st)

    rows[27] = {1: CellVal("3. Tournament & Parameter Sweep Visual Charts", style=22)}
    row_heights[27] = 22.0

    # Contiguous Cross-Experiment Reference Table at rows 106..122
    rows[ref_hdr_r - 1] = {1: CellVal("Cross-Experiment Normalized Sweep Table (Linked to Summary Sheet)", style=22)}
    ref_headers = [
        "Label", "Experiment", "Configuration (All Defaults)", "Win Rate",
        "Primary Latency (ms)", "Baseline Latency (ms)", "Mean Turns", "Mean Final Length",
    ]
    rows[ref_hdr_r] = {c: CellVal(h, style=3) for c, h in enumerate(ref_headers, start=1)}
    row_map: List[Tuple[int, ConfigSummary]] = []
    for exp_key, _, _ in EXPERIMENTS:
        s_r, _ = exp_row_ranges[exp_key]
        for off, item in enumerate(x for x in summaries if x.experiment_key == exp_key):
            row_map.append((s_r + off, item))

    for i, (src_r, item) in enumerate(row_map):
        rr = ref_start + i
        z = i % 2 == 1
        s_txt, s_pct, s_dec1, s_dec2 = (5 if z else 4), (9 if z else 8), (11 if z else 10), (13 if z else 12)
        rows[rr] = {
            1: CellVal(f"{item.experiment_label}: {item.short_configuration}", style=s_txt, formula=f'{sum_q}!A{src_r}&": "&{sum_q}!B{src_r}', is_string_formula=True),
            2: CellVal(item.experiment_label, style=s_txt, formula=f"{sum_q}!A{src_r}", is_string_formula=True),
            3: CellVal(item.configuration, style=s_txt, formula=f"{sum_q}!B{src_r}", is_string_formula=True),
            4: CellVal(round(item.win_rate, 4), style=s_pct, formula=f"{sum_q}!I{src_r}"),
            5: CellVal(round(item.mean_primary_latency_ms, 3), style=s_dec2, formula=f"{sum_q}!N{src_r}"),
            6: CellVal(round(item.mean_opponent_latency_ms, 3), style=s_dec2, formula=f"{sum_q}!O{src_r}"),
            7: CellVal(round(item.mean_turns, 2), style=s_dec1, formula=f"{sum_q}!L{src_r}"),
            8: CellVal(round(item.mean_final_length, 2), style=s_dec1, formula=f"{sum_q}!M{src_r}"),
        }
    ref_cats = [f"{item.experiment_label}: {item.short_configuration}" for _, item in row_map]

    # Build the 8 native charts (rows 28..103, 2x4 grid)
    t_cats = [s.meta.short_label for s in tournament.standings]
    sb_s, sb_e = exp_row_ranges["search_budget"]
    uc_s, uc_e = exp_row_ranges["ucb1_tree"]
    eg_s, eg_e = exp_row_ranges["epsilon_greedy"]
    sb_items = [s for s in summaries if s.experiment_key == "search_budget"]
    uc_items = [s for s in summaries if s.experiment_key == "ucb1_tree"]
    eg_items = [s for s in summaries if s.experiment_key == "epsilon_greedy"]

    def sweep_win_chart(title: str, s_r: int, e_r: int, items: List[ConfigSummary], fc: int, fr: int, tc: int, tr: int) -> ChartSpec:
        cats = [x.configuration for x in items]
        return ChartSpec(
            title=title, chart_type="bar_clustered", y_axis_title="Win Rate (%)", y_num_fmt="0%",
            y_min=0.0, y_max=1.0, from_col=fc, from_row=fr, to_col=tc, to_row=tr,
            series=[
                ChartSeriesSpec("Overall Win Rate", f"{sum_q}!$I$3", range_ref("Summary (All)", s_r, 2, e_r, 2), cats, range_ref("Summary (All)", s_r, 9, e_r, 9), [round(x.win_rate, 4) for x in items], ACCENT_BLUE),
                ChartSeriesSpec("Even-Port Win Rate (:8080+2w)", f"{sum_q}!$J$3", range_ref("Summary (All)", s_r, 2, e_r, 2), cats, range_ref("Summary (All)", s_r, 10, e_r, 10), [round(x.port_8080_win_rate, 4) for x in items], ACCENT_TEAL),
                ChartSeriesSpec("Odd-Port Win Rate (:8081+2w)", f"{sum_q}!$K$3", range_ref("Summary (All)", s_r, 2, e_r, 2), cats, range_ref("Summary (All)", s_r, 11, e_r, 11), [round(x.port_8081_win_rate, 4) for x in items], ACCENT_AMBER),
            ],
        )

    charts: List[ChartSpec] = [
        # Row 1: Round-Robin Score/Win% & Round-Robin Mean Latency
        ChartSpec(
            title="Round-Robin Tournament — Win % & Score % (400 Games / Model)",
            chart_type="bar_clustered", y_axis_title="Rate (%)", y_num_fmt="0%", y_min=0.0, y_max=1.0,
            from_col=0, from_row=27, to_col=8, to_row=45,
            series=[
                ChartSeriesSpec("Score % (W + 0.5D)", f"{ts_q}!$K$3", range_ref("Tournament Standings", 4, 2, 9, 2), t_cats, range_ref("Tournament Standings", 4, 11, 9, 11), [round(s.score_rate, 4) for s in tournament.standings], ACCENT_BLUE),
                ChartSeriesSpec("Win %", f"{ts_q}!$J$3", range_ref("Tournament Standings", 4, 2, 9, 2), t_cats, range_ref("Tournament Standings", 4, 10, 9, 10), [round(s.win_rate, 4) for s in tournament.standings], ACCENT_TEAL),
                ChartSeriesSpec("vs Baseline Win %", f"{ts_q}!$M$3", range_ref("Tournament Standings", 4, 2, 9, 2), t_cats, range_ref("Tournament Standings", 4, 13, 9, 13), [round(s.vs_baseline, 4) for s in tournament.standings], ACCENT_AMBER),
            ],
        ),
        ChartSpec(
            title="Round-Robin Tournament — Mean Move Latency (ms) per Model",
            chart_type="bar_clustered", y_axis_title="Avg Latency (ms)", y_num_fmt="0.0", y_min=0.0,
            from_col=8, from_row=27, to_col=16, to_row=45,
            series=[
                ChartSeriesSpec("Mean Latency (ms)", f"{ts_q}!$Q$3", range_ref("Tournament Standings", 4, 2, 9, 2), t_cats, range_ref("Tournament Standings", 4, 17, 9, 17), [round(s.mean_latency_ms, 2) for s in tournament.standings], ACCENT_INDIGO),
            ],
        ),
        # Row 2: Search Budget Win Rate & Search Budget Latency
        sweep_win_chart("Search Budget Sweep — Win Rate Overall & by Port", sb_s, sb_e, sb_items, 0, 46, 8, 64),
        ChartSpec(
            title="Search Budget Sweep — Mean Latency vs. Baseline (ms)",
            chart_type="bar_clustered", y_axis_title="Avg Latency (ms)", y_num_fmt="0.0", y_min=0.0,
            from_col=8, from_row=46, to_col=16, to_row=64,
            series=[
                ChartSeriesSpec("Primary Latency (ms)", f"{sum_q}!$N$3", range_ref("Summary (All)", sb_s, 2, sb_e, 2), [x.configuration for x in sb_items], range_ref("Summary (All)", sb_s, 14, sb_e, 14), [round(x.mean_primary_latency_ms, 3) for x in sb_items], ACCENT_INDIGO),
                ChartSeriesSpec("Baseline Latency (ms)", f"{sum_q}!$O$3", range_ref("Summary (All)", sb_s, 2, sb_e, 2), [x.configuration for x in sb_items], range_ref("Summary (All)", sb_s, 15, sb_e, 15), [round(x.mean_opponent_latency_ms, 3) for x in sb_items], "94A3B8"),
            ],
        ),
        # Row 3: UCB1 Tree Win Rate & Epsilon-Greedy Win Rate
        sweep_win_chart("UCB1 Tree Sweep — Win Rate Overall & by Port", uc_s, uc_e, uc_items, 0, 65, 8, 83),
        sweep_win_chart("Epsilon-Greedy Rollout Sweep — Win Rate Overall & by Port", eg_s, eg_e, eg_items, 8, 65, 16, 83),
        # Row 4: Cross-Experiment Latency & Mean Turns / Final Length
        ChartSpec(
            title="All Sweep Configs — Primary vs. Baseline Latency (ms)",
            chart_type="bar_clustered", y_axis_title="Avg Latency (ms)", y_num_fmt="0", y_min=0.0,
            from_col=0, from_row=84, to_col=8, to_row=102,
            series=[
                ChartSeriesSpec("Primary Latency (ms)", f"'Overview & Charts'!$E${ref_hdr_r}", range_ref("Overview & Charts", ref_start, 1, ref_end, 1), ref_cats, range_ref("Overview & Charts", ref_start, 5, ref_end, 5), [round(item.mean_primary_latency_ms, 3) for _, item in row_map], ACCENT_INDIGO),
                ChartSeriesSpec("Baseline Latency (ms)", f"'Overview & Charts'!$F${ref_hdr_r}", range_ref("Overview & Charts", ref_start, 1, ref_end, 1), ref_cats, range_ref("Overview & Charts", ref_start, 6, ref_end, 6), [round(item.mean_opponent_latency_ms, 3) for _, item in row_map], "94A3B8"),
            ],
        ),
        ChartSpec(
            title="All Sweep Configs — Mean Turns & Final Snake Length",
            chart_type="line", y_axis_title="Turns / Length", y_num_fmt="0", y_min=0.0,
            from_col=8, from_row=84, to_col=16, to_row=102,
            series=[
                ChartSeriesSpec("Mean Turns", f"'Overview & Charts'!$G${ref_hdr_r}", range_ref("Overview & Charts", ref_start, 1, ref_end, 1), ref_cats, range_ref("Overview & Charts", ref_start, 7, ref_end, 7), [round(item.mean_turns, 2) for _, item in row_map], ACCENT_BLUE),
                ChartSeriesSpec("Mean Final Length", f"'Overview & Charts'!$H${ref_hdr_r}", range_ref("Overview & Charts", ref_start, 1, ref_end, 1), ref_cats, range_ref("Overview & Charts", ref_start, 8, ref_end, 8), [round(item.mean_final_length, 2) for _, item in row_map], ACCENT_EMERALD),
            ],
        ),
    ]

    col_widths = {
        1: 22.0, 2: 26.0, 3: 13.0, 4: 11.0, 5: 13.0, 6: 13.0, 7: 13.0, 8: 13.0,
        9: 14.0, 10: 13.0, 11: 13.0, 12: 14.0, 13: 14.0, 14: 14.0, 15: 16.0, 16: 22.0,
    }
    sheet_xml = render_worksheet_xml(
        rows=rows, col_widths=col_widths, row_heights=row_heights,
        merged_ranges=merged, shared_strings=shared_strings,
        freeze_row=0, has_drawing=True,
    )
    return sheet_xml, charts


def build_paper_tables_sheet(
    tournament: TournamentDataset,
    summaries: List[ConfigSummary],
    exp_row_ranges: Dict[str, Tuple[int, int]],
    shared_strings: SharedStrings,
) -> str:
    """
    Reproduce both reference publication-style tables on the first tab,
    with 100% live Excel formulas referencing Summary (All) and Tournament Standings.
      - Table 1 (rows 2..9, cols A..D): MCTS Full View Experiment Results
      - Table 2 (rows 12..21, cols A..G): Tournament results (ranked 1..6)
    """
    rows: Dict[int, Dict[int, CellVal]] = {}
    row_heights: Dict[int, float] = {
        1: 12.0,
        2: 34.0,  # Exp headers
        3: 22.0,
        4: 22.0,
        5: 34.0,  # Best Configuration
        6: 22.0,
        7: 22.0,
        8: 26.0,
        9: 30.0,  # Caption
        10: 28.0,  # Footnote
        11: 14.0,
        12: 26.0,  # "Tournament results" title
        13: 24.0,  # Snake headers
        14: 66.0,  # Config row
        15: 22.0,  # W-L-D
        16: 22.0,  # Points
        17: 24.0,  # Win Rate (%)
        18: 22.0,  # Avg Turns
        19: 26.0,  # Avg Final Length
        20: 26.0,  # Avg Latency (ms)
        21: 26.0,  # Max Latency (ms)
        22: 26.0,  # Footnote
    }
    merged = ["A9:D9", "A10:G10", "A12:G12", "A22:G22"]

    sum_q = "'Summary (All)'"
    ts_q = "'Tournament Standings'"

    # --- TABLE 1: Experiment Results (matching image_a34b5fae.png) ---
    rows[2] = {
        1: CellVal("Experiment", style=31),
        2: CellVal("Search Budget", style=30),
        3: CellVal("UCB1 Tree", style=30),
        4: CellVal("Epsilon-Greedy Rollout", style=30),
    }
    t1_labels = [
        (3, "Sweep Configs"),
        (4, "Games"),
        (5, "Best Configuration"),
        (6, "Best Win Rate"),
        (7, "Lowest Win Rate"),
        (8, "Mean Primary Latency (ms)"),
    ]
    for r_idx, lbl in t1_labels:
        rows[r_idx] = {1: CellVal(lbl, style=32)}

    for col_offset, (exp_key, _, _) in enumerate(EXPERIMENTS):
        c = 2 + col_offset
        s_r, e_r = exp_row_ranges[exp_key]
        sub_r = e_r + 1
        exp_items = [s for s in summaries if s.experiment_key == exp_key]
        best = max(exp_items, key=lambda x: x.win_rate)
        worst = min(exp_items, key=lambda x: x.win_rate)
        tot_g = sum(x.games for x in exp_items)
        mean_lat = sum(x.mean_primary_latency_ms * x.games for x in exp_items) / tot_g if tot_g else 0.0

        rows[3][c] = CellVal(len(exp_items), style=34, formula=f"COUNTA({sum_q}!B{s_r}:B{e_r})")
        rows[4][c] = CellVal(tot_g, style=34, formula=f"{sum_q}!E{sub_r}")
        rows[5][c] = CellVal(
            best.short_configuration,
            style=33,
            formula=f"INDEX({sum_q}!V{s_r}:V{e_r},MATCH(MAX({sum_q}!I{s_r}:I{e_r}),{sum_q}!I{s_r}:I{e_r},0))",
            is_string_formula=True,
        )
        rows[6][c] = CellVal(round(best.win_rate, 4), style=35, formula=f"MAX({sum_q}!I{s_r}:I{e_r})")
        rows[7][c] = CellVal(round(worst.win_rate, 4), style=35, formula=f"MIN({sum_q}!I{s_r}:I{e_r})")
        rows[8][c] = CellVal(round(mean_lat, 2), style=37, formula=f"{sum_q}!N{sub_r}")

    rows[9] = {1: CellVal("TABLE IV\nMCTS FULL VIEW EXPERIMENT RESULTS", style=38)}
    rows[10] = {
        1: CellVal(
            "Note: Search Budget had a 3-way tie at 95.0% (19/20 wins) for N=10, N=50, and N=100 uncapped "
            "(N=1000 uncapped had 17 timeouts at 500.0 ms and 3 turns=0 draws at 0.0 ms, yielding 425.00 ms). "
            "All values are live formulas from 'Summary (All)'.",
            style=39,
        )
    }

    # --- TABLE 2: Tournament results (matching image_93f2b181.png) ---
    rows[12] = {1: CellVal("Tournament results", style=29)}
    rows[13] = {1: CellVal("Snake", style=31)}
    t2_labels = [
        (14, "Config"),
        (15, "W-L-D"),
        (16, "Points"),
        (17, "Win Rate (%)"),
        (18, "Avg Turns"),
        (19, "Avg Final Length"),
        (20, "Avg Latency (ms)"),
        (21, "Max Latency (ms)"),
    ]
    for r_idx, lbl in t2_labels:
        rows[r_idx] = {1: CellVal(lbl, style=32)}

    for idx, st in enumerate(tournament.standings):
        c = 2 + idx
        sr = 4 + idx
        wld_str = f"{st.wins}-{st.losses}-{st.draws}"
        rows[13][c] = CellVal(st.meta.table_name, style=30)
        rows[14][c] = CellVal(st.meta.table_config_label, style=33)
        rows[15][c] = CellVal(
            wld_str,
            style=33,
            formula=f'{ts_q}!F{sr}&"-"&{ts_q}!G{sr}&"-"&{ts_q}!H{sr}',
            is_string_formula=True,
        )
        rows[16][c] = CellVal(round(st.points, 1), style=34 if st.points == int(st.points) else 36, formula=f"{ts_q}!I{sr}")
        rows[17][c] = CellVal(round(st.win_rate, 4), style=35, formula=f"{ts_q}!J{sr}")
        rows[18][c] = CellVal(round(st.mean_turns, 1), style=36, formula=f"{ts_q}!O{sr}")
        rows[19][c] = CellVal(round(st.mean_final_length, 1), style=36, formula=f"{ts_q}!P{sr}")
        rows[20][c] = CellVal(round(st.mean_latency_ms, 1), style=36, formula=f"{ts_q}!Q{sr}")
        rows[21][c] = CellVal(round(st.max_latency_ms, 1), style=36, formula=f"{ts_q}!R{sr}")

    rows[22] = {
        1: CellVal(
            "Note: All numeric rows are live formulas linked to 'Tournament Standings' (1,200 Round-Robin games, 400 games/model). "
            "Max Latency (ms) reports the maximum per-game average move latency logged in 'Tournament Matches' across all 400 games.",
            style=39,
        )
    }

    col_widths = {
        1: 24.0,
        2: 24.0,
        3: 24.0,
        4: 24.0,
        5: 22.0,
        6: 22.0,
        7: 20.0,
    }
    return render_worksheet_xml(
        rows=rows,
        col_widths=col_widths,
        row_heights=row_heights,
        merged_ranges=merged,
        shared_strings=shared_strings,
        freeze_row=0,
        has_drawing=False,
    )


def write_xlsx(
    output_path: Path,
    tournament: TournamentDataset,
    summaries: List[ConfigSummary],
    matches_by_exp: Dict[str, List[MatchRecord]],
) -> int:
    shared_strings = SharedStrings()
    styles_xml = build_styles_xml()

    sweep_match_sheets = [
        (sheet_name, build_matches_sheet(exp_label, matches_by_exp[exp_key], shared_strings))
        for exp_key, exp_label, sheet_name in EXPERIMENTS
    ]
    summary_xml, exp_row_ranges, elim_chart = build_summary_sheet(summaries, matches_by_exp, shared_strings)
    t_matches_xml = build_tournament_matches_sheet(tournament, shared_strings)
    t_h2h_xml, t_h2h_chart = build_tournament_h2h_sheet(tournament, shared_strings)
    t_standings_xml, t_standings_charts = build_tournament_standings_sheet(tournament, shared_strings)
    overview_xml, overview_charts = build_overview_sheet(tournament, summaries, exp_row_ranges, shared_strings)
    paper_tables_xml = build_paper_tables_sheet(tournament, summaries, exp_row_ranges, shared_strings)

    sheets: List[Tuple[str, str]] = [
        ("Summary Tables", paper_tables_xml),
        ("Overview & Charts", overview_xml),
        ("Tournament Standings", t_standings_xml),
        ("Tournament H2H", t_h2h_xml),
        ("Tournament Matches", t_matches_xml),
        ("Summary (All)", summary_xml),
        *sweep_match_sheets,
    ]
    sheet_drawings: Dict[int, List[ChartSpec]] = {
        2: overview_charts,
        3: t_standings_charts,
        4: [t_h2h_chart],
        6: [elim_chart],
    }
    return package_xlsx(output_path, sheets, sheet_drawings, shared_strings, styles_xml)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compile CLI MCTS Tournament & Sweep CSV results into an Excel workbook (.xlsx) with native graphs."
    )
    parser.add_argument("--input-dir", type=Path, default=None)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH)
    args = parser.parse_args()

    search_dirs = (
        [args.input_dir.resolve()]
        if args.input_dir is not None
        else [ROOT_DIR / "public" / "assets" / "aistudio", ROOT_DIR / "logs"]
    )
    csv_pairs = find_latest_csv_pairs(search_dirs)
    summaries, matches_by_exp = load_experiment_data(csv_pairs)
    tournament = load_tournament_data(search_dirs)
    n_charts = write_xlsx(args.output.resolve(), tournament, summaries, matches_by_exp)

    total_sweep = sum(len(v) for v in matches_by_exp.values())
    print(
        f"Wrote {args.output} ({len(tournament.matches)} tournament matches, "
        f"{len(summaries)} sweep configs / {total_sweep} sweep matches, {n_charts} native charts)."
    )


if __name__ == "__main__":
    main()
