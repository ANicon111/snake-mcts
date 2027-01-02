"""
Tournament data loading and OOXML sheet builders for the 6-model Round-Robin
tournament (1,200 games, 15 H2H matchups, 400 games/model).

Every derived metric (counts, win/score %, port-split %, latency, turns,
exact binomial p-value, 6x6 matrix, and 20-step Bradley-Terry MM Elo) is
computed via live Excel formulas referencing raw match rows or other derived
cells.
"""

from __future__ import annotations

import csv
import glob
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

from xlsx_ooxml import (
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
    col_letter,
    range_ref,
    render_worksheet_xml,
)


@dataclass(frozen=True)
class ContestantMeta:
    key: str
    raw_name: str
    short_label: str
    table_name: str
    table_config_label: str
    full_defaults_label: str


# Canonical order on Tournament Standings: ranked by Score % (1..6) — 2027-01-01 tournament
TOURNAMENT_CONTESTANTS_BY_RANK: List[ContestantMeta] = [
    ContestantMeta(
        key="epsilon_greedy",
        raw_name="CLI Epsilon-Greedy Rollout (eps=0.2)",
        short_label="Epsilon-Greedy (eps=0.2)",
        table_name="Epsilon-Greedy",
        table_config_label=(
            "eps=0.2, bfs_cap=25, N=100, cap=0, total=0.25s, "
            "min_rem=0.05s, branch=0.040s, H=10, branches=4"
        ),
        full_defaults_label=(
            "Epsilon-Greedy (eps=0.2 [default], bfs_cap=25, N=100, cap=0, "
            "total=0.25s, min_rem=0.05s, branch=0.040s, H=10, branches=4)"
        ),
    ),
    ContestantMeta(
        key="combined",
        raw_name="CLI Combined MCTS (C=1.414, eps=0.2)",
        short_label="Combined MCTS (C=1.414, eps=0.2)",
        table_name="Combined MCTS",
        table_config_label=(
            "C=1.414, eps=0.2, bfs_cap=25, max_iter=100, cap=0, "
            "total=0.25s, min_rem=0.05s, H=10, branches=4"
        ),
        full_defaults_label=(
            "Combined MCTS (C=1.414, eps=0.2, bfs_cap=25, max_iter=100, "
            "cap=0, total=0.25s, min_rem=0.05s, H=10, branches=4)"
        ),
    ),
    ContestantMeta(
        key="ucb1_tree",
        raw_name="CLI UCB1 Tree (C=1.414)",
        short_label="UCB1 Tree (C=1.414)",
        table_name="UCB1 Tree",
        table_config_label=(
            "C=1.414, min_rem=0.05s, max_iter=0, total=0.25s, "
            "H=10, branches=4, uniform"
        ),
        full_defaults_label=(
            "UCB1 Tree (C=1.414 [default], total=0.25s, min_rem=0.05s, "
            "max_iter=0, H=10, branches=4, uniform)"
        ),
    ),
    ContestantMeta(
        key="baseline",
        raw_name="CLI MCTS Baseline",
        short_label="Baseline MCTS (1-ply uniform)",
        table_name="Baseline MCTS",
        table_config_label=(
            "Baseline MCTS (1-ply uniform, total=0.25s, min_rem=0.05s, "
            "branch=0.040s, H=10, branches=4)"
        ),
        full_defaults_label=(
            "Baseline MCTS (1-ply uniform, total=0.25s, min_rem=0.05s, "
            "branch=0.040s, H=10, branches=4)"
        ),
    ),
    ContestantMeta(
        key="search_budget",
        raw_name="CLI Search Budget (N=100)",
        short_label="Search Budget (N=100, cap=0)",
        table_name="Search Budget",
        table_config_label=(
            "N=100, cap=0, total=0.25s, min_rem=0.05s, "
            "branch=0.040s, H=10, branches=4"
        ),
        full_defaults_label=(
            "Search Budget (N=100, cap=0, total=0.25s, min_rem=0.05s, "
            "branch=0.040s, H=10, branches=4)"
        ),
    ),
    ContestantMeta(
        key="random",
        raw_name="Simple Random Baseline",
        short_label="Random Baseline (1-step safe)",
        table_name="Random Baseline",
        table_config_label="Uniform safe random",
        full_defaults_label=(
            "Random Baseline (1-step safe random, no rollouts, no tree, "
            "no flood-fill, no time cap)"
        ),
    ),
]

CONTESTANT_BY_KEY: Dict[str, ContestantMeta] = {
    c.key: c for c in TOURNAMENT_CONTESTANTS_BY_RANK
}
CONTESTANT_BY_RAW: Dict[str, ContestantMeta] = {
    c.raw_name: c for c in TOURNAMENT_CONTESTANTS_BY_RANK
}

# Canonical H2H pairing order matching the Round-Robin schedule
RR_PAIR_KEYS: List[Tuple[str, str]] = [
    ("random", "baseline"),
    ("random", "search_budget"),
    ("random", "ucb1_tree"),
    ("random", "epsilon_greedy"),
    ("random", "combined"),
    ("baseline", "search_budget"),
    ("baseline", "ucb1_tree"),
    ("baseline", "epsilon_greedy"),
    ("baseline", "combined"),
    ("search_budget", "ucb1_tree"),
    ("search_budget", "epsilon_greedy"),
    ("search_budget", "combined"),
    ("ucb1_tree", "epsilon_greedy"),
    ("ucb1_tree", "combined"),
    ("epsilon_greedy", "combined"),
]


@dataclass
class TournamentMatchRow:
    timestamp: str
    snake_1_name: str
    snake_1_url: str
    snake_2_name: str
    snake_2_url: str
    winner: str
    outcome: str
    turns: int
    snake_1_alive: str
    snake_1_elimination: str
    snake_1_final_length: int
    snake_1_final_health: int
    snake_1_avg_latency_ms: float
    snake_2_alive: str
    snake_2_elimination: str
    snake_2_final_length: int
    snake_2_final_health: int
    snake_2_avg_latency_ms: float
    duration_s: float
    # Exact cached values for derived columns
    s1_port: int
    s2_port: int
    s1_parity: str
    s1_win_flag: int
    s2_win_flag: int
    draw_flag: int


@dataclass
class TournamentH2HStats:
    key_a: str
    key_b: str
    games: int
    a_wins: int
    b_wins: int
    draws: int
    a_win_rate: float
    b_win_rate: float
    a_even_win_rate: float
    a_odd_win_rate: float
    mean_turns: float
    a_avg_ms: float
    b_avg_ms: float
    binomial_p_value: float
    verdict: str


@dataclass
class TournamentStandingStats:
    meta: ContestantMeta
    rank: int
    games: int
    wins: int
    losses: int
    draws: int
    points: float
    win_rate: float
    score_rate: float
    elo: float
    vs_baseline: float
    vs_random: float
    mean_turns: float
    mean_final_length: float
    mean_latency_ms: float
    max_latency_ms: float
    elim_alive: int
    elim_head: int
    elim_self: int
    elim_wall: int
    elim_health: int
    elim_other: int


@dataclass
class TournamentDataset:
    matches: List[TournamentMatchRow]
    h2h: List[TournamentH2HStats]
    standings: List[TournamentStandingStats]
    bt_pi_history: List[List[float]]  # iter 0..20 normalized pi in Standings order


def _find_latest_file(search_dirs: Sequence[Path], pattern: str) -> Path:
    candidates: List[Path] = []
    for d in search_dirs:
        if d.exists():
            candidates.extend(Path(p) for p in glob.glob(str(d / pattern)))
    if not candidates:
        raise FileNotFoundError(
            f"Could not find CSV matching '{pattern}' in {[str(d) for d in search_dirs]}"
        )
    candidates.sort(key=lambda p: p.name)
    return candidates[-1]


def _two_sided_binomial_p(wins: int, losses: int) -> float:
    n = wins + losses
    if n == 0:
        return 1.0
    k = min(wins, losses)
    tail = sum(math.comb(n, i) for i in range(0, k + 1)) / (2 ** n)
    return min(1.0, 2.0 * tail)


def load_tournament_data(search_dirs: Sequence[Path]) -> TournamentDataset:
    matches_path = _find_latest_file(search_dirs, "cli_tournament_rr_matches_*.csv")
    h2h_path = _find_latest_file(search_dirs, "cli_tournament_rr_h2h_*.csv")
    standings_path = _find_latest_file(search_dirs, "cli_tournament_rr_standings_*.csv")

    matches: List[TournamentMatchRow] = []
    with matches_path.open("r", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            p1 = int(r["snake_1_url"].split(":")[-1])
            p2 = int(r["snake_2_url"].split(":")[-1])
            outcome = r["outcome"]
            matches.append(
                TournamentMatchRow(
                    timestamp=r["timestamp"],
                    snake_1_name=r["snake_1_name"],
                    snake_1_url=r["snake_1_url"],
                    snake_2_name=r["snake_2_name"],
                    snake_2_url=r["snake_2_url"],
                    winner=r["winner"],
                    outcome=outcome,
                    turns=int(r["turns"]),
                    snake_1_alive=r["snake_1_alive"],
                    snake_1_elimination=r["snake_1_elimination"],
                    snake_1_final_length=int(r["snake_1_final_length"]),
                    snake_1_final_health=int(r["snake_1_final_health"]),
                    snake_1_avg_latency_ms=float(r["snake_1_avg_latency_ms"]),
                    snake_2_alive=r["snake_2_alive"],
                    snake_2_elimination=r["snake_2_elimination"],
                    snake_2_final_length=int(r["snake_2_final_length"]),
                    snake_2_final_health=int(r["snake_2_final_health"]),
                    snake_2_avg_latency_ms=float(r["snake_2_avg_latency_ms"]),
                    duration_s=float(r["duration_s"]),
                    s1_port=p1,
                    s2_port=p2,
                    s1_parity="Even" if (p1 % 2 == 0) else "Odd",
                    s1_win_flag=1 if outcome == "win_snake_1" else 0,
                    s2_win_flag=1 if outcome == "win_snake_2" else 0,
                    draw_flag=1 if outcome == "draw" else 0,
                )
            )

    # Cross-check against attached H2H CSV
    with h2h_path.open("r", newline="", encoding="utf-8") as f:
        csv_h2h = {(r["snake_a"], r["snake_b"]): r for r in csv.DictReader(f)}

    h2h_list: List[TournamentH2HStats] = []
    for ka, kb in RR_PAIR_KEYS:
        raw_a = CONTESTANT_BY_KEY[ka].raw_name
        raw_b = CONTESTANT_BY_KEY[kb].raw_name
        games = a_w = b_w = d = 0
        even_n = even_w = odd_n = odd_w = 0
        turns_sum = a_ms_sum = b_ms_sum = 0.0
        for m in matches:
            if m.snake_1_name == raw_a and m.snake_2_name == raw_b:
                games += 1
                a_w += m.s1_win_flag
                b_w += m.s2_win_flag
                d += m.draw_flag
                turns_sum += m.turns
                a_ms_sum += m.snake_1_avg_latency_ms
                b_ms_sum += m.snake_2_avg_latency_ms
                if m.s1_parity == "Even":
                    even_n += 1
                    even_w += m.s1_win_flag
                else:
                    odd_n += 1
                    odd_w += m.s1_win_flag
            elif m.snake_1_name == raw_b and m.snake_2_name == raw_a:
                games += 1
                a_w += m.s2_win_flag
                b_w += m.s1_win_flag
                d += m.draw_flag
                turns_sum += m.turns
                a_ms_sum += m.snake_2_avg_latency_ms
                b_ms_sum += m.snake_1_avg_latency_ms
                if m.s1_parity == "Odd":
                    even_n += 1
                    even_w += m.s2_win_flag
                else:
                    odd_n += 1
                    odd_w += m.s2_win_flag

        ref = csv_h2h.get((ka, kb))
        if ref and (int(ref["a_wins"]) != a_w or int(ref["b_wins"]) != b_w or int(ref["draws"]) != d):
            raise AssertionError(f"H2H mismatch for {ka} vs {kb}")

        pval = _two_sided_binomial_p(a_w, b_w)
        if pval < 0.05:
            verdict = "A Sig. Stronger (p<0.05)" if a_w > b_w else "B Sig. Stronger (p<0.05)"
        else:
            verdict = "No Sig. Diff (p>=0.05)"
        h2h_list.append(
            TournamentH2HStats(
                key_a=ka,
                key_b=kb,
                games=games,
                a_wins=a_w,
                b_wins=b_w,
                draws=d,
                a_win_rate=(a_w / games) if games else 0.0,
                b_win_rate=(b_w / games) if games else 0.0,
                a_even_win_rate=(even_w / even_n) if even_n else 0.0,
                a_odd_win_rate=(odd_w / odd_n) if odd_n else 0.0,
                mean_turns=(turns_sum / games) if games else 0.0,
                a_avg_ms=(a_ms_sum / games) if games else 0.0,
                b_avg_ms=(b_ms_sum / games) if games else 0.0,
                binomial_p_value=pval,
                verdict=verdict,
            )
        )

    # Aggregate raw per-contestant stats in Standings rank order
    n_c = len(TOURNAMENT_CONTESTANTS_BY_RANK)
    raw_names = [c.raw_name for c in TOURNAMENT_CONTESTANTS_BY_RANK]
    keys_in_order = [c.key for c in TOURNAMENT_CONTESTANTS_BY_RANK]

    # Pairwise counts matrix N_{i,j} matching Standings rows
    n_mat = [[0] * n_c for _ in range(n_c)]
    pts_vec = [0.0] * n_c
    wins_vec = [0] * n_c
    losses_vec = [0] * n_c
    draws_vec = [0] * n_c
    games_vec = [0] * n_c
    turns_vec = [0.0] * n_c
    len_vec = [0.0] * n_c
    lat_vec = [0.0] * n_c
    max_lat_vec = [0.0] * n_c
    elims_vec: List[Dict[str, int]] = [{} for _ in range(n_c)]

    raw_to_idx = {rn: idx for idx, rn in enumerate(raw_names)}
    for m in matches:
        i1 = raw_to_idx[m.snake_1_name]
        i2 = raw_to_idx[m.snake_2_name]
        n_mat[i1][i2] += 1
        n_mat[i2][i1] += 1
        games_vec[i1] += 1
        games_vec[i2] += 1
        wins_vec[i1] += m.s1_win_flag
        wins_vec[i2] += m.s2_win_flag
        losses_vec[i1] += m.s2_win_flag
        losses_vec[i2] += m.s1_win_flag
        draws_vec[i1] += m.draw_flag
        draws_vec[i2] += m.draw_flag
        pts_vec[i1] += m.s1_win_flag + 0.5 * m.draw_flag
        pts_vec[i2] += m.s2_win_flag + 0.5 * m.draw_flag
        turns_vec[i1] += m.turns
        turns_vec[i2] += m.turns
        len_vec[i1] += m.snake_1_final_length
        len_vec[i2] += m.snake_2_final_length
        lat_vec[i1] += m.snake_1_avg_latency_ms
        lat_vec[i2] += m.snake_2_avg_latency_ms
        if m.snake_1_avg_latency_ms > max_lat_vec[i1]:
            max_lat_vec[i1] = m.snake_1_avg_latency_ms
        if m.snake_2_avg_latency_ms > max_lat_vec[i2]:
            max_lat_vec[i2] = m.snake_2_avg_latency_ms
        elims_vec[i1][m.snake_1_elimination] = elims_vec[i1].get(m.snake_1_elimination, 0) + 1
        elims_vec[i2][m.snake_2_elimination] = elims_vec[i2].get(m.snake_2_elimination, 0) + 1

    # 20-step Hunter (2004) Bradley-Terry MM fixed-point Elo with symmetric +0.5 Laplace prior
    # (prevents log(0) / GEOMEAN=0 when a contestant finishes 0-400-0)
    pi = [1.0] * n_c
    bt_history: List[List[float]] = [list(pi)]
    for _ in range(20):
        unnorm = []
        for i in range(n_c):
            denom = sum(n_mat[i][j] / (pi[i] + pi[j]) for j in range(n_c) if j != i)
            unnorm.append((pts_vec[i] + 0.5) / denom)
        gm = math.exp(sum(math.log(v) for v in unnorm) / n_c)
        pi = [v / gm for v in unnorm]
        bt_history.append(list(pi))

    elos = [1500.0 + 400.0 * math.log10(v) for v in pi]

    # Cross-check W-L-D against standings CSV
    with standings_path.open("r", newline="", encoding="utf-8") as f:
        csv_st = {r["key"]: r for r in csv.DictReader(f)}

    h2h_lookup: Dict[Tuple[str, str], float] = {}
    for h in h2h_list:
        h2h_lookup[(h.key_a, h.key_b)] = h.a_win_rate
        h2h_lookup[(h.key_b, h.key_a)] = h.b_win_rate

    scores = [pts_vec[i] / games_vec[i] for i in range(n_c)]
    ranks = [1 + sum(1 for s in scores if s > scores[i]) for i in range(n_c)]

    standings: List[TournamentStandingStats] = []
    for i, meta in enumerate(TOURNAMENT_CONTESTANTS_BY_RANK):
        ref_s = csv_st.get(meta.key)
        if ref_s and (
            int(ref_s["wins"]) != wins_vec[i]
            or int(ref_s["losses"]) != losses_vec[i]
            or int(ref_s["draws"]) != draws_vec[i]
        ):
            raise AssertionError(f"Standings mismatch for {meta.key}")
        ec = elims_vec[i]
        standings.append(
            TournamentStandingStats(
                meta=meta,
                rank=ranks[i],
                games=games_vec[i],
                wins=wins_vec[i],
                losses=losses_vec[i],
                draws=draws_vec[i],
                points=pts_vec[i],
                win_rate=wins_vec[i] / games_vec[i],
                score_rate=scores[i],
                elo=elos[i],
                vs_baseline=h2h_lookup.get((meta.key, "baseline"), 0.0),
                vs_random=h2h_lookup.get((meta.key, "random"), 0.0),
                mean_turns=turns_vec[i] / games_vec[i],
                mean_final_length=len_vec[i] / games_vec[i],
                mean_latency_ms=lat_vec[i] / games_vec[i],
                max_latency_ms=max_lat_vec[i],
                elim_alive=ec.get("alive", 0),
                elim_head=ec.get("head-collision", 0),
                elim_self=ec.get("snake-self-collision", 0),
                elim_wall=ec.get("wall-collision", 0),
                elim_health=ec.get("out-of-health", 0),
                elim_other=ec.get("eliminated", 0) + ec.get("snake-collision", 0),
            )
        )

    return TournamentDataset(
        matches=matches,
        h2h=h2h_list,
        standings=standings,
        bt_pi_history=bt_history,
    )


def build_tournament_matches_sheet(
    dataset: TournamentDataset,
    shared_strings: SharedStrings,
) -> str:
    matches = dataset.matches
    rows: Dict[int, Dict[int, CellVal]] = {}
    row_heights: Dict[int, float] = {1: 28.0, 2: 20.0, 3: 32.0}
    merged = ["A1:AH1", "A2:AH2"]

    rows[1] = {
        1: CellVal(
            f"CLI MCTS Round-Robin Tournament — Raw Match Log & Formula Columns ({len(matches)} Games)",
            style=1,
        )
    }
    for c in range(2, 35):
        rows[1][c] = CellVal("", style=1)

    rows[2] = {
        1: CellVal(
            "Cols B-T contain verbatim raw CSV match rows; Col A and Cols U-AB are live derived formulas; Cols AC-AH project per-snake avg move latency for CSE-free MAX() on Tournament Standings.",
            style=2,
        )
    }
    for c in range(2, 35):
        rows[2][c] = CellVal("", style=2)

    headers = [
        "Match #",
        "Timestamp",
        "Raw Snake 1",
        "Raw Snake 1 URL",
        "Raw Snake 2",
        "Raw Snake 2 URL",
        "Raw Winner",
        "Raw Outcome",
        "Turns",
        "Snake 1 Alive",
        "Snake 1 Elimination",
        "Snake 1 Final Length",
        "Snake 1 Final Health",
        "Snake 1 Avg Latency (ms)",
        "Snake 2 Alive",
        "Snake 2 Elimination",
        "Snake 2 Final Length",
        "Snake 2 Final Health",
        "Snake 2 Avg Latency (ms)",
        "Duration (s)",
        "Snake 1 Port",
        "Snake 2 Port",
        "S1 Port Parity",
        "S1 Win Flag",
        "S2 Win Flag",
        "Draw Flag",
        "S1 Name (Full Default Parameters)",
        "S2 Name (Full Default Parameters)",
        *[f"Lat: {c.table_name} (ms)" for c in TOURNAMENT_CONTESTANTS_BY_RANK],
    ]
    rows[3] = {c: CellVal(h, style=3) for c, h in enumerate(headers, start=1)}

    ts_q = "'Tournament Standings'"
    for idx, m in enumerate(matches):
        r = 4 + idx
        z = idx % 2 == 1
        s_txt = 5 if z else 4
        s_int = 7 if z else 6
        s_dec1 = 11 if z else 10
        s_dec2 = 13 if z else 12
        s_out = 16 if m.outcome == "draw" else (14 if m.s1_win_flag else 15)

        s1_full = CONTESTANT_BY_RAW[m.snake_1_name].full_defaults_label
        s2_full = CONTESTANT_BY_RAW[m.snake_2_name].full_defaults_label

        rows[r] = {
            1: CellVal(idx + 1, style=s_int, formula="ROW()-3"),
            2: CellVal(m.timestamp, style=s_txt),
            3: CellVal(m.snake_1_name, style=s_txt),
            4: CellVal(m.snake_1_url, style=s_txt),
            5: CellVal(m.snake_2_name, style=s_txt),
            6: CellVal(m.snake_2_url, style=s_txt),
            7: CellVal(m.winner, style=s_txt),
            8: CellVal(m.outcome, style=s_out),
            9: CellVal(m.turns, style=s_int),
            10: CellVal(m.snake_1_alive, style=s_txt),
            11: CellVal(m.snake_1_elimination, style=s_txt),
            12: CellVal(m.snake_1_final_length, style=s_int),
            13: CellVal(m.snake_1_final_health, style=s_int),
            14: CellVal(round(m.snake_1_avg_latency_ms, 3), style=s_dec2),
            15: CellVal(m.snake_2_alive, style=s_txt),
            16: CellVal(m.snake_2_elimination, style=s_txt),
            17: CellVal(m.snake_2_final_length, style=s_int),
            18: CellVal(m.snake_2_final_health, style=s_int),
            19: CellVal(round(m.snake_2_avg_latency_ms, 3), style=s_dec2),
            20: CellVal(round(m.duration_s, 3), style=s_dec1),
            21: CellVal(m.s1_port, style=s_int, formula=f"VALUE(RIGHT(D{r},4))"),
            22: CellVal(m.s2_port, style=s_int, formula=f"VALUE(RIGHT(F{r},4))"),
            23: CellVal(m.s1_parity, style=s_txt, formula=f'IF(MOD(U{r},2)=0,"Even","Odd")', is_string_formula=True),
            24: CellVal(m.s1_win_flag, style=s_int, formula=f'IF(H{r}="win_snake_1",1,0)'),
            25: CellVal(m.s2_win_flag, style=s_int, formula=f'IF(H{r}="win_snake_2",1,0)'),
            26: CellVal(m.draw_flag, style=s_int, formula=f'IF(H{r}="draw",1,0)'),
            27: CellVal(
                s1_full,
                style=s_txt,
                formula=f"INDEX({ts_q}!$C$4:$C$9,MATCH(C{r},{ts_q}!$A$4:$A$9,0))",
                is_string_formula=True,
            ),
            28: CellVal(
                s2_full,
                style=s_txt,
                formula=f"INDEX({ts_q}!$C$4:$C$9,MATCH(E{r},{ts_q}!$A$4:$A$9,0))",
                is_string_formula=True,
            ),
        }
        for c_off, cm in enumerate(TOURNAMENT_CONTESTANTS_BY_RANK):
            ts_row = 4 + c_off
            if m.snake_1_name == cm.raw_name:
                lat_val: object = round(m.snake_1_avg_latency_ms, 3)
            elif m.snake_2_name == cm.raw_name:
                lat_val = round(m.snake_2_avg_latency_ms, 3)
            else:
                lat_val = ""
            rows[r][29 + c_off] = CellVal(
                lat_val,
                style=s_dec2,
                formula=f'IF($C{r}={ts_q}!$A${ts_row},$N{r},IF($E{r}={ts_q}!$A${ts_row},$S{r},""))',
            )

    last_r = 3 + len(matches)
    tot_r = last_r + 1
    row_heights[tot_r] = 22.0
    n_m = len(matches)
    tot_s1_w = sum(m.s1_win_flag for m in matches)
    tot_s2_w = sum(m.s2_win_flag for m in matches)
    tot_d = sum(m.draw_flag for m in matches)
    rows[tot_r] = {
        1: CellVal("TOTAL / AVG", style=17),
        2: CellVal(n_m, style=18, formula=f"COUNTA(B4:B{last_r})"),
        9: CellVal(round(sum(m.turns for m in matches) / n_m, 2), style=20, formula=f"AVERAGE(I4:I{last_r})"),
        12: CellVal(round(sum(m.snake_1_final_length for m in matches) / n_m, 2), style=20, formula=f"AVERAGE(L4:L{last_r})"),
        14: CellVal(round(sum(m.snake_1_avg_latency_ms for m in matches) / n_m, 3), style=21, formula=f"AVERAGE(N4:N{last_r})"),
        17: CellVal(round(sum(m.snake_2_final_length for m in matches) / n_m, 2), style=20, formula=f"AVERAGE(Q4:Q{last_r})"),
        19: CellVal(round(sum(m.snake_2_avg_latency_ms for m in matches) / n_m, 3), style=21, formula=f"AVERAGE(S4:S{last_r})"),
        20: CellVal(round(sum(m.duration_s for m in matches) / n_m, 2), style=20, formula=f"AVERAGE(T4:T{last_r})"),
        24: CellVal(tot_s1_w, style=18, formula=f"SUM(X4:X{last_r})"),
        25: CellVal(tot_s2_w, style=18, formula=f"SUM(Y4:Y{last_r})"),
        26: CellVal(tot_d, style=18, formula=f"SUM(Z4:Z{last_r})"),
    }
    for c_off, cm in enumerate(TOURNAMENT_CONTESTANTS_BY_RANK):
        cl = col_letter(29 + c_off)
        mx = max(
            (m.snake_1_avg_latency_ms if m.snake_1_name == cm.raw_name else m.snake_2_avg_latency_ms)
            for m in matches
            if m.snake_1_name == cm.raw_name or m.snake_2_name == cm.raw_name
        )
        rows[tot_r][29 + c_off] = CellVal(round(mx, 3), style=21, formula=f"MAX({cl}4:{cl}{last_r})")
    for c in range(3, 35):
        if c not in rows[tot_r]:
            rows[tot_r][c] = CellVal("", style=17)

    col_widths = {
        1: 9.0, 2: 20.0, 3: 33.0, 4: 22.0, 5: 33.0, 6: 22.0, 7: 33.0, 8: 13.0,
        9: 9.0, 10: 12.0, 11: 21.0, 12: 14.0, 13: 14.0, 14: 18.0,
        15: 12.0, 16: 21.0, 17: 14.0, 18: 14.0, 19: 18.0, 20: 12.0,
        21: 12.0, 22: 12.0, 23: 13.0, 24: 11.0, 25: 11.0, 26: 10.0,
        27: 54.0, 28: 54.0,
        29: 15.0, 30: 15.0, 31: 15.0, 32: 15.0, 33: 15.0, 34: 15.0,
    }
    return render_worksheet_xml(
        rows=rows,
        col_widths=col_widths,
        row_heights=row_heights,
        merged_ranges=merged,
        shared_strings=shared_strings,
        freeze_row=3,
        auto_filter_ref=f"A3:AH{last_r}",
        has_drawing=False,
    )


def build_tournament_h2h_sheet(
    dataset: TournamentDataset,
    shared_strings: SharedStrings,
) -> Tuple[str, ChartSpec]:
    rows: Dict[int, Dict[int, CellVal]] = {}
    row_heights: Dict[int, float] = {1: 28.0, 2: 20.0, 3: 34.0}
    merged = ["A1:Q1", "A2:Q2"]

    n_m = len(dataset.matches)
    m_last = 3 + n_m
    tm_q = "'Tournament Matches'"
    ts_q = "'Tournament Standings'"

    rows[1] = {
        1: CellVal("CLI MCTS Round-Robin — All 15 Head-to-Head A/B Comparisons", style=1)
    }
    for c in range(2, 18):
        rows[1][c] = CellVal("", style=1)
    rows[2] = {
        1: CellVal(
            "Every count, win %, even/odd port split, mean turns, latency, exact binomial p-value, and 6x6 matrix is live-derived from Tournament Matches.",
            style=2,
        )
    }
    for c in range(2, 18):
        rows[2][c] = CellVal("", style=2)

    headers = [
        "Pair #",
        "Model A Raw Name",
        "Model B Raw Name",
        "A/B Comparison (All Default Parameters Included)",
        "Games",
        "A Wins",
        "B Wins",
        "Draws",
        "A Win %",
        "B Win %",
        "A Even-Port Win % (:8080+2w)",
        "A Odd-Port Win % (:8081+2w)",
        "Mean Turns",
        "A Avg Latency (ms)",
        "B Avg Latency (ms)",
        "Exact Binomial p-value",
        "Stat Verdict (alpha=0.05)",
    ]
    rows[3] = {c: CellVal(h, style=3) for c, h in enumerate(headers, start=1)}

    for idx, h in enumerate(dataset.h2h):
        r = 4 + idx
        row_heights[r] = 28.0
        z = idx % 2 == 1
        s_txt = 5 if z else 4
        s_int = 7 if z else 6
        s_pct = 9 if z else 8
        s_dec1 = 11 if z else 10
        s_dec2 = 13 if z else 12
        s_dec4 = 28 if z else 27

        ma = CONTESTANT_BY_KEY[h.key_a]
        mb = CONTESTANT_BY_KEY[h.key_b]
        ab_full = f"{ma.full_defaults_label}  vs  {mb.full_defaults_label}"

        c_rng = f"{tm_q}!$C$4:$C${m_last}"
        e_rng = f"{tm_q}!$E$4:$E${m_last}"
        x_rng = f"{tm_q}!$X$4:$X${m_last}"
        y_rng = f"{tm_q}!$Y$4:$Y${m_last}"
        z_rng = f"{tm_q}!$Z$4:$Z${m_last}"
        w_rng = f"{tm_q}!$W$4:$W${m_last}"
        i_rng = f"{tm_q}!$I$4:$I${m_last}"
        n_rng = f"{tm_q}!$N$4:$N${m_last}"
        s_rng = f"{tm_q}!$S$4:$S${m_last}"

        even_den = (
            f'COUNTIFS({c_rng},B{r},{e_rng},C{r},{w_rng},"Even")'
            f'+COUNTIFS({c_rng},C{r},{e_rng},B{r},{w_rng},"Odd")'
        )
        even_num = (
            f'SUMIFS({x_rng},{c_rng},B{r},{e_rng},C{r},{w_rng},"Even")'
            f'+SUMIFS({y_rng},{c_rng},C{r},{e_rng},B{r},{w_rng},"Odd")'
        )
        odd_den = (
            f'COUNTIFS({c_rng},B{r},{e_rng},C{r},{w_rng},"Odd")'
            f'+COUNTIFS({c_rng},C{r},{e_rng},B{r},{w_rng},"Even")'
        )
        odd_num = (
            f'SUMIFS({x_rng},{c_rng},B{r},{e_rng},C{r},{w_rng},"Odd")'
            f'+SUMIFS({y_rng},{c_rng},C{r},{e_rng},B{r},{w_rng},"Even")'
        )

        rows[r] = {
            1: CellVal(idx + 1, style=s_int, formula="ROW()-3"),
            2: CellVal(ma.raw_name, style=s_txt),
            3: CellVal(mb.raw_name, style=s_txt),
            4: CellVal(
                ab_full,
                style=s_txt,
                formula=(
                    f'INDEX({ts_q}!$C$4:$C$9,MATCH(B{r},{ts_q}!$A$4:$A$9,0))'
                    f'&"  vs  "&INDEX({ts_q}!$C$4:$C$9,MATCH(C{r},{ts_q}!$A$4:$A$9,0))'
                ),
                is_string_formula=True,
            ),
            5: CellVal(h.games, style=s_int, formula=f"COUNTIFS({c_rng},B{r},{e_rng},C{r})+COUNTIFS({c_rng},C{r},{e_rng},B{r})"),
            6: CellVal(h.a_wins, style=s_int, formula=f"SUMIFS({x_rng},{c_rng},B{r},{e_rng},C{r})+SUMIFS({y_rng},{c_rng},C{r},{e_rng},B{r})"),
            7: CellVal(h.b_wins, style=s_int, formula=f"SUMIFS({y_rng},{c_rng},B{r},{e_rng},C{r})+SUMIFS({x_rng},{c_rng},C{r},{e_rng},B{r})"),
            8: CellVal(h.draws, style=s_int, formula=f"SUMIFS({z_rng},{c_rng},B{r},{e_rng},C{r})+SUMIFS({z_rng},{c_rng},C{r},{e_rng},B{r})"),
            9: CellVal(round(h.a_win_rate, 4), style=s_pct, formula=f"IF(E{r}>0,F{r}/E{r},0)"),
            10: CellVal(round(h.b_win_rate, 4), style=s_pct, formula=f"IF(E{r}>0,G{r}/E{r},0)"),
            11: CellVal(round(h.a_even_win_rate, 4), style=s_pct, formula=f"IF(({even_den})>0,({even_num})/({even_den}),0)"),
            12: CellVal(round(h.a_odd_win_rate, 4), style=s_pct, formula=f"IF(({odd_den})>0,({odd_num})/({odd_den}),0)"),
            13: CellVal(round(h.mean_turns, 2), style=s_dec1, formula=f"IF(E{r}>0,(SUMIFS({i_rng},{c_rng},B{r},{e_rng},C{r})+SUMIFS({i_rng},{c_rng},C{r},{e_rng},B{r}))/E{r},0)"),
            14: CellVal(round(h.a_avg_ms, 2), style=s_dec2, formula=f"IF(E{r}>0,(SUMIFS({n_rng},{c_rng},B{r},{e_rng},C{r})+SUMIFS({s_rng},{c_rng},C{r},{e_rng},B{r}))/E{r},0)"),
            15: CellVal(round(h.b_avg_ms, 2), style=s_dec2, formula=f"IF(E{r}>0,(SUMIFS({s_rng},{c_rng},B{r},{e_rng},C{r})+SUMIFS({n_rng},{c_rng},C{r},{e_rng},B{r}))/E{r},0)"),
            16: CellVal(round(h.binomial_p_value, 6), style=s_dec4, formula=f"IF((F{r}+G{r})>0,MIN(1,2*BINOMDIST(MIN(F{r},G{r}),F{r}+G{r},0.5,TRUE)),1)"),
            17: CellVal(
                h.verdict,
                style=14 if h.binomial_p_value < 0.05 else 16,
                formula=f'IF(P{r}<0.05,IF(F{r}>G{r},"A Sig. Stronger (p<0.05)","B Sig. Stronger (p<0.05)"),"No Sig. Diff (p>=0.05)")',
                is_string_formula=True,
            ),
        }

    tot_r = 19
    row_heights[tot_r] = 22.0
    sig_count = sum(1 for h in dataset.h2h if h.binomial_p_value < 0.05)
    rows[tot_r] = {
        1: CellVal("TOTAL", style=17),
        2: CellVal("15 pairings", style=17),
        3: CellVal("", style=17),
        4: CellVal("All 15 Round-Robin A/B Comparisons", style=17),
        5: CellVal(sum(h.games for h in dataset.h2h), style=18, formula="SUM(E4:E18)"),
        6: CellVal(sum(h.a_wins for h in dataset.h2h), style=18, formula="SUM(F4:F18)"),
        7: CellVal(sum(h.b_wins for h in dataset.h2h), style=18, formula="SUM(G4:G18)"),
        8: CellVal(sum(h.draws for h in dataset.h2h), style=18, formula="SUM(H4:H18)"),
        9: CellVal(round(sum(h.a_win_rate for h in dataset.h2h) / 15, 4), style=19, formula="AVERAGE(I4:I18)"),
        10: CellVal(round(sum(h.b_win_rate for h in dataset.h2h) / 15, 4), style=19, formula="AVERAGE(J4:J18)"),
        11: CellVal(round(sum(h.a_even_win_rate for h in dataset.h2h) / 15, 4), style=19, formula="AVERAGE(K4:K18)"),
        12: CellVal(round(sum(h.a_odd_win_rate for h in dataset.h2h) / 15, 4), style=19, formula="AVERAGE(L4:L18)"),
        13: CellVal(round(sum(h.mean_turns for h in dataset.h2h) / 15, 2), style=20, formula="AVERAGE(M4:M18)"),
        14: CellVal(round(sum(h.a_avg_ms for h in dataset.h2h) / 15, 2), style=21, formula="AVERAGE(N4:N18)"),
        15: CellVal(round(sum(h.b_avg_ms for h in dataset.h2h) / 15, 2), style=21, formula="AVERAGE(O4:O18)"),
        16: CellVal(round(sum(h.binomial_p_value for h in dataset.h2h) / 15, 4), style=21, formula="AVERAGE(P4:P18)"),
        17: CellVal(
            f"{sig_count} / 15 sig. (p<0.05)",
            style=17,
            formula='COUNTIF(P4:P18,"<0.05")&" / "&COUNTA(P4:P18)&" sig. (p<0.05)"',
            is_string_formula=True,
        ),
    }

    # 6x6 Pairwise Win % Matrix (rows 22..28) derived directly from H2H rows 4..18
    rows[21] = {1: CellVal("6x6 Pairwise Win % Matrix (Row Snake Win % vs. Column Opponent — Derived from H2H)", style=22)}
    row_heights[21] = 22.0
    row_heights[22] = 30.0
    rows[22] = {
        1: CellVal("Row Raw Key", style=3),
        2: CellVal("Row Model (All Defaults)", style=3),
    }
    for j, c_meta in enumerate(TOURNAMENT_CONTESTANTS_BY_RANK):
        col = 3 + j
        rows[22][col] = CellVal(c_meta.raw_name, style=3)

    h2h_map: Dict[Tuple[str, str], float] = {}
    for h in dataset.h2h:
        ra = CONTESTANT_BY_KEY[h.key_a].raw_name
        rb = CONTESTANT_BY_KEY[h.key_b].raw_name
        h2h_map[(ra, rb)] = h.a_win_rate
        h2h_map[(rb, ra)] = h.b_win_rate

    for i, r_meta in enumerate(TOURNAMENT_CONTESTANTS_BY_RANK):
        rr = 23 + i
        row_heights[rr] = 24.0
        z = i % 2 == 1
        s_txt = 5 if z else 4
        s_pct = 9 if z else 8
        rows[rr] = {
            1: CellVal(r_meta.raw_name, style=s_txt, formula=f"{ts_q}!A{4+i}", is_string_formula=True),
            2: CellVal(r_meta.full_defaults_label, style=s_txt, formula=f"{ts_q}!C{4+i}", is_string_formula=True),
        }
        for j, c_meta in enumerate(TOURNAMENT_CONTESTANTS_BY_RANK):
            col = 3 + j
            col_c = col_letter(col)
            if i == j:
                rows[rr][col] = CellVal("—", style=s_txt, formula=f'IF($A{rr}={col_c}$22,"—","")', is_string_formula=True)
            else:
                wr = h2h_map[(r_meta.raw_name, c_meta.raw_name)]
                rows[rr][col] = CellVal(
                    round(wr, 4),
                    style=s_pct,
                    formula=(
                        f'IF($A{rr}={col_c}$22,"—",'
                        f"SUMIFS($I$4:$I$18,$B$4:$B$18,$A{rr},$C$4:$C$18,{col_c}$22)"
                        f"+SUMIFS($J$4:$J$18,$B$4:$B$18,{col_c}$22,$C$4:$C$18,$A{rr}))"
                    ),
                )

    standings_short_cats = [c.short_label for c in TOURNAMENT_CONTESTANTS_BY_RANK]
    rank_idx_by_key = {c.key: i for i, c in enumerate(TOURNAMENT_CONTESTANTS_BY_RANK)}
    chart_series_meta = [
        ("epsilon_greedy", ACCENT_BLUE),
        ("combined", ACCENT_TEAL),
        ("ucb1_tree", ACCENT_AMBER),
        ("search_budget", ACCENT_INDIGO),
    ]
    h2h_chart = ChartSpec(
        title="Pairwise Win % Against All Opponents (Epsilon-Greedy vs Combined vs UCB1 Tree vs Search Budget)",
        chart_type="bar_clustered",
        y_axis_title="Win Rate vs Opponent (%)",
        y_num_fmt="0%",
        y_min=0.0,
        y_max=1.0,
        from_col=8,
        from_row=20,
        to_col=17,
        to_row=39,
        series=[
            ChartSeriesSpec(
                name=CONTESTANT_BY_KEY[k].short_label,
                name_formula=f"{ts_q}!$B${4 + rank_idx_by_key[k]}",
                cat_formula=range_ref("Tournament Standings", 4, 2, 9, 2),
                categories=standings_short_cats,
                val_formula=range_ref("Tournament H2H", 23 + rank_idx_by_key[k], 3, 23 + rank_idx_by_key[k], 8),
                values=[
                    round(h2h_map.get((CONTESTANT_BY_KEY[k].raw_name, c.raw_name), 0.0), 4)
                    for c in TOURNAMENT_CONTESTANTS_BY_RANK
                ],
                color_hex=color,
            )
            for k, color in chart_series_meta
        ],
    )

    col_widths = {
        1: 9.0, 2: 33.0, 3: 33.0, 4: 66.0, 5: 9.0, 6: 9.0, 7: 9.0, 8: 9.0,
        9: 11.0, 10: 11.0, 11: 16.0, 12: 16.0, 13: 12.0, 14: 15.0, 15: 15.0,
        16: 13.0, 17: 23.0,
    }
    xml = render_worksheet_xml(
        rows=rows,
        col_widths=col_widths,
        row_heights=row_heights,
        merged_ranges=merged,
        shared_strings=shared_strings,
        freeze_row=3,
        has_drawing=True,
    )
    return xml, h2h_chart


def build_tournament_standings_sheet(
    dataset: TournamentDataset,
    shared_strings: SharedStrings,
) -> Tuple[str, List[ChartSpec]]:
    rows: Dict[int, Dict[int, CellVal]] = {}
    row_heights: Dict[int, float] = {1: 28.0, 2: 20.0, 3: 34.0}
    merged = ["A1:X1", "A2:X2"]

    n_m = len(dataset.matches)
    m_last = 3 + n_m
    tm_q = "'Tournament Matches'"
    h2h_q = "'Tournament H2H'"

    rows[1] = {
        1: CellVal("CLI MCTS Round-Robin — Final Standings, Bradley-Terry Elo & Eliminations (400 Games / Model)", style=1)
    }
    for c in range(2, 25):
        rows[1][c] = CellVal("", style=1)
    rows[2] = {
        1: CellVal(
            "All standings, vs-Baseline/vs-Random win rates, avg/max latency, elimination causes, and 20-step Bradley-Terry MM Elo (+0.5 symmetric prior) are live formulas from Tournament Matches and H2H.",
            style=2,
        )
    }
    for c in range(2, 25):
        rows[2][c] = CellVal("", style=2)

    headers = [
        "Raw CLI Name",
        "Short Label",
        "Full Configuration & All Default Parameters",
        "Rank",
        "Games",
        "Wins",
        "Losses",
        "Draws",
        "Points",
        "Win %",
        "Score %",
        "Converged Elo",
        "vs Baseline Win %",
        "vs Random Win %",
        "Mean Turns",
        "Mean Length",
        "Mean Latency (ms)",
        "Max Latency (ms)",
        "End: Alive (Win)",
        "End: Head Collision",
        "End: Self Collision",
        "End: Wall Collision",
        "End: Out of Health",
        "End: Eliminated / Body",
    ]
    rows[3] = {c: CellVal(h, style=3) for c, h in enumerate(headers, start=1)}

    c_rng = f"{tm_q}!$C$4:$C${m_last}"
    e_rng = f"{tm_q}!$E$4:$E${m_last}"
    x_rng = f"{tm_q}!$X$4:$X${m_last}"
    y_rng = f"{tm_q}!$Y$4:$Y${m_last}"
    z_rng = f"{tm_q}!$Z$4:$Z${m_last}"
    i_rng = f"{tm_q}!$I$4:$I${m_last}"
    l_rng = f"{tm_q}!$L$4:$L${m_last}"
    q_rng = f"{tm_q}!$Q$4:$Q${m_last}"
    n_rng = f"{tm_q}!$N$4:$N${m_last}"
    s_rng = f"{tm_q}!$S$4:$S${m_last}"
    k_rng = f"{tm_q}!$K$4:$K${m_last}"
    p_rng = f"{tm_q}!$P$4:$P${m_last}"

    baseline_row = 4 + next(i for i, c in enumerate(TOURNAMENT_CONTESTANTS_BY_RANK) if c.key == "baseline")
    random_row = 4 + next(i for i, c in enumerate(TOURNAMENT_CONTESTANTS_BY_RANK) if c.key == "random")

    elo_final_row = 43  # Bradley-Terry converged Elo row (cols B..G = rows 4..9)
    for idx, st in enumerate(dataset.standings):
        r = 4 + idx
        row_heights[r] = 28.0
        z = idx % 2 == 1
        s_txt = 5 if z else 4
        s_int = 7 if z else 6
        s_pct = 9 if z else 8
        s_dec1 = 11 if z else 10
        s_dec2 = 13 if z else 12

        elo_col = col_letter(2 + idx)  # B..G
        lat_proj_col = col_letter(29 + idx)  # AC..AH on Tournament Matches
        vs_base = (
            CellVal("—", style=s_txt, formula=f'IF(A{r}=$A${baseline_row},"—","")', is_string_formula=True)
            if st.meta.key == "baseline"
            else CellVal(
                round(st.vs_baseline, 4),
                style=s_pct,
                formula=(
                    f'IF(A{r}=$A${baseline_row},"—",'
                    f"SUMIFS({h2h_q}!$I$4:$I$18,{h2h_q}!$B$4:$B$18,A{r},{h2h_q}!$C$4:$C$18,$A${baseline_row})"
                    f"+SUMIFS({h2h_q}!$J$4:$J$18,{h2h_q}!$B$4:$B$18,$A${baseline_row},{h2h_q}!$C$4:$C$18,A{r}))"
                ),
            )
        )
        vs_rand = (
            CellVal("—", style=s_txt, formula=f'IF(A{r}=$A${random_row},"—","")', is_string_formula=True)
            if st.meta.key == "random"
            else CellVal(
                round(st.vs_random, 4),
                style=s_pct,
                formula=(
                    f'IF(A{r}=$A${random_row},"—",'
                    f"SUMIFS({h2h_q}!$I$4:$I$18,{h2h_q}!$B$4:$B$18,A{r},{h2h_q}!$C$4:$C$18,$A${random_row})"
                    f"+SUMIFS({h2h_q}!$J$4:$J$18,{h2h_q}!$B$4:$B$18,$A${random_row},{h2h_q}!$C$4:$C$18,A{r}))"
                ),
            )
        )

        def elim_formula(term: str) -> str:
            return f'COUNTIFS({c_rng},A{r},{k_rng},"{term}")+COUNTIFS({e_rng},A{r},{p_rng},"{term}")'

        rows[r] = {
            1: CellVal(st.meta.raw_name, style=s_txt),
            2: CellVal(st.meta.short_label, style=s_txt),
            3: CellVal(st.meta.full_defaults_label, style=s_txt),
            4: CellVal(st.rank, style=s_int, formula=f"RANK(K{r},$K$4:$K$9)"),
            5: CellVal(st.games, style=s_int, formula=f"COUNTIF({c_rng},A{r})+COUNTIF({e_rng},A{r})"),
            6: CellVal(st.wins, style=s_int, formula=f"SUMIF({c_rng},A{r},{x_rng})+SUMIF({e_rng},A{r},{y_rng})"),
            7: CellVal(st.losses, style=s_int, formula=f"E{r}-F{r}-H{r}"),
            8: CellVal(st.draws, style=s_int, formula=f"SUMIF({c_rng},A{r},{z_rng})+SUMIF({e_rng},A{r},{z_rng})"),
            9: CellVal(round(st.points, 1), style=s_dec1, formula=f"F{r}+0.5*H{r}"),
            10: CellVal(round(st.win_rate, 4), style=s_pct, formula=f"IF(E{r}>0,F{r}/E{r},0)"),
            11: CellVal(round(st.score_rate, 4), style=s_pct, formula=f"IF(E{r}>0,I{r}/E{r},0)"),
            12: CellVal(round(st.elo, 1), style=s_dec1, formula=f"{elo_col}{elo_final_row}"),
            13: vs_base,
            14: vs_rand,
            15: CellVal(round(st.mean_turns, 2), style=s_dec1, formula=f"IF(E{r}>0,(SUMIF({c_rng},A{r},{i_rng})+SUMIF({e_rng},A{r},{i_rng}))/E{r},0)"),
            16: CellVal(round(st.mean_final_length, 2), style=s_dec1, formula=f"IF(E{r}>0,(SUMIF({c_rng},A{r},{l_rng})+SUMIF({e_rng},A{r},{q_rng}))/E{r},0)"),
            17: CellVal(round(st.mean_latency_ms, 2), style=s_dec2, formula=f"IF(E{r}>0,(SUMIF({c_rng},A{r},{n_rng})+SUMIF({e_rng},A{r},{s_rng}))/E{r},0)"),
            18: CellVal(round(st.max_latency_ms, 2), style=s_dec2, formula=f"MAX({tm_q}!{lat_proj_col}$4:{lat_proj_col}${m_last})"),
            19: CellVal(st.elim_alive, style=s_int, formula=elim_formula("alive")),
            20: CellVal(st.elim_head, style=s_int, formula=elim_formula("head-collision")),
            21: CellVal(st.elim_self, style=s_int, formula=elim_formula("snake-self-collision")),
            22: CellVal(st.elim_wall, style=s_int, formula=elim_formula("wall-collision")),
            23: CellVal(st.elim_health, style=s_int, formula=elim_formula("out-of-health")),
            24: CellVal(st.elim_other, style=s_int, formula=f'{elim_formula("eliminated")}+{elim_formula("snake-collision")}'),
        }

    # Row 10: Totals / Average
    tot_r = 10
    row_heights[tot_r] = 22.0
    rows[tot_r] = {
        1: CellVal("TOTAL / AVG", style=17),
        2: CellVal("6 contestants", style=17),
        3: CellVal("Symmetric Round-Robin (400 games/model, 1,200 total matches)", style=17),
        4: CellVal("", style=17),
        5: CellVal(sum(s.games for s in dataset.standings), style=18, formula="SUM(E4:E9)"),
        6: CellVal(sum(s.wins for s in dataset.standings), style=18, formula="SUM(F4:F9)"),
        7: CellVal(sum(s.losses for s in dataset.standings), style=18, formula="SUM(G4:G9)"),
        8: CellVal(sum(s.draws for s in dataset.standings), style=18, formula="SUM(H4:H9)"),
        9: CellVal(round(sum(s.points for s in dataset.standings), 1), style=20, formula="SUM(I4:I9)"),
        10: CellVal(round(sum(s.win_rate for s in dataset.standings) / 6, 4), style=19, formula="AVERAGE(J4:J9)"),
        11: CellVal(round(sum(s.score_rate for s in dataset.standings) / 6, 4), style=19, formula="AVERAGE(K4:K9)"),
        12: CellVal(round(sum(s.elo for s in dataset.standings) / 6, 1), style=20, formula="AVERAGE(L4:L9)"),
        13: CellVal("", style=17),
        14: CellVal("", style=17),
        15: CellVal(round(sum(s.mean_turns for s in dataset.standings) / 6, 2), style=20, formula="AVERAGE(O4:O9)"),
        16: CellVal(round(sum(s.mean_final_length for s in dataset.standings) / 6, 2), style=20, formula="AVERAGE(P4:P9)"),
        17: CellVal(round(sum(s.mean_latency_ms for s in dataset.standings) / 6, 2), style=21, formula="AVERAGE(Q4:Q9)"),
        18: CellVal(round(max(s.max_latency_ms for s in dataset.standings), 2), style=21, formula="MAX(R4:R9)"),
        19: CellVal(sum(s.elim_alive for s in dataset.standings), style=18, formula="SUM(S4:S9)"),
        20: CellVal(sum(s.elim_head for s in dataset.standings), style=18, formula="SUM(T4:T9)"),
        21: CellVal(sum(s.elim_self for s in dataset.standings), style=18, formula="SUM(U4:U9)"),
        22: CellVal(sum(s.elim_wall for s in dataset.standings), style=18, formula="SUM(V4:V9)"),
        23: CellVal(sum(s.elim_health for s in dataset.standings), style=18, formula="SUM(W4:W9)"),
        24: CellVal(sum(s.elim_other for s in dataset.standings), style=18, formula="SUM(X4:X9)"),
    }

    # Rows 12..43: Pairwise Games Matrix (13..19) + 20-step Bradley-Terry MM Elo Convergence Grid (21..43)
    rows[12] = {1: CellVal("Bradley-Terry Maximum-Likelihood Elo Derivation (Hunter MM Fixed-Point Convergence from H2H)", style=22)}
    rows[13] = {1: CellVal("Games Matrix N(i,j)", style=3)}
    for j in range(6):
        rows[13][2 + j] = CellVal(TOURNAMENT_CONTESTANTS_BY_RANK[j].raw_name, style=3, formula=f"A{4+j}", is_string_formula=True)

    for i in range(6):
        gr = 14 + i
        rows[gr] = {1: CellVal(TOURNAMENT_CONTESTANTS_BY_RANK[i].raw_name, style=4, formula=f"A{4+i}", is_string_formula=True)}
        for j in range(6):
            c_idx = 2 + j
            col_c = col_letter(c_idx)
            if i == j:
                rows[gr][c_idx] = CellVal(0, style=6, formula=f'IF($A{gr}={col_c}$13,0,0)')
            else:
                # 80 games per pairing from Tournament H2H
                rows[gr][c_idx] = CellVal(
                    80,
                    style=6,
                    formula=(
                        f"SUMIFS({h2h_q}!$E$4:$E$18,{h2h_q}!$B$4:$B$18,$A{gr},{h2h_q}!$C$4:$C$18,{col_c}$13)"
                        f"+SUMIFS({h2h_q}!$E$4:$E$18,{h2h_q}!$B$4:$B$18,{col_c}$13,{h2h_q}!$C$4:$C$18,$A{gr})"
                    ),
                )

    rows[21] = {1: CellVal("BT Step", style=3)}
    for idx in range(6):
        rows[21][2 + idx] = CellVal(f"Unnorm pi ({TOURNAMENT_CONTESTANTS_BY_RANK[idx].short_label})", style=3)
        rows[21][8 + idx] = CellVal(f"Norm pi ({TOURNAMENT_CONTESTANTS_BY_RANK[idx].short_label})", style=3)

    # Row 22: Iteration 0 (pi = 1.0)
    rows[22] = {1: CellVal(0, style=6)}
    for idx in range(6):
        rows[22][2 + idx] = CellVal(1.0, style=12)
        rows[22][8 + idx] = CellVal(1.0, style=12, formula=f"{col_letter(2+idx)}22/GEOMEAN($B22:$G22)")

    n_c = 6
    pi_prev = [1.0] * n_c
    pts = [s.points for s in dataset.standings]
    for it in range(1, 21):
        rr = 22 + it
        pr = rr - 1
        rows[rr] = {1: CellVal(it, style=6, formula=f"A{pr}+1")}
        unnorm_vals: List[float] = []
        for idx in range(n_c):
            gr = 14 + idx
            prev_self = f"{col_letter(8+idx)}{pr}"
            denom_terms = [
                f"{col_letter(2+j)}{gr}/({prev_self}+{col_letter(8+j)}{pr})"
                for j in range(n_c)
                if j != idx
            ]
            formula_str = f"($I${4+idx}+0.5)/({'+'.join(denom_terms)})"
            val_u = (pts[idx] + 0.5) / sum(80.0 / (pi_prev[idx] + pi_prev[j]) for j in range(n_c) if j != idx)
            unnorm_vals.append(val_u)
            rows[rr][2 + idx] = CellVal(round(val_u, 8), style=27, formula=formula_str)

        gm = math.exp(sum(math.log(v) for v in unnorm_vals) / n_c)
        pi_prev = [v / gm for v in unnorm_vals]
        for idx in range(n_c):
            rows[rr][8 + idx] = CellVal(
                round(pi_prev[idx], 8),
                style=27,
                formula=f"{col_letter(2+idx)}{rr}/GEOMEAN($B{rr}:$G{rr})",
            )

    # Row 43: Converged Elo (mean = 1500)
    rows[elo_final_row] = {1: CellVal("Converged Elo", style=17)}
    for idx in range(n_c):
        elo_v = 1500.0 + 400.0 * math.log10(pi_prev[idx])
        rows[elo_final_row][2 + idx] = CellVal(
            round(elo_v, 4),
            style=20,
            formula=f"1500+400*LOG10({col_letter(8+idx)}42)",
        )

    # Charts placed cleanly beside the BT calculation grid (cols O..W, rows 12..43)
    cats = [s.meta.short_label for s in dataset.standings]
    charts: List[ChartSpec] = [
        ChartSpec(
            title="Round-Robin Standings — Converged Bradley-Terry Elo (400 Games / Model)",
            chart_type="bar_clustered",
            y_axis_title="Bradley-Terry Elo (1500 Mean)",
            y_num_fmt="0",
            y_min=400,
            y_max=1900,
            from_col=14,
            from_row=11,
            to_col=24,
            to_row=27,
            series=[
                ChartSeriesSpec(
                    name="Converged Elo",
                    name_formula="'Tournament Standings'!$L$3",
                    cat_formula=range_ref("Tournament Standings", 4, 2, 9, 2),
                    categories=cats,
                    val_formula=range_ref("Tournament Standings", 4, 12, 9, 12),
                    values=[round(s.elo, 1) for s in dataset.standings],
                    color_hex=ACCENT_INDIGO,
                ),
            ],
        ),
        ChartSpec(
            title="Round-Robin Elimination Cause Breakdown (400 Games per Model)",
            chart_type="bar_stacked",
            y_axis_title="Games",
            y_num_fmt="#,##0",
            y_min=0,
            y_max=400,
            from_col=14,
            from_row=28,
            to_col=24,
            to_row=44,
            series=[
                ChartSeriesSpec(
                    name="Alive (Win)",
                    name_formula="'Tournament Standings'!$S$3",
                    cat_formula=range_ref("Tournament Standings", 4, 2, 9, 2),
                    categories=cats,
                    val_formula=range_ref("Tournament Standings", 4, 19, 9, 19),
                    values=[float(s.elim_alive) for s in dataset.standings],
                    color_hex=ACCENT_EMERALD,
                ),
                ChartSeriesSpec(
                    name="Head Collision",
                    name_formula="'Tournament Standings'!$T$3",
                    cat_formula=range_ref("Tournament Standings", 4, 2, 9, 2),
                    categories=cats,
                    val_formula=range_ref("Tournament Standings", 4, 20, 9, 20),
                    values=[float(s.elim_head) for s in dataset.standings],
                    color_hex=ACCENT_AMBER,
                ),
                ChartSeriesSpec(
                    name="Self Collision",
                    name_formula="'Tournament Standings'!$U$3",
                    cat_formula=range_ref("Tournament Standings", 4, 2, 9, 2),
                    categories=cats,
                    val_formula=range_ref("Tournament Standings", 4, 21, 9, 21),
                    values=[float(s.elim_self) for s in dataset.standings],
                    color_hex=ACCENT_CORAL,
                ),
                ChartSeriesSpec(
                    name="Wall Collision",
                    name_formula="'Tournament Standings'!$V$3",
                    cat_formula=range_ref("Tournament Standings", 4, 2, 9, 2),
                    categories=cats,
                    val_formula=range_ref("Tournament Standings", 4, 22, 9, 22),
                    values=[float(s.elim_wall) for s in dataset.standings],
                    color_hex="7C3AED",
                ),
                ChartSeriesSpec(
                    name="Out of Health",
                    name_formula="'Tournament Standings'!$W$3",
                    cat_formula=range_ref("Tournament Standings", 4, 2, 9, 2),
                    categories=cats,
                    val_formula=range_ref("Tournament Standings", 4, 23, 9, 23),
                    values=[float(s.elim_health) for s in dataset.standings],
                    color_hex=ACCENT_TEAL,
                ),
                ChartSeriesSpec(
                    name="Eliminated / Body",
                    name_formula="'Tournament Standings'!$X$3",
                    cat_formula=range_ref("Tournament Standings", 4, 2, 9, 2),
                    categories=cats,
                    val_formula=range_ref("Tournament Standings", 4, 24, 9, 24),
                    values=[float(s.elim_other) for s in dataset.standings],
                    color_hex="64748B",
                ),
            ],
        ),
    ]

    col_widths = {
        1: 33.0, 2: 29.0, 3: 56.0, 4: 7.0, 5: 8.0, 6: 8.0, 7: 8.0, 8: 8.0,
        9: 9.0, 10: 10.0, 11: 10.0, 12: 14.0, 13: 14.0, 14: 14.0,
        15: 11.0, 16: 12.0, 17: 15.0, 18: 15.0, 19: 13.0, 20: 13.0,
        21: 13.0, 22: 13.0, 23: 13.0, 24: 16.0,
    }
    xml = render_worksheet_xml(
        rows=rows,
        col_widths=col_widths,
        row_heights=row_heights,
        merged_ranges=merged,
        shared_strings=shared_strings,
        freeze_row=3,
        has_drawing=True,
    )
    return xml, charts
