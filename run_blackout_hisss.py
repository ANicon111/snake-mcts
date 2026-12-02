import sys
import time
from typing import Dict, List, Tuple

import hisss
import requests

SNAKE_ONE_ENDPOINT_URL = "http://localhost:8080"
SNAKE_TWO_ENDPOINT_URL = "http://localhost:8081"
STANDARD_BOARD_WIDTH = 11
STANDARD_BOARD_HEIGHT = 11
STANDARD_PLAYER_COUNT = 2
HTTP_REQUEST_TIMEOUT_SECONDS = 0.50

DIRECTION_STRING_TO_HISSS_ACTION: Dict[str, int] = {
    "up": hisss.UP,
    "down": hisss.DOWN,
    "left": hisss.LEFT,
    "right": hisss.RIGHT,
}


def create_two_player_eleven_by_eleven_blackout_configuration():
    if hasattr(hisss, "restricted_duel_config"):
        blackout_game_configuration = hisss.restricted_duel_config()
    else:
        blackout_game_configuration = hisss.restricted_standard_config()
        for per_player_attribute_name in (
            "init_snake_len",
            "init_snake_pos",
            "init_snake_health",
            "init_snake_dir",
            "snake_colors",
        ):
            if hasattr(blackout_game_configuration, per_player_attribute_name):
                current_value = getattr(
                    blackout_game_configuration, per_player_attribute_name
                )
                if isinstance(current_value, list):
                    setattr(
                        blackout_game_configuration,
                        per_player_attribute_name,
                        current_value[:STANDARD_PLAYER_COUNT],
                    )
        for player_count_attribute_name in (
            "num_players",
            "num_snakes",
            "player_count",
        ):
            if hasattr(blackout_game_configuration, player_count_attribute_name):
                setattr(
                    blackout_game_configuration,
                    player_count_attribute_name,
                    STANDARD_PLAYER_COUNT,
                )

    blackout_game_configuration.all_actions_legal = True
    for width_attribute_name in ("w", "width", "board_width"):
        if hasattr(blackout_game_configuration, width_attribute_name):
            setattr(
                blackout_game_configuration, width_attribute_name, STANDARD_BOARD_WIDTH
            )
    for height_attribute_name in ("h", "height", "board_height"):
        if hasattr(blackout_game_configuration, height_attribute_name):
            setattr(
                blackout_game_configuration,
                height_attribute_name,
                STANDARD_BOARD_HEIGHT,
            )
    return blackout_game_configuration


def verify_snake_server_is_reachable(
    http_session: requests.Session, snake_endpoint_url: str
) -> None:
    try:
        info_response = http_session.get(
            f"{snake_endpoint_url}/",
            timeout=HTTP_REQUEST_TIMEOUT_SECONDS * 4,
        )
        info_response.raise_for_status()
    except requests.RequestException as connection_error:
        raise RuntimeError(
            f"Snake server at {snake_endpoint_url} is not reachable: {connection_error}"
        ) from connection_error


def send_start_notification(
    http_session: requests.Session,
    snake_endpoint_url: str,
    initial_state_json_payload: str,
) -> None:
    try:
        http_session.post(
            f"{snake_endpoint_url}/start",
            data=initial_state_json_payload,
            headers={"Content-Type": "application/json"},
            timeout=HTTP_REQUEST_TIMEOUT_SECONDS * 2,
        )
    except requests.RequestException as request_error:
        print(
            f"Warning: /start request failed for {snake_endpoint_url}: {request_error}"
        )


def request_snake_move_action(
    http_session: requests.Session,
    snake_endpoint_url: str,
    turn_state_json_payload: str,
    player_index: int,
) -> Tuple[int, float]:
    request_started_timestamp = time.perf_counter()
    try:
        move_response = http_session.post(
            f"{snake_endpoint_url}/move",
            data=turn_state_json_payload,
            headers={"Content-Type": "application/json"},
            timeout=HTTP_REQUEST_TIMEOUT_SECONDS,
        )
        move_response.raise_for_status()
        response_payload = move_response.json()
        chosen_direction_string = str(response_payload.get("move", "up")).lower()
        elapsed_milliseconds = (
            time.perf_counter() - request_started_timestamp
        ) * 1000.0
        if chosen_direction_string in DIRECTION_STRING_TO_HISSS_ACTION:
            return (
                DIRECTION_STRING_TO_HISSS_ACTION[chosen_direction_string],
                elapsed_milliseconds,
            )
        print(
            f"Warning: Player {player_index} ({snake_endpoint_url}) returned invalid move "
            f"'{chosen_direction_string}'; falling back to 'up'."
        )
        return hisss.UP, elapsed_milliseconds
    except (requests.RequestException, ValueError) as request_error:
        elapsed_milliseconds = (
            time.perf_counter() - request_started_timestamp
        ) * 1000.0
        print(
            f"Warning: Player {player_index} ({snake_endpoint_url}) /move error "
            f"({request_error}); falling back to 'up'."
        )
        return hisss.UP, elapsed_milliseconds


def send_end_notification(
    http_session: requests.Session,
    snake_endpoint_url: str,
    final_state_json_payload: str,
) -> None:
    try:
        http_session.post(
            f"{snake_endpoint_url}/end",
            data=final_state_json_payload,
            headers={"Content-Type": "application/json"},
            timeout=HTTP_REQUEST_TIMEOUT_SECONDS * 2,
        )
    except requests.RequestException as request_error:
        print(f"Warning: /end request failed for {snake_endpoint_url}: {request_error}")


def run_blackout_http_match(snake_endpoint_urls: List[str]) -> None:
    http_session = requests.Session()
    for snake_endpoint_url in snake_endpoint_urls:
        verify_snake_server_is_reachable(http_session, snake_endpoint_url)

    blackout_game_configuration = (
        create_two_player_eleven_by_eleven_blackout_configuration()
    )
    blackout_environment = hisss.BattleSnakeGame(blackout_game_configuration)

    for player_index, snake_endpoint_url in enumerate(snake_endpoint_urls):
        initial_state_json_payload = hisss.to_battlesnake_json(
            blackout_environment, player_index
        )
        send_start_notification(
            http_session, snake_endpoint_url, initial_state_json_payload
        )

    blackout_environment.render()
    latency_history_by_player: Dict[int, List[float]] = {
        player_index: [] for player_index in range(len(snake_endpoint_urls))
    }

    while not blackout_environment.is_terminal():
        selected_actions_for_turn: List[int] = []
        for player_index, snake_endpoint_url in enumerate(snake_endpoint_urls):
            if not blackout_environment.is_player_at_turn(player_index):
                continue
            turn_state_json_payload = hisss.to_battlesnake_json(
                blackout_environment,
                player_index,
                include_eliminated=True,
            )
            chosen_hisss_action, elapsed_milliseconds = request_snake_move_action(
                http_session,
                snake_endpoint_url,
                turn_state_json_payload,
                player_index,
            )
            latency_history_by_player[player_index].append(elapsed_milliseconds)
            selected_actions_for_turn.append(chosen_hisss_action)

        blackout_environment.step(actions=tuple(selected_actions_for_turn))
        blackout_environment.render()

    for player_index, snake_endpoint_url in enumerate(snake_endpoint_urls):
        final_state_json_payload = hisss.to_battlesnake_json(
            blackout_environment,
            player_index,
            include_eliminated=True,
        )
        send_end_notification(
            http_session, snake_endpoint_url, final_state_json_payload
        )

    elimination_events_by_player = blackout_environment.get_state().elimination_events
    if elimination_events_by_player is not None:
        for player_index, elimination_event in elimination_events_by_player.items():
            print(
                f"Snake {player_index} ({snake_endpoint_urls[player_index]}): {elimination_event}"
            )

    print(f"\nSnakes alive at the end: {blackout_environment.players_alive()}")
    for player_index, snake_endpoint_url in enumerate(snake_endpoint_urls):
        player_latencies = latency_history_by_player[player_index]
        if player_latencies:
            average_latency_ms = sum(player_latencies) / len(player_latencies)
            maximum_latency_ms = max(player_latencies)
            print(
                f"Snake {player_index} ({snake_endpoint_url}) latency: "
                f"avg={average_latency_ms:.2f}ms, max={maximum_latency_ms:.2f}ms, turns={len(player_latencies)}"
            )


if __name__ == "__main__":
    configured_snake_endpoints = [SNAKE_ONE_ENDPOINT_URL, SNAKE_TWO_ENDPOINT_URL]
    if len(sys.argv) == 3:
        configured_snake_endpoints = [
            f"http://localhost:{sys.argv[1]}",
            f"http://localhost:{sys.argv[2]}",
        ]
    run_blackout_http_match(configured_snake_endpoints)
