"""
Full UCB1 Tree Search with Exploration Constant (C) Sweep for Battlesnake CLI.

Parameters (env vars or defaults below):
    UCB1_EXPLORATION_C=1.414                # UCB1 exploration constant C in {0.5, 1.414, 2.0}
    TOTAL_MOVE_TIME_BUDGET_SECONDS=0.25     # Wall-clock move budget (< 0.50s)
    MAX_UCB1_ITERATIONS=0                   # 0 = time-budgeted; >0 = fixed UCT iteration cap
    ROLLOUT_HORIZON_STEPS=10                # Playout horizon H from expanded leaf
    LOG_TO_CSV=1                            # 1 = write timestamped CSV log on /end
    LOG_DIR=logs                            # Output folder for CSV logs
"""

import csv
import logging
import math
import os
import random
import sys
import time
from collections import deque
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from flask import Flask, request
from pydantic import BaseModel

# CHANGE [UCB1_TREE]: Tunable UCB1 parameters & CSV log settings
DEFAULT_EXPLORATION_C = float(os.environ.get("UCB1_EXPLORATION_C", str(math.sqrt(2.0))))
DEFAULT_TOTAL_MOVE_TIME_BUDGET_SECONDS = float(
    os.environ.get("TOTAL_MOVE_TIME_BUDGET_SECONDS", "0.25")
)
DEFAULT_MAX_UCB1_ITERATIONS = int(os.environ.get("MAX_UCB1_ITERATIONS", "0"))
DEFAULT_ROLLOUT_HORIZON_STEPS = int(os.environ.get("ROLLOUT_HORIZON_STEPS", "10"))
DEFAULT_LOG_TO_CSV = os.environ.get("LOG_TO_CSV", "1").strip() == "1"
DEFAULT_LOG_DIR = Path(
    os.environ.get("LOG_DIR", str(Path(__file__).parent.parent.resolve() / "logs"))
)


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
    def coordinate_delta(self) -> Tuple[int, int]:
        if self is CardinalDirection.DOWN:
            return 0, -1
        if self is CardinalDirection.UP:
            return 0, 1
        if self is CardinalDirection.LEFT:
            return -1, 0
        return 1, 0

    @property
    def delta_x(self) -> int:
        return self.coordinate_delta[0]

    @property
    def delta_y(self) -> int:
        return self.coordinate_delta[1]


class CliMoveDecision(BaseModel):
    move: CardinalDirection


def calculate_manhattan_distance(
    first_coordinate: CliBoardCoordinate,
    second_coordinate: CliBoardCoordinate,
) -> int:
    return abs(first_coordinate.x - second_coordinate.x) + abs(
        first_coordinate.y - second_coordinate.y
    )


def collect_in_bounds_neighbor_moves(
    origin_coordinate: CliBoardCoordinate,
    board_width: int,
    board_height: int,
) -> List[Tuple[CliBoardCoordinate, CardinalDirection]]:
    in_bounds_neighbor_moves: List[Tuple[CliBoardCoordinate, CardinalDirection]] = []
    for candidate_direction in CardinalDirection:
        neighbor_x = origin_coordinate.x + candidate_direction.delta_x
        neighbor_y = origin_coordinate.y + candidate_direction.delta_y
        if 0 <= neighbor_x < board_width and 0 <= neighbor_y < board_height:
            in_bounds_neighbor_moves.append(
                (CliBoardCoordinate(x=neighbor_x, y=neighbor_y), candidate_direction)
            )
    return in_bounds_neighbor_moves


def extract_occupied_obstacle_coordinates_full_observability(
    cli_game_state: CliGameState,
) -> Set[Tuple[int, int]]:
    occupied_obstacle_coordinates: Set[Tuple[int, int]] = set()
    for snake_state in cli_game_state.board.snakes:
        body_segments = snake_state.body
        if not body_segments:
            continue
        for segment_coordinate in body_segments[:-1]:
            occupied_obstacle_coordinates.add((segment_coordinate.x, segment_coordinate.y))
        snake_just_ate_or_is_short = snake_state.health == 100 or len(body_segments) <= 2
        if snake_just_ate_or_is_short:
            tail_coordinate = body_segments[-1]
            occupied_obstacle_coordinates.add((tail_coordinate.x, tail_coordinate.y))
    return occupied_obstacle_coordinates


def identify_lethal_opponent_head_danger_coordinates(
    cli_game_state: CliGameState,
) -> Set[Tuple[int, int]]:
    lethal_head_danger_coordinates: Set[Tuple[int, int]] = set()
    own_snake_length = cli_game_state.you.length
    own_snake_identifier = cli_game_state.you.id
    board_width = cli_game_state.board.width
    board_height = cli_game_state.board.height

    for snake_state in cli_game_state.board.snakes:
        if snake_state.id == own_snake_identifier:
            continue
        if snake_state.length >= own_snake_length:
            for neighbor_coordinate, _ in collect_in_bounds_neighbor_moves(
                snake_state.head,
                board_width,
                board_height,
            ):
                lethal_head_danger_coordinates.add(
                    (neighbor_coordinate.x, neighbor_coordinate.y)
                )
    return lethal_head_danger_coordinates


def count_reachable_cells_via_flood_fill(
    starting_coordinate: CliBoardCoordinate,
    obstacle_coordinates: Set[Tuple[int, int]],
    board_width: int,
    board_height: int,
    maximum_cells_to_explore: int = 250,
) -> int:
    starting_coordinate_tuple = (starting_coordinate.x, starting_coordinate.y)
    if starting_coordinate_tuple in obstacle_coordinates:
        return 0

    visited_coordinates: Set[Tuple[int, int]] = {starting_coordinate_tuple}
    breadth_first_queue: deque[CliBoardCoordinate] = deque([starting_coordinate])
    reachable_cell_count = 0

    while breadth_first_queue and reachable_cell_count < maximum_cells_to_explore:
        current_coordinate = breadth_first_queue.popleft()
        reachable_cell_count += 1

        for neighbor_coordinate, _ in collect_in_bounds_neighbor_moves(
            current_coordinate,
            board_width,
            board_height,
        ):
            neighbor_coordinate_tuple = (neighbor_coordinate.x, neighbor_coordinate.y)
            if (
                neighbor_coordinate_tuple not in visited_coordinates
                and neighbor_coordinate_tuple not in obstacle_coordinates
            ):
                visited_coordinates.add(neighbor_coordinate_tuple)
                breadth_first_queue.append(neighbor_coordinate)

    return reachable_cell_count


# CHANGE [UCB1_TREE]: Explicit UCB1 tree node and CSV logger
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


def append_csv_row(csv_path: Path, headers: List[str], row: List[object]) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not csv_path.exists()
    with csv_path.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        if write_header:
            writer.writerow(headers)
        writer.writerow(row)


class CliMonteCarloTreeSearchAgent:
    def __init__(
        self,
        total_move_time_budget_seconds: float = DEFAULT_TOTAL_MOVE_TIME_BUDGET_SECONDS,
        minimum_time_remaining_for_rollouts_seconds: float = 0.05,
        rollout_budget_per_candidate_seconds: float = 0.040,
        rollout_horizon_steps: int = DEFAULT_ROLLOUT_HORIZON_STEPS,
        maximum_candidate_branches_for_rollout: int = 3,
        exploration_constant: float = DEFAULT_EXPLORATION_C,
        max_ucb1_iterations: int = DEFAULT_MAX_UCB1_ITERATIONS,
        log_to_csv: bool = DEFAULT_LOG_TO_CSV,
        log_dir: Path = DEFAULT_LOG_DIR,
    ):
        self.total_move_time_budget_seconds = total_move_time_budget_seconds
        self.minimum_time_remaining_for_rollouts_seconds = (
            minimum_time_remaining_for_rollouts_seconds
        )
        self.rollout_budget_per_candidate_seconds = rollout_budget_per_candidate_seconds
        self.rollout_horizon_steps = rollout_horizon_steps
        self.maximum_candidate_branches_for_rollout = maximum_candidate_branches_for_rollout
        # CHANGE [UCB1_TREE]: Exploration constant C, optional iteration cap, & CSV log path
        self.exploration_constant = exploration_constant
        self.max_ucb1_iterations = max_ucb1_iterations
        self.log_to_csv = log_to_csv
        session_ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        c_tag = f"{self.exploration_constant:.3f}".rstrip("0").rstrip(".")
        self.csv_log_path = log_dir / f"cli_ucb1_tree_c{c_tag}_{session_ts}.csv"
        self._game_metrics: Dict[str, Dict[str, List[float]]] = {}

    def get_agent_info_payload(self, include_name: bool = False) -> Dict[str, str]:
        agent_info_payload: Dict[str, str] = {
            "apiversion": "1",
            "author": "BattlesnakeResearch",
            "color": "#A855F7",
            "head": "default",
            "tail": "default",
        }
        if include_name:
            agent_info_payload["name"] = (
                f"CLI UCB1 Tree (C={round(self.exploration_constant, 3)})"
            )
        return agent_info_payload

    def handle_game_start(self, cli_game_state: CliGameState) -> None:
        self._game_metrics[cli_game_state.game.id] = {
            "iters": [],
            "depth": [],
            "move_ms": [],
        }

    def handle_game_end(self, cli_game_state: CliGameState) -> None:
        game_id = cli_game_state.game.id
        metrics = self._game_metrics.pop(game_id, None)
        if self.log_to_csv and metrics and metrics["move_ms"]:
            turns = len(metrics["move_ms"])
            survived = any(
                s.id == cli_game_state.you.id for s in cli_game_state.board.snakes
            )
            timeouts = sum(1 for ms in metrics["move_ms"] if ms > 500.0)
            append_csv_row(
                self.csv_log_path,
                [
                    "timestamp",
                    "game_id",
                    "turns",
                    "final_length",
                    "final_health",
                    "status",
                    "exploration_c",
                    "horizon_steps",
                    "time_budget_s",
                    "max_ucb1_iters",
                    "avg_iterations_per_turn",
                    "avg_max_tree_depth",
                    "avg_move_ms",
                    "max_move_ms",
                    "timeouts_over_500ms",
                ],
                [
                    datetime.now().isoformat(timespec="seconds"),
                    game_id,
                    turns,
                    cli_game_state.you.length,
                    cli_game_state.you.health,
                    "alive" if survived else "eliminated",
                    round(self.exploration_constant, 4),
                    self.rollout_horizon_steps,
                    self.total_move_time_budget_seconds,
                    self.max_ucb1_iterations,
                    round(sum(metrics["iters"]) / turns, 2),
                    round(sum(metrics["depth"]) / turns, 2),
                    round(sum(metrics["move_ms"]) / turns, 3),
                    round(max(metrics["move_ms"]), 3),
                    timeouts,
                ],
            )
            print(f"[UCB1 Tree] Logged game {game_id} -> {self.csv_log_path}")

    def select_move(self, cli_game_state: CliGameState) -> CliMoveDecision:
        move_selection_started_timestamp = time.perf_counter()

        own_head_coordinate = cli_game_state.you.head
        board_width = cli_game_state.board.width
        board_height = cli_game_state.board.height
        occupied_obstacle_coordinates = extract_occupied_obstacle_coordinates_full_observability(
            cli_game_state
        )
        lethal_head_danger_coordinates = identify_lethal_opponent_head_danger_coordinates(
            cli_game_state
        )

        all_in_bounds_moves = collect_in_bounds_neighbor_moves(
            own_head_coordinate,
            board_width,
            board_height,
        )
        non_colliding_candidate_moves: List[Tuple[CliBoardCoordinate, CardinalDirection]] = []
        for candidate_coordinate, candidate_direction in all_in_bounds_moves:
            candidate_coordinate_tuple = (candidate_coordinate.x, candidate_coordinate.y)
            if candidate_coordinate_tuple not in occupied_obstacle_coordinates:
                non_colliding_candidate_moves.append(
                    (candidate_coordinate, candidate_direction)
                )

        if not non_colliding_candidate_moves:
            return CliMoveDecision(move=CardinalDirection.UP)

        scored_candidate_moves: List[Tuple[float, CardinalDirection]] = []
        own_snake_length = cli_game_state.you.length
        own_snake_health = cli_game_state.you.health
        visible_food_coordinates: Set[Tuple[int, int]] = {
            (food_coordinate.x, food_coordinate.y)
            for food_coordinate in cli_game_state.board.food
        }
        board_center_x = board_width // 2
        board_center_y = board_height // 2

        for candidate_coordinate, candidate_direction in non_colliding_candidate_moves:
            candidate_coordinate_tuple = (candidate_coordinate.x, candidate_coordinate.y)
            heuristic_evaluation_score = 0.0

            if candidate_coordinate_tuple in lethal_head_danger_coordinates:
                heuristic_evaluation_score -= 500.0
            else:
                heuristic_evaluation_score += 50.0

            simulated_obstacles_after_step = set(occupied_obstacle_coordinates)
            simulated_obstacles_after_step.add(candidate_coordinate_tuple)
            reachable_space_cell_count = count_reachable_cells_via_flood_fill(
                candidate_coordinate,
                simulated_obstacles_after_step,
                board_width,
                board_height,
                maximum_cells_to_explore=250,
            )

            if reachable_space_cell_count < own_snake_length:
                heuristic_evaluation_score -= (
                    1000.0 + (own_snake_length - reachable_space_cell_count) * 20.0
                )
            else:
                heuristic_evaluation_score += reachable_space_cell_count * 5.0

            if visible_food_coordinates:
                nearest_food_manhattan_distance = min(
                    abs(food_x - candidate_coordinate.x) + abs(food_y - candidate_coordinate.y)
                    for food_x, food_y in visible_food_coordinates
                )
                if own_snake_health < 40:
                    heuristic_evaluation_score += 100.0 - nearest_food_manhattan_distance * 15.0
                else:
                    heuristic_evaluation_score += 30.0 - nearest_food_manhattan_distance * 2.0

            distance_from_board_center = abs(candidate_coordinate.x - board_center_x) + abs(
                candidate_coordinate.y - board_center_y
            )
            heuristic_evaluation_score += 10.0 - distance_from_board_center

            scored_candidate_moves.append((heuristic_evaluation_score, candidate_direction))

        scored_candidate_moves.sort(key=lambda scored_entry: scored_entry[0], reverse=True)
        selected_best_direction = scored_candidate_moves[0][1]

        # CHANGE [UCB1_TREE]: Replace flat 1-ply rollouts with full UCB1 tree search
        elapsed_heuristic_seconds = time.perf_counter() - move_selection_started_timestamp
        remaining_time_budget_seconds = (
            self.total_move_time_budget_seconds - elapsed_heuristic_seconds
        )
        total_iters = 0
        max_depth = 0

        if (
            remaining_time_budget_seconds > self.minimum_time_remaining_for_rollouts_seconds
            and len(scored_candidate_moves) > 1
        ):
            root = _UCB1TreeNode()
            deadline = move_selection_started_timestamp + self.total_move_time_budget_seconds
            horizon = max(1, self.rollout_horizon_steps)

            while time.perf_counter() < deadline:
                if self.max_ucb1_iterations > 0 and total_iters >= self.max_ucb1_iterations:
                    break
                sim_obstacles = set(occupied_obstacle_coordinates)
                node = root
                sx, sy = own_head_coordinate.x, own_head_coordinate.y
                depth = 0

                # Selection & Expansion
                while depth < horizon:
                    sim_obstacles.add((sx, sy))
                    legal = [
                        (d, sx + d.delta_x, sy + d.delta_y)
                        for d in CardinalDirection
                        if 0 <= sx + d.delta_x < board_width
                        and 0 <= sy + d.delta_y < board_height
                        and (sx + d.delta_x, sy + d.delta_y) not in sim_obstacles
                    ]
                    if not legal:
                        break
                    unexpanded = [item for item in legal if item[0] not in node.children]
                    if unexpanded:
                        d, sx, sy = random.choice(unexpanded)
                        child = _UCB1TreeNode(move=d, parent=node)
                        node.children[d] = child
                        node = child
                        depth += 1
                        break

                    parent_log_visits = math.log(max(1, node.visits))
                    best_item = max(
                        legal,
                        key=lambda item: (
                            (node.children[item[0]].reward / max(1, node.children[item[0]].visits))
                            + self.exploration_constant
                            * math.sqrt(
                                parent_log_visits / max(1, node.children[item[0]].visits)
                            )
                        ),
                    )
                    d, sx, sy = best_item
                    node = node.children[d]
                    depth += 1

                # Rollout from expanded leaf
                alive = True
                for _ in range(horizon - depth):
                    sim_obstacles.add((sx, sy))
                    nxt = [
                        (sx + d.delta_x, sy + d.delta_y)
                        for d in CardinalDirection
                        if 0 <= sx + d.delta_x < board_width
                        and 0 <= sy + d.delta_y < board_height
                        and (sx + d.delta_x, sy + d.delta_y) not in sim_obstacles
                    ]
                    if not nxt:
                        alive = False
                        break
                    sx, sy = random.choice(nxt)

                reward = 1.0 if alive else 0.0
                cursor: Optional[_UCB1TreeNode] = node
                while cursor is not None:
                    cursor.visits += 1
                    cursor.reward += reward
                    cursor = cursor.parent

                total_iters += 1
                if depth > max_depth:
                    max_depth = depth

            if root.children:
                refined = [
                    (
                        base_score
                        + (
                            (root.children[d].reward / max(1, root.children[d].visits)) * 200.0
                            if d in root.children
                            else 0.0
                        ),
                        d,
                    )
                    for base_score, d in scored_candidate_moves
                ]
                refined.sort(key=lambda entry: entry[0], reverse=True)
                selected_best_direction = refined[0][1]

        metrics = self._game_metrics.get(cli_game_state.game.id)
        if metrics is not None:
            metrics["iters"].append(float(total_iters))
            metrics["depth"].append(float(max_depth))
            metrics["move_ms"].append(
                (time.perf_counter() - move_selection_started_timestamp) * 1000.0
            )

        return CliMoveDecision(move=selected_best_direction)


def create_cli_mcts_flask_application(mcts_agent: CliMonteCarloTreeSearchAgent) -> Flask:
    flask_application = Flask("Battlesnake CLI UCB1 Tree")

    @flask_application.get("/")
    def on_info_request():
        include_name = "kilab" in request.args
        return mcts_agent.get_agent_info_payload(include_name=include_name)

    @flask_application.post("/start")
    def on_start_request():
        raw_payload = request.get_json()
        cli_game_state = CliGameState(**raw_payload)
        mcts_agent.handle_game_start(cli_game_state)
        return "ok"

    @flask_application.post("/move")
    def on_move_request():
        raw_payload = request.get_json()
        cli_game_state = CliGameState(**raw_payload)
        move_decision = mcts_agent.select_move(cli_game_state)
        return move_decision.model_dump()

    @flask_application.post("/end")
    def on_end_request():
        raw_payload = request.get_json()
        cli_game_state = CliGameState(**raw_payload)
        mcts_agent.handle_game_end(cli_game_state)
        return "ok"

    return flask_application


if __name__ == "__main__":
    server_port = int(os.environ.get("PORT", "8080"))
    if len(sys.argv) > 1:
        server_port = int(sys.argv[1])

    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    cli_mcts_agent = CliMonteCarloTreeSearchAgent()
    cli_flask_application = create_cli_mcts_flask_application(cli_mcts_agent)
    print(
        f"Running CLI UCB1 Tree (C={round(cli_mcts_agent.exploration_constant, 3)}) "
        f"at http://0.0.0.0:{server_port} (csv={cli_mcts_agent.csv_log_path})"
    )
    cli_flask_application.run(host="0.0.0.0", port=server_port, debug=False)
