"""
Flood-Fill-Guided Epsilon-Greedy Rollout Policy for Battlesnake CLI MCTS.

Parameters (env vars or defaults below):
    ROLLOUT_EPSILON=0.2                        # Random action probability epsilon in [0.0, 1.0]
    ROLLOUT_GUIDED_FLOOD_FILL_CAP=25           # Max BFS cells inspected per rollout neighbor
    ROLLOUT_ITERATIONS_BUDGET=0                # 0 = wall-clock per branch; >0 = fixed N across top branches
    TOTAL_MOVE_TIME_BUDGET_SECONDS=0.25        # Overall move budget (< 0.50s)
    ROLLOUT_BUDGET_PER_CANDIDATE_SECONDS=0.040 # Wall-clock budget per candidate branch
    ROLLOUT_HORIZON_STEPS=10                   # Playout depth H
    LOG_TO_CSV=1                               # 1 = write timestamped CSV log on /end
    LOG_DIR=logs                               # Output folder for CSV logs
"""

import csv
import logging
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

# CHANGE [EPSILON_GREEDY]: Tunable epsilon-greedy rollout & CSV log settings
DEFAULT_ROLLOUT_EPSILON = float(os.environ.get("ROLLOUT_EPSILON", "0.2"))
DEFAULT_ROLLOUT_GUIDED_FLOOD_FILL_CAP = int(
    os.environ.get("ROLLOUT_GUIDED_FLOOD_FILL_CAP", "25")
)
DEFAULT_ROLLOUT_ITERATIONS_BUDGET = int(os.environ.get("ROLLOUT_ITERATIONS_BUDGET", "0"))
DEFAULT_TOTAL_MOVE_TIME_BUDGET_SECONDS = float(
    os.environ.get("TOTAL_MOVE_TIME_BUDGET_SECONDS", "0.25")
)
DEFAULT_ROLLOUT_BUDGET_PER_CANDIDATE_SECONDS = float(
    os.environ.get("ROLLOUT_BUDGET_PER_CANDIDATE_SECONDS", "0.040")
)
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


# CHANGE [EPSILON_GREEDY]: Flood-fill-guided epsilon-greedy rollout step & CSV logger
def select_epsilon_greedy_rollout_next_coordinate(
    valid_next_coordinates: List[CliBoardCoordinate],
    simulated_obstacle_coordinates: Set[Tuple[int, int]],
    board_width: int,
    board_height: int,
    epsilon: float,
    flood_fill_cap: int,
) -> CliBoardCoordinate:
    if len(valid_next_coordinates) == 1 or random.random() < epsilon:
        return random.choice(valid_next_coordinates)

    scored_neighbors: List[Tuple[Tuple[int, int], CliBoardCoordinate]] = []
    for candidate_coord in valid_next_coordinates:
        free_exits = sum(
            1
            for onward_coord, _ in collect_in_bounds_neighbor_moves(
                candidate_coord, board_width, board_height
            )
            if (onward_coord.x, onward_coord.y) not in simulated_obstacle_coordinates
        )
        local_space = count_reachable_cells_via_flood_fill(
            candidate_coord,
            simulated_obstacle_coordinates,
            board_width,
            board_height,
            maximum_cells_to_explore=flood_fill_cap,
        )
        scored_neighbors.append(((1 if free_exits >= 2 else 0, local_space), candidate_coord))

    best_score = max(entry[0] for entry in scored_neighbors)
    best_candidates = [coord for score, coord in scored_neighbors if score == best_score]
    return random.choice(best_candidates)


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
        rollout_budget_per_candidate_seconds: float = DEFAULT_ROLLOUT_BUDGET_PER_CANDIDATE_SECONDS,
        rollout_horizon_steps: int = DEFAULT_ROLLOUT_HORIZON_STEPS,
        maximum_candidate_branches_for_rollout: int = 3,
        rollout_epsilon: float = DEFAULT_ROLLOUT_EPSILON,
        rollout_guided_flood_fill_cap: int = DEFAULT_ROLLOUT_GUIDED_FLOOD_FILL_CAP,
        rollout_iterations_budget: int = DEFAULT_ROLLOUT_ITERATIONS_BUDGET,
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
        # CHANGE [EPSILON_GREEDY]: Epsilon-greedy rollout params & CSV log path
        self.rollout_epsilon = max(0.0, min(1.0, rollout_epsilon))
        self.rollout_guided_flood_fill_cap = max(1, rollout_guided_flood_fill_cap)
        self.rollout_iterations_budget = rollout_iterations_budget
        self.log_to_csv = log_to_csv
        session_ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        eps_tag = f"{self.rollout_epsilon:.2f}".rstrip("0").rstrip(".")
        self.csv_log_path = log_dir / f"cli_epsilon_greedy_eps{eps_tag}_{session_ts}.csv"
        self._game_metrics: Dict[str, Dict[str, List[float]]] = {}

    def get_agent_info_payload(self, include_name: bool = False) -> Dict[str, str]:
        agent_info_payload: Dict[str, str] = {
            "apiversion": "1",
            "author": "BattlesnakeResearch",
            "color": "#FB923C",
            "head": "default",
            "tail": "default",
        }
        if include_name:
            agent_info_payload["name"] = (
                f"CLI Epsilon-Greedy Rollout (eps={self.rollout_epsilon})"
            )
        return agent_info_payload

    def handle_game_start(self, cli_game_state: CliGameState) -> None:
        self._game_metrics[cli_game_state.game.id] = {"rollouts": [], "move_ms": []}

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
                    "rollout_epsilon",
                    "guided_flood_fill_cap",
                    "horizon_steps",
                    "time_budget_s",
                    "rollout_budget_s",
                    "rollout_iterations_budget",
                    "avg_rollouts_per_turn",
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
                    round(self.rollout_epsilon, 4),
                    self.rollout_guided_flood_fill_cap,
                    self.rollout_horizon_steps,
                    self.total_move_time_budget_seconds,
                    self.rollout_budget_per_candidate_seconds,
                    self.rollout_iterations_budget,
                    round(sum(metrics["rollouts"]) / turns, 2),
                    round(sum(metrics["move_ms"]) / turns, 3),
                    round(max(metrics["move_ms"]), 3),
                    timeouts,
                ],
            )
            print(f"[Epsilon-Greedy] Logged game {game_id} -> {self.csv_log_path}")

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

        elapsed_heuristic_seconds = time.perf_counter() - move_selection_started_timestamp
        remaining_time_budget_seconds = (
            self.total_move_time_budget_seconds - elapsed_heuristic_seconds
        )
        total_rollouts_this_turn = 0

        if (
            remaining_time_budget_seconds > self.minimum_time_remaining_for_rollouts_seconds
            and len(scored_candidate_moves) > 1
        ):
            top_candidate_branches = scored_candidate_moves[
                : self.maximum_candidate_branches_for_rollout
            ]
            rollout_refined_scores: List[Tuple[float, CardinalDirection]] = []
            num_branches = len(top_candidate_branches)
            base_iters = self.rollout_iterations_budget // num_branches if self.rollout_iterations_budget > 0 else 0
            remainder_iters = self.rollout_iterations_budget % num_branches if self.rollout_iterations_budget > 0 else 0

            for branch_idx, (base_heuristic_score, candidate_direction) in enumerate(
                top_candidate_branches
            ):
                survived_simulation_count = 0
                completed_rollout_simulations = 0
                candidate_rollout_started_timestamp = time.perf_counter()
                branch_iter_target = (
                    base_iters + (1 if branch_idx < remainder_iters else 0)
                    if self.rollout_iterations_budget > 0
                    else 0
                )

                while (
                    completed_rollout_simulations < branch_iter_target
                    if self.rollout_iterations_budget > 0
                    else time.perf_counter() - candidate_rollout_started_timestamp
                    < self.rollout_budget_per_candidate_seconds
                ):
                    completed_rollout_simulations += 1
                    simulated_head_coordinate = CliBoardCoordinate(
                        x=own_head_coordinate.x + candidate_direction.delta_x,
                        y=own_head_coordinate.y + candidate_direction.delta_y,
                    )
                    simulated_obstacle_coordinates = set(occupied_obstacle_coordinates)
                    simulated_snake_remained_alive = True

                    for _ in range(self.rollout_horizon_steps):
                        simulated_obstacle_coordinates.add(
                            (simulated_head_coordinate.x, simulated_head_coordinate.y)
                        )
                        valid_rollout_next_coordinates = [
                            next_coordinate
                            for next_coordinate, _ in collect_in_bounds_neighbor_moves(
                                simulated_head_coordinate,
                                board_width,
                                board_height,
                            )
                            if (next_coordinate.x, next_coordinate.y)
                            not in simulated_obstacle_coordinates
                        ]
                        if not valid_rollout_next_coordinates:
                            simulated_snake_remained_alive = False
                            break
                        # CHANGE [EPSILON_GREEDY]: Flood-fill-guided epsilon-greedy choice
                        simulated_head_coordinate = select_epsilon_greedy_rollout_next_coordinate(
                            valid_rollout_next_coordinates,
                            simulated_obstacle_coordinates,
                            board_width,
                            board_height,
                            self.rollout_epsilon,
                            self.rollout_guided_flood_fill_cap,
                        )

                    if simulated_snake_remained_alive:
                        survived_simulation_count += 1

                total_rollouts_this_turn += completed_rollout_simulations
                rollout_survival_rate = (
                    survived_simulation_count / completed_rollout_simulations
                    if completed_rollout_simulations > 0
                    else 0.0
                )
                combined_refined_score = base_heuristic_score + (rollout_survival_rate * 200.0)
                rollout_refined_scores.append((combined_refined_score, candidate_direction))

            rollout_refined_scores.sort(key=lambda scored_entry: scored_entry[0], reverse=True)
            selected_best_direction = rollout_refined_scores[0][1]

        metrics = self._game_metrics.get(cli_game_state.game.id)
        if metrics is not None:
            metrics["rollouts"].append(float(total_rollouts_this_turn))
            metrics["move_ms"].append(
                (time.perf_counter() - move_selection_started_timestamp) * 1000.0
            )

        return CliMoveDecision(move=selected_best_direction)


def create_cli_mcts_flask_application(mcts_agent: CliMonteCarloTreeSearchAgent) -> Flask:
    flask_application = Flask("Battlesnake CLI Epsilon-Greedy Rollout")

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
        f"Running CLI Epsilon-Greedy Rollout (eps={cli_mcts_agent.rollout_epsilon}) "
        f"at http://0.0.0.0:{server_port} (csv={cli_mcts_agent.csv_log_path})"
    )
    cli_flask_application.run(host="0.0.0.0", port=server_port, debug=False)
