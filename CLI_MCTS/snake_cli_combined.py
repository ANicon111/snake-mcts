"""
Combined CLI MCTS Agent: Full UCB1 Tree Search + Flood-Fill-Guided Epsilon-Greedy
Rollouts + Configurable Iteration/Time Search Budget Controls
(Corrected Simultaneous-Move Simulator).

Inherits all simulator/evaluation fixes from the corrected Monte Carlo baseline
and preserves all three experiment modifiers together:
- Full UCB1 tree selection, expansion, simulation, and backpropagation on the
  corrected simultaneous-move simulator.
- Flood-fill-guided epsilon-greedy rollout policy for the controlled snake
  (with traversable start-cell flood fill).
- Configurable fixed iteration cap and wall-clock time budget enforcement.
- Confidence-aware shrinkage and neutral unsearched root moves.

Environment variables:
    UCB1_EXPLORATION_C=1.414
    ROLLOUT_EPSILON=0.2
    ROLLOUT_GUIDED_FLOOD_FILL_CAP=25
    MAX_UCB1_ITERATIONS=100
    ENFORCE_TIME_BUDGET=0
    TOTAL_MOVE_TIME_BUDGET_SECONDS=0.25
    ROLLOUT_HORIZON_STEPS=10
    MAX_CANDIDATE_BRANCHES=4
    LOG_TO_CSV=1
    LOG_DIR=logs
"""

import csv
import logging
import math
import os
import random
import sys
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from flask import Flask, request
from pydantic import BaseModel


DEFAULT_EXPLORATION_C = float(os.environ.get("UCB1_EXPLORATION_C", str(round(math.sqrt(2.0), 3))))
DEFAULT_ROLLOUT_EPSILON = float(os.environ.get("ROLLOUT_EPSILON", "0.2"))
DEFAULT_ROLLOUT_GUIDED_FLOOD_FILL_CAP = int(
    os.environ.get("ROLLOUT_GUIDED_FLOOD_FILL_CAP", "25")
)
DEFAULT_MAX_UCB1_ITERATIONS = int(os.environ.get("MAX_UCB1_ITERATIONS", "100"))
DEFAULT_ENFORCE_TIME_BUDGET = os.environ.get("ENFORCE_TIME_BUDGET", "0").strip() == "1"
DEFAULT_TOTAL_MOVE_TIME_BUDGET_SECONDS = float(
    os.environ.get("TOTAL_MOVE_TIME_BUDGET_SECONDS", "0.25")
)
DEFAULT_ROLLOUT_HORIZON_STEPS = int(os.environ.get("ROLLOUT_HORIZON_STEPS", "10"))
DEFAULT_MAX_CANDIDATE_BRANCHES = int(os.environ.get("MAX_CANDIDATE_BRANCHES", "4"))
DEFAULT_LOG_TO_CSV = os.environ.get("LOG_TO_CSV", "1").strip() == "1"
DEFAULT_LOG_DIR = Path(
    os.environ.get("LOG_DIR", str(Path(__file__).parent.parent.resolve() / "logs"))
)

Coord = Tuple[int, int]


class CliBoardCoordinate(BaseModel):
    x: int
    y: int


class CliRoyaleSettings(BaseModel):
    shrinkEveryNTurns: int


class CliSquadSettings(BaseModel):
    allowBodyCollisions: bool
    sharedElimination: bool
    sharedHealth: bool
    sharedLength: bool


class CliRulesetSettings(BaseModel):
    foodSpawnChance: int
    minimumFood: int
    hazardDamagePerTurn: int
    hazardMap: Optional[str] = ""
    hazardMapAuthor: Optional[str] = ""
    royale: CliRoyaleSettings
    squad: CliSquadSettings


class CliRuleset(BaseModel):
    name: str
    version: str
    settings: CliRulesetSettings


class CliGameMetadata(BaseModel):
    id: str
    ruleset: CliRuleset
    map: Optional[str] = "standard"
    timeout: int
    source: Optional[str] = ""


class CliSnakeCustomizations(BaseModel):
    color: str
    head: Optional[str] = "default"
    tail: Optional[str] = "default"


class CliSnakeState(BaseModel):
    id: str
    name: str
    latency: Optional[str] = "0"
    health: int
    body: List[CliBoardCoordinate]
    head: CliBoardCoordinate
    length: int
    shout: Optional[str] = ""
    squad: Optional[str] = ""
    customizations: CliSnakeCustomizations


class CliBoardState(BaseModel):
    height: int
    width: int
    snakes: List[CliSnakeState]
    food: List[CliBoardCoordinate]
    hazards: List[CliBoardCoordinate]


class CliGameState(BaseModel):
    game: CliGameMetadata
    turn: int
    board: CliBoardState
    you: CliSnakeState


class CardinalDirection(str, Enum):
    UP = "up"
    RIGHT = "right"
    DOWN = "down"
    LEFT = "left"

    @property
    def coordinate_delta(self) -> Coord:
        if self is CardinalDirection.DOWN:
            return (0, -1)
        if self is CardinalDirection.UP:
            return (0, 1)
        if self is CardinalDirection.LEFT:
            return (-1, 0)
        return (1, 0)

    @property
    def delta_x(self) -> int:
        return self.coordinate_delta[0]

    @property
    def delta_y(self) -> int:
        return self.coordinate_delta[1]


class CliMoveDecision(BaseModel):
    move: CardinalDirection


@dataclass
class SimSnake:
    snake_id: str
    body: List[Coord]  # head first, tail last
    health: int
    alive: bool = True

    @property
    def head(self) -> Coord:
        return self.body[0]

    @property
    def length(self) -> int:
        return len(self.body)


@dataclass
class RolloutResult:
    reward: float
    survived_horizon: bool
    final_length: int
    final_health: int


# EXPERIMENT MODIFIER [COMBINED]: Explicit UCB1 tree node
class _UCB1TreeNode:
    __slots__ = ("move", "parent", "visits", "reward", "children")

    def __init__(
        self,
        move: Optional[CardinalDirection] = None,
        parent: Optional["_UCB1TreeNode"] = None,
    ):
        self.move = move
        self.parent = parent
        self.visits = 0
        self.reward = 0.0
        self.children: Dict[CardinalDirection, "_UCB1TreeNode"] = {}


def to_coord(coordinate: CliBoardCoordinate) -> Coord:
    return (coordinate.x, coordinate.y)


def in_bounds(coord: Coord, width: int, height: int) -> bool:
    return 0 <= coord[0] < width and 0 <= coord[1] < height


def add_direction(coord: Coord, direction: CardinalDirection) -> Coord:
    dx, dy = direction.coordinate_delta
    return (coord[0] + dx, coord[1] + dy)


def neighbors(coord: Coord, width: int, height: int) -> List[Tuple[Coord, CardinalDirection]]:
    result = []
    for direction in CardinalDirection:
        nxt = add_direction(coord, direction)
        if in_bounds(nxt, width, height):
            result.append((nxt, direction))
    return result


def manhattan(a: Coord, b: Coord) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def append_csv_row(csv_path: Path, headers: List[str], row: List[object]) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not csv_path.exists()
    with csv_path.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        if write_header:
            writer.writerow(headers)
        writer.writerow(row)


def copy_sim_snakes(game_state: CliGameState) -> Dict[str, SimSnake]:
    result: Dict[str, SimSnake] = {}
    for snake in game_state.board.snakes:
        body = [to_coord(segment) for segment in snake.body]
        if not body:
            body = [to_coord(snake.head)]
        result[snake.id] = SimSnake(
            snake_id=snake.id,
            body=body,
            health=snake.health,
            alive=True,
        )
    return result


def clone_sim_snakes(snakes: Dict[str, SimSnake]) -> Dict[str, SimSnake]:
    return {
        snake_id: SimSnake(
            snake_id=snake.snake_id,
            body=list(snake.body),
            health=snake.health,
            alive=snake.alive,
        )
        for snake_id, snake in snakes.items()
    }


def flood_fill_count(
    start: Coord,
    obstacles: Set[Coord],
    width: int,
    height: int,
    maximum_cells: int = 250,
) -> int:
    """Count traversable cells. The start must not be in obstacles."""
    if not in_bounds(start, width, height) or start in obstacles:
        return 0

    visited = {start}
    queue = deque([start])
    count = 0

    while queue and count < maximum_cells:
        current = queue.popleft()
        count += 1
        for nxt, _ in neighbors(current, width, height):
            if nxt not in obstacles and nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)

    return count


def current_obstacles_for_candidate(
    snakes: Dict[str, SimSnake],
    own_id: str,
    candidate: Coord,
    food: Set[Coord],
) -> Set[Coord]:
    obstacles: Set[Coord] = set()

    for snake_id, snake in snakes.items():
        if not snake.alive or not snake.body:
            continue

        if snake_id == own_id:
            grows = candidate in food
        else:
            grows = any(manhattan(snake.head, f) == 1 for f in food)

        segments = snake.body if grows else snake.body[:-1]
        obstacles.update(segments)

    obstacles.discard(candidate)
    return obstacles


def candidate_is_immediately_legal(
    candidate: Coord,
    own_id: str,
    snakes: Dict[str, SimSnake],
    food: Set[Coord],
    width: int,
    height: int,
) -> bool:
    if not in_bounds(candidate, width, height):
        return False

    for snake_id, snake in snakes.items():
        if not snake.alive or not snake.body:
            continue
        body_to_check = snake.body
        if snake_id == own_id and candidate not in food:
            body_to_check = snake.body[:-1]
        if candidate in body_to_check:
            return False

    return True


def head_danger(candidate: Coord, own_length: int, snakes: Dict[str, SimSnake], own_id: str) -> bool:
    for snake_id, snake in snakes.items():
        if snake_id == own_id or not snake.alive:
            continue
        if snake.length >= own_length and manhattan(candidate, snake.head) == 1:
            return True
    return False


def choose_rollout_move(
    snake: SimSnake,
    snakes: Dict[str, SimSnake],
    food: Set[Coord],
    width: int,
    height: int,
    rng: random.Random,
    own_id: str,
) -> Optional[Coord]:
    options: List[Tuple[Coord, float]] = []

    for nxt, _ in neighbors(snake.head, width, height):
        grows = nxt in food
        blocked = False

        for other_id, other in snakes.items():
            if not other.alive or not other.body:
                continue
            body = other.body
            if other_id == snake.snake_id and not grows:
                body = body[:-1]
            if nxt in body:
                blocked = True
                break

        if blocked:
            continue

        score = rng.uniform(-0.15, 0.15)
        if food:
            nearest_food = min(manhattan(nxt, f) for f in food)
            if snake.health < 55:
                score += 2.8 / (1.0 + nearest_food)
            else:
                score += 0.35 / (1.0 + nearest_food)

        local_open = 0
        for adjacent, _ in neighbors(nxt, width, height):
            if adjacent == snake.head:
                continue
            if all(
                (not other.alive)
                or adjacent not in other.body[:-1]
                for other in snakes.values()
            ):
                local_open += 1
        score += 0.12 * local_open
        options.append((nxt, score))

    if not options:
        return None

    max_score = max(score for _, score in options)
    weights = [math.exp((score - max_score) * 1.4) for _, score in options]
    return rng.choices([coord for coord, _ in options], weights=weights, k=1)[0]


# EXPERIMENT MODIFIER [COMBINED]: Flood-fill-guided epsilon-greedy own-snake rollout policy
def choose_epsilon_greedy_own_move(
    own_snake: SimSnake,
    snakes: Dict[str, SimSnake],
    food: Set[Coord],
    width: int,
    height: int,
    rng: random.Random,
    epsilon: float,
    flood_fill_cap: int,
) -> Optional[Coord]:
    legal_next: List[Coord] = [
        nxt
        for nxt, _ in neighbors(own_snake.head, width, height)
        if candidate_is_immediately_legal(
            nxt, own_snake.snake_id, snakes, food, width, height
        )
    ]
    if not legal_next:
        return None
    if len(legal_next) == 1 or rng.random() < epsilon:
        return rng.choice(legal_next)

    scored_neighbors: List[Tuple[Tuple[int, int], Coord]] = []
    for candidate_coord in legal_next:
        obstacles = current_obstacles_for_candidate(
            snakes, own_snake.snake_id, candidate_coord, food
        )
        free_exits = sum(
            1
            for onward_coord, _ in neighbors(candidate_coord, width, height)
            if onward_coord not in obstacles
        )
        local_space = flood_fill_count(
            candidate_coord,
            obstacles,
            width,
            height,
            maximum_cells=flood_fill_cap,
        )
        scored_neighbors.append(((1 if free_exits >= 2 else 0, local_space), candidate_coord))

    best_score = max(entry[0] for entry in scored_neighbors)
    best_candidates = [coord for score, coord in scored_neighbors if score == best_score]
    return rng.choice(best_candidates)


def simulate_one_turn(
    snakes: Dict[str, SimSnake],
    chosen_moves: Dict[str, Optional[Coord]],
    food: Set[Coord],
    hazards: Set[Coord],
    width: int,
    height: int,
    hazard_damage: int,
) -> Set[Coord]:
    proposed: Dict[str, List[Coord]] = {}
    ate: Dict[str, bool] = {}
    next_health: Dict[str, int] = {}
    heads: Dict[str, Coord] = {}

    for snake_id, snake in snakes.items():
        if not snake.alive:
            continue

        new_head = chosen_moves.get(snake_id)
        if new_head is None or not in_bounds(new_head, width, height):
            snake.alive = False
            continue

        did_eat = new_head in food
        ate[snake_id] = did_eat
        heads[snake_id] = new_head

        new_body = [new_head] + list(snake.body)
        if not did_eat:
            new_body.pop()
        proposed[snake_id] = new_body

        health = 100 if did_eat else snake.health - 1
        if new_head in hazards:
            health -= hazard_damage
        next_health[snake_id] = health

    dead: Set[str] = set()
    for snake_id, new_head in heads.items():
        for other_id, body in proposed.items():
            if new_head in body[1:]:
                dead.add(snake_id)
                break

    by_head: Dict[Coord, List[str]] = {}
    for snake_id, head in heads.items():
        by_head.setdefault(head, []).append(snake_id)

    for same_head_ids in by_head.values():
        if len(same_head_ids) <= 1:
            continue
        lengths = {snake_id: len(proposed[snake_id]) for snake_id in same_head_ids}
        maximum_length = max(lengths.values())
        leaders = [sid for sid, length in lengths.items() if length == maximum_length]
        if len(leaders) != 1:
            dead.update(same_head_ids)
        else:
            dead.update(sid for sid in same_head_ids if sid != leaders[0])

    consumed_food: Set[Coord] = set()
    for snake_id, snake in snakes.items():
        if not snake.alive:
            continue
        if snake_id in dead or next_health.get(snake_id, 0) <= 0:
            snake.alive = False
            continue
        snake.body = proposed[snake_id]
        snake.health = next_health[snake_id]
        if ate.get(snake_id, False):
            consumed_food.add(heads[snake_id])

    return consumed_food


def rollout_policy_moves(
    snakes: Dict[str, SimSnake],
    food: Set[Coord],
    width: int,
    height: int,
    rng: random.Random,
    own_id: str,
    epsilon: float,
    flood_fill_cap: int,
    forced_own_move: Optional[Coord] = None,
) -> Dict[str, Optional[Coord]]:
    moves: Dict[str, Optional[Coord]] = {}
    for snake_id, snake in snakes.items():
        if not snake.alive:
            continue
        if snake_id == own_id:
            if forced_own_move is not None:
                moves[snake_id] = forced_own_move
            else:
                moves[snake_id] = choose_epsilon_greedy_own_move(
                    snake, snakes, food, width, height, rng, epsilon, flood_fill_cap
                )
        else:
            moves[snake_id] = choose_rollout_move(
                snake, snakes, food, width, height, rng, own_id
            )
    return moves


def rollout_reward(
    snakes: Dict[str, SimSnake],
    own_id: str,
    width: int,
    height: int,
    food: Set[Coord],
) -> RolloutResult:
    own = snakes[own_id]
    alive_opponents = [s for sid, s in snakes.items() if sid != own_id and s.alive]

    if not own.alive:
        return RolloutResult(0.0, False, own.length, max(0, own.health))

    obstacles: Set[Coord] = set()
    for snake in snakes.values():
        if not snake.alive:
            continue
        obstacles.update(snake.body[:-1])
    obstacles.discard(own.head)

    area = flood_fill_count(own.head, obstacles, width, height, 250)
    area_score = min(1.0, area / max(1.0, own.length * 3.0))
    health_score = max(0.0, min(1.0, own.health / 100.0))

    if alive_opponents:
        longest_opponent = max(s.length for s in alive_opponents)
        length_score = max(0.0, min(1.0, 0.5 + (own.length - longest_opponent) / 20.0))
    else:
        length_score = 1.0

    nearest_food = min((manhattan(own.head, f) for f in food), default=width + height)
    food_score = max(0.0, 1.0 - nearest_food / max(1.0, width + height))

    reward = (
        0.58
        + 0.20 * area_score
        + 0.10 * health_score
        + 0.08 * length_score
        + 0.04 * food_score
    )
    if not alive_opponents:
        reward = min(1.0, reward + 0.12)

    return RolloutResult(
        reward=max(0.0, min(1.0, reward)),
        survived_horizon=True,
        final_length=own.length,
        final_health=own.health,
    )


class CliMonteCarloTreeSearchAgent:
    def __init__(
        self,
        total_move_time_budget_seconds: float = DEFAULT_TOTAL_MOVE_TIME_BUDGET_SECONDS,
        minimum_time_remaining_for_rollouts_seconds: float = 0.05,
        rollout_horizon_steps: int = DEFAULT_ROLLOUT_HORIZON_STEPS,
        maximum_candidate_branches_for_rollout: int = DEFAULT_MAX_CANDIDATE_BRANCHES,
        exploration_constant: float = DEFAULT_EXPLORATION_C,
        rollout_epsilon: float = DEFAULT_ROLLOUT_EPSILON,
        rollout_guided_flood_fill_cap: int = DEFAULT_ROLLOUT_GUIDED_FLOOD_FILL_CAP,
        max_ucb1_iterations: int = DEFAULT_MAX_UCB1_ITERATIONS,
        enforce_time_budget: bool = DEFAULT_ENFORCE_TIME_BUDGET,
        log_to_csv: bool = DEFAULT_LOG_TO_CSV,
        log_dir: Path = DEFAULT_LOG_DIR,
    ):
        self.total_move_time_budget_seconds = total_move_time_budget_seconds
        self.minimum_time_remaining_for_rollouts_seconds = minimum_time_remaining_for_rollouts_seconds
        self.rollout_horizon_steps = max(1, rollout_horizon_steps)
        self.maximum_candidate_branches_for_rollout = max(1, maximum_candidate_branches_for_rollout)
        self.exploration_constant = exploration_constant
        self.rollout_epsilon = max(0.0, min(1.0, rollout_epsilon))
        self.rollout_guided_flood_fill_cap = max(1, rollout_guided_flood_fill_cap)
        self.max_ucb1_iterations = max(0, max_ucb1_iterations)
        self.enforce_time_budget = enforce_time_budget
        self.log_to_csv = log_to_csv

        session_ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        c_tag = f"{self.exploration_constant:.3f}".rstrip("0").rstrip(".")
        eps_tag = f"{self.rollout_epsilon:.2f}".rstrip("0").rstrip(".")
        self.csv_log_path = log_dir / f"cli_combined_c{c_tag}_eps{eps_tag}_{session_ts}.csv"
        self._game_metrics: Dict[str, Dict[str, List[float]]] = {}

    def get_agent_info_payload(self, include_name: bool = False) -> Dict[str, str]:
        payload = {
            "apiversion": "1",
            "author": "BattlesnakeResearch",
            "color": "#14B8A6",
            "head": "default",
            "tail": "default",
        }
        if include_name:
            payload["name"] = (
                f"CLI Combined MCTS (C={round(self.exploration_constant, 3)}, "
                f"eps={self.rollout_epsilon})"
            )
        return payload

    def handle_game_start(self, game_state: CliGameState) -> None:
        self._game_metrics[game_state.game.id] = {
            "iters": [],
            "depth": [],
            "move_ms": [],
            "evaluated_candidates": [],
        }

    def handle_game_end(self, game_state: CliGameState) -> None:
        game_id = game_state.game.id
        metrics = self._game_metrics.pop(game_id, None)
        if not self.log_to_csv or not metrics or not metrics["move_ms"]:
            return

        turns = len(metrics["move_ms"])
        survived = any(s.id == game_state.you.id for s in game_state.board.snakes)
        timeouts = sum(1 for ms in metrics["move_ms"] if ms > 500.0)
        append_csv_row(
            self.csv_log_path,
            [
                "timestamp", "game_id", "turns", "final_length", "final_health",
                "status", "exploration_c", "rollout_epsilon",
                "guided_flood_fill_cap", "horizon_steps", "time_budget_s",
                "max_ucb1_iters", "enforce_time_budget",
                "avg_iterations_per_turn", "avg_max_tree_depth",
                "avg_move_ms", "max_move_ms", "timeouts_over_500ms",
                "avg_evaluated_candidates",
            ],
            [
                datetime.now().isoformat(timespec="seconds"),
                game_id,
                turns,
                game_state.you.length,
                game_state.you.health,
                "alive" if survived else "eliminated",
                round(self.exploration_constant, 4),
                round(self.rollout_epsilon, 4),
                self.rollout_guided_flood_fill_cap,
                self.rollout_horizon_steps,
                self.total_move_time_budget_seconds,
                self.max_ucb1_iterations,
                int(self.enforce_time_budget),
                round(sum(metrics["iters"]) / turns, 2),
                round(sum(metrics["depth"]) / turns, 2),
                round(sum(metrics["move_ms"]) / turns, 3),
                round(max(metrics["move_ms"]), 3),
                timeouts,
                round(sum(metrics["evaluated_candidates"]) / turns, 2),
            ],
        )
        print(f"[Combined MCTS] Logged game {game_id} -> {self.csv_log_path}")

    def _base_candidate_score(
        self,
        candidate: Coord,
        own_id: str,
        snakes: Dict[str, SimSnake],
        food: Set[Coord],
        hazards: Set[Coord],
        width: int,
        height: int,
        own_health: int,
        own_length: int,
    ) -> float:
        obstacles = current_obstacles_for_candidate(snakes, own_id, candidate, food)
        area = flood_fill_count(candidate, obstacles, width, height, 250)

        score = 0.0
        if head_danger(candidate, own_length, snakes, own_id):
            score -= 350.0

        if area < own_length:
            score -= 700.0 + (own_length - area) * 18.0
        else:
            score += min(area, 250) * 2.5

        if candidate in food:
            score += 90.0 if own_health < 65 else 28.0
        elif food:
            nearest_food = min(manhattan(candidate, f) for f in food)
            score += (65.0 if own_health < 40 else 18.0) / (1.0 + nearest_food)

        if candidate in hazards:
            score -= 45.0

        center = (width // 2, height // 2)
        score += 2.0 - 0.35 * manhattan(candidate, center)
        return score

    def select_move(self, game_state: CliGameState) -> CliMoveDecision:
        started = time.perf_counter()
        own_id = game_state.you.id
        width = game_state.board.width
        height = game_state.board.height
        food = {to_coord(f) for f in game_state.board.food}
        hazards = {to_coord(h) for h in game_state.board.hazards}
        hazard_damage = game_state.game.ruleset.settings.hazardDamagePerTurn
        snakes = copy_sim_snakes(game_state)
        own = snakes[own_id]

        legal_root: List[Tuple[float, Coord, CardinalDirection]] = []
        for candidate, direction in neighbors(own.head, width, height):
            if not candidate_is_immediately_legal(
                candidate, own_id, snakes, food, width, height
            ):
                continue
            base = self._base_candidate_score(
                candidate, own_id, snakes, food, hazards,
                width, height, own.health, own.length,
            )
            legal_root.append((base, candidate, direction))

        if not legal_root:
            fallback = neighbors(own.head, width, height)
            direction = fallback[0][1] if fallback else CardinalDirection.UP
            return CliMoveDecision(move=direction)

        legal_root.sort(key=lambda item: item[0], reverse=True)
        candidates = legal_root[: self.maximum_candidate_branches_for_rollout]
        if not candidates:
            candidates = legal_root[:]
        root_allowed_moves = {direction: coord for _, coord, direction in candidates}

        total_iters = 0
        max_depth = 0
        root = _UCB1TreeNode()
        deadline = started + self.total_move_time_budget_seconds
        horizon = self.rollout_horizon_steps
        rng = random.Random()

        elapsed_heuristic = time.perf_counter() - started
        remaining_time = self.total_move_time_budget_seconds - elapsed_heuristic

        if len(candidates) > 1 and (
            not self.enforce_time_budget
            or remaining_time > self.minimum_time_remaining_for_rollouts_seconds
        ):
            while True:
                if self.max_ucb1_iterations > 0 and total_iters >= self.max_ucb1_iterations:
                    break
                if (self.enforce_time_budget or self.max_ucb1_iterations <= 0) and (
                    time.perf_counter() >= deadline
                ):
                    break

                sim_snakes = clone_sim_snakes(snakes)
                sim_food = set(food)
                node = root
                depth = 0

                # 1) UCB1 Tree Selection & Expansion
                while depth < horizon and sim_snakes[own_id].alive:
                    sim_own = sim_snakes[own_id]
                    if depth == 0:
                        step_legal = [
                            (coord, direction)
                            for direction, coord in root_allowed_moves.items()
                        ]
                    else:
                        step_legal = [
                            (coord, direction)
                            for coord, direction in neighbors(sim_own.head, width, height)
                            if candidate_is_immediately_legal(
                                coord, own_id, sim_snakes, sim_food, width, height
                            )
                        ]

                    if not step_legal:
                        break

                    unexpanded = [item for item in step_legal if item[1] not in node.children]
                    if unexpanded:
                        chosen_coord, chosen_dir = rng.choice(unexpanded)
                        child = _UCB1TreeNode(move=chosen_dir, parent=node)
                        node.children[chosen_dir] = child
                        node = child
                        moves = rollout_policy_moves(
                            sim_snakes, sim_food, width, height, rng, own_id,
                            self.rollout_epsilon, self.rollout_guided_flood_fill_cap,
                            forced_own_move=chosen_coord,
                        )
                        consumed = simulate_one_turn(
                            sim_snakes, moves, sim_food, hazards, width, height, hazard_damage
                        )
                        sim_food.difference_update(consumed)
                        depth += 1
                        break

                    parent_log_visits = math.log(max(1, node.visits))
                    chosen_coord, chosen_dir = max(
                        step_legal,
                        key=lambda item: (
                            (node.children[item[1]].reward / max(1, node.children[item[1]].visits))
                            + self.exploration_constant
                            * math.sqrt(
                                parent_log_visits / max(1, node.children[item[1]].visits)
                            )
                        ),
                    )
                    node = node.children[chosen_dir]
                    moves = rollout_policy_moves(
                        sim_snakes, sim_food, width, height, rng, own_id,
                        self.rollout_epsilon, self.rollout_guided_flood_fill_cap,
                        forced_own_move=chosen_coord,
                    )
                    consumed = simulate_one_turn(
                        sim_snakes, moves, sim_food, hazards, width, height, hazard_damage
                    )
                    sim_food.difference_update(consumed)
                    depth += 1

                # 2) Flood-Fill-Guided Epsilon-Greedy Rollout from expanded leaf
                for _ in range(horizon - depth):
                    if not sim_snakes[own_id].alive:
                        break
                    moves = rollout_policy_moves(
                        sim_snakes, sim_food, width, height, rng, own_id,
                        self.rollout_epsilon, self.rollout_guided_flood_fill_cap,
                    )
                    consumed = simulate_one_turn(
                        sim_snakes, moves, sim_food, hazards, width, height, hazard_damage
                    )
                    sim_food.difference_update(consumed)

                # 3) Backpropagation using corrected multi-term reward
                result = rollout_reward(sim_snakes, own_id, width, height, sim_food)
                cursor: Optional[_UCB1TreeNode] = node
                while cursor is not None:
                    cursor.visits += 1
                    cursor.reward += result.reward
                    cursor = cursor.parent

                total_iters += 1
                if depth > max_depth:
                    max_depth = depth

        ranked: List[Tuple[float, CardinalDirection]] = []
        for base, _, direction in candidates:
            child = root.children.get(direction)
            if child is not None and child.visits > 0:
                mean_reward = child.reward / child.visits
                reliability = child.visits / (child.visits + 3.0)
                rollout_component = 200.0 * mean_reward * reliability
            else:
                rollout_component = 0.0
            ranked.append((base + rollout_component, direction))

        ranked.sort(key=lambda item: item[0], reverse=True)
        selected = ranked[0][1]

        metrics = self._game_metrics.get(game_state.game.id)
        if metrics is not None:
            metrics["iters"].append(float(total_iters))
            metrics["depth"].append(float(max_depth))
            metrics["move_ms"].append((time.perf_counter() - started) * 1000.0)
            metrics["evaluated_candidates"].append(float(len(candidates)))

        return CliMoveDecision(move=selected)


def create_cli_mcts_flask_application(
    mcts_agent: CliMonteCarloTreeSearchAgent,
) -> Flask:
    app = Flask("Battlesnake CLI Combined MCTS")

    @app.get("/")
    def on_info_request():
        include_name = "kilab" in request.args
        return mcts_agent.get_agent_info_payload(include_name=include_name)

    @app.post("/start")
    def on_start_request():
        game_state = CliGameState(**request.get_json())
        mcts_agent.handle_game_start(game_state)
        return "ok"

    @app.post("/move")
    def on_move_request():
        game_state = CliGameState(**request.get_json())
        decision = mcts_agent.select_move(game_state)
        return decision.model_dump()

    @app.post("/end")
    def on_end_request():
        game_state = CliGameState(**request.get_json())
        mcts_agent.handle_game_end(game_state)
        return "ok"

    return app


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    if len(sys.argv) > 1:
        port = int(sys.argv[1])

    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    agent = CliMonteCarloTreeSearchAgent()
    application = create_cli_mcts_flask_application(agent)
    print(
        f"Running CLI Combined MCTS (C={round(agent.exploration_constant, 3)}, "
        f"eps={agent.rollout_epsilon}) at http://0.0.0.0:{port} "
        f"(csv={agent.csv_log_path})"
    )
    application.run(host="0.0.0.0", port=port, debug=False)
