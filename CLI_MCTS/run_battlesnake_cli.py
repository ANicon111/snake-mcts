import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import requests

SNAKE_ONE_ENDPOINT_URL = "http://localhost:8080"
SNAKE_TWO_ENDPOINT_URL = "http://localhost:8081"
STANDARD_BOARD_WIDTH = 11
STANDARD_BOARD_HEIGHT = 11
HTTP_REQUEST_TIMEOUT_SECONDS = 2.0

DEFAULT_LOG_RESULTS_CSV = os.environ.get("LOG_RESULTS_CSV", "1").strip() == "1"
DEFAULT_LOG_DIR = Path(
    os.environ.get("LOG_DIR", str(Path(__file__).parent.parent.resolve() / "logs"))
)
DEFAULT_RESULTS_CSV_PATH = os.environ.get("RESULTS_CSV_PATH", "").strip()


def resolve_results_csv_path() -> Path:
    if DEFAULT_RESULTS_CSV_PATH:
        return Path(DEFAULT_RESULTS_CSV_PATH)
    date_stamp = datetime.now().strftime("%Y%m%d")
    return DEFAULT_LOG_DIR / f"cli_match_results_{date_stamp}.csv"


def append_match_result_csv(csv_path: Path, row: List[object]) -> None:
    headers = [
        "timestamp",
        "snake_1_name",
        "snake_1_url",
        "snake_2_name",
        "snake_2_url",
        "winner",
        "outcome",
        "turns",
        "snake_1_alive",
        "snake_1_elimination",
        "snake_1_final_length",
        "snake_1_final_health",
        "snake_1_avg_latency_ms",
        "snake_2_alive",
        "snake_2_elimination",
        "snake_2_final_length",
        "snake_2_final_health",
        "snake_2_avg_latency_ms",
        "duration_s",
    ]
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not csv_path.exists()
    with csv_path.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        if write_header:
            writer.writerow(headers)
        writer.writerow(row)


def resolve_battlesnake_cli_executable_path() -> str:
    script_directory = Path(__file__).parent.resolve()
    for base_directory in (script_directory, script_directory.parent):
        local_binary_path = base_directory / "battlesnake" / "battlesnake"
        if local_binary_path.exists():
            return str(local_binary_path)
    system_binary_path = shutil.which("battlesnake")
    if system_binary_path is not None:
        return system_binary_path
    raise FileNotFoundError(
        "Could not find 'battlesnake/battlesnake' in project root or 'battlesnake' on PATH."
    )


def fetch_snake_display_name(
    http_session: requests.Session, snake_endpoint_url: str, fallback_index: int
) -> str:
    try:
        info_response = http_session.get(
            f"{snake_endpoint_url}/",
            params={"kilab": "1"},
            timeout=HTTP_REQUEST_TIMEOUT_SECONDS,
        )
        info_response.raise_for_status()
        payload = info_response.json()
        if isinstance(payload, dict):
            name = str(payload.get("name", "")).strip()
            if name:
                return name
        port = urlparse(snake_endpoint_url).port
        return f"CLI Snake (port {port})" if port is not None else f"CLI Snake #{fallback_index + 1}"
    except requests.RequestException as connection_error:
        raise RuntimeError(
            f"Snake server at {snake_endpoint_url} is not reachable: {connection_error}"
        ) from connection_error


def disambiguate_snake_names(
    raw_names: List[str], snake_endpoint_urls: List[str]
) -> List[str]:
    counts: Dict[str, int] = {}
    for name in raw_names:
        counts[name] = counts.get(name, 0) + 1

    final_names: List[str] = []
    for name, url in zip(raw_names, snake_endpoint_urls):
        if counts[name] > 1:
            port = urlparse(url).port
            suffix = f" [:{port}]" if port is not None else f" [{url}]"
            final_names.append(f"{name}{suffix}")
        else:
            final_names.append(name)
    return final_names


def _infer_elimination_cause(
    snake_record: Dict[str, Any],
    last_frame: Dict[str, Any],
    snake_name: str,
) -> str:
    board = last_frame.get("board") or {}
    width = int(board.get("width", STANDARD_BOARD_WIDTH) or STANDARD_BOARD_WIDTH)
    height = int(board.get("height", STANDARD_BOARD_HEIGHT) or STANDARD_BOARD_HEIGHT)
    head = snake_record.get("head") or {}
    hx = head.get("x")
    hy = head.get("y")
    health = int(snake_record.get("health", 100) or 0)

    if hx is not None and hy is not None:
        if hx < 0 or hx >= width or hy < 0 or hy >= height:
            return "wall-collision"
    if health <= 0:
        return "out-of-health"

    body = snake_record.get("body") or []
    if hx is not None and hy is not None:
        for seg in body[1:]:
            if seg.get("x") == hx and seg.get("y") == hy:
                return "snake-self-collision"
        for other in board.get("snakes") or []:
            if other.get("name") == snake_name:
                continue
            other_head = other.get("head") or {}
            if other_head.get("x") == hx and other_head.get("y") == hy:
                return "head-collision"
            for seg in (other.get("body") or [])[1:]:
                if seg.get("x") == hx and seg.get("y") == hy:
                    return "snake-collision"

    return "eliminated"


def _extract_snake_summary(
    frames: List[Dict[str, Any]],
    summary: Optional[Dict[str, Any]],
    snake_name: str,
) -> Dict[str, Any]:
    latencies: List[float] = []
    last_record: Optional[Dict[str, Any]] = None
    last_you_record: Optional[Dict[str, Any]] = None

    for frame in frames:
        turn_num = int(frame.get("turn", 0) or 0)
        board = frame.get("board") or {}
        snakes_in_frame = board.get("snakes") or frame.get("snakes") or frame.get("Snakes") or []
        for s in snakes_in_frame:
            if s.get("name", s.get("Name")) == snake_name:
                last_record = s
                if turn_num > 0:
                    lat_raw = s.get("latency", s.get("Latency"))
                    if lat_raw not in (None, ""):
                        try:
                            latencies.append(float(str(lat_raw).rstrip("ms")))
                        except ValueError:
                            pass
        you_obj = frame.get("you")
        if isinstance(you_obj, dict) and you_obj.get("name") == snake_name:
            last_you_record = you_obj

    if summary:
        for s in summary.get("snakes") or summary.get("Snakes") or []:
            if s.get("name", s.get("Name")) == snake_name:
                last_record = s

    # Prefer the final 'you' snapshot if available (it retains the fatal turn head/health)
    final_record = last_you_record if last_you_record is not None else last_record
    if final_record is None:
        return {
            "alive": False,
            "elimination": "unknown",
            "length": 0,
            "health": 0,
            "avg_latency_ms": round(sum(latencies) / len(latencies), 3) if latencies else 0.0,
        }

    # Determine alive status from final frame board + summary
    last_frame = frames[-1] if frames else {}
    last_board_snakes = (last_frame.get("board") or {}).get("snakes") or []
    alive_names_in_last_frame = {
        s.get("name", s.get("Name")) for s in last_board_snakes
    }

    if summary is not None and ("isDraw" in summary or "winnerName" in summary):
        is_draw = bool(summary.get("isDraw", False))
        w_name = str(summary.get("winnerName", "") or "").strip()
        alive = (not is_draw) and (w_name == snake_name)
    else:
        alive = snake_name in alive_names_in_last_frame

    death = final_record.get("death") or final_record.get("Death")
    if alive:
        cause = "alive"
    elif isinstance(death, dict):
        cause = str(death.get("cause") or death.get("Cause") or "eliminated")
    elif last_you_record is not None and frames:
        cause = _infer_elimination_cause(last_you_record, last_frame, snake_name)
    else:
        cause = "eliminated"

    body = final_record.get("body") or final_record.get("Body") or []
    length_val = final_record.get("length", final_record.get("Length"))
    if length_val is None:
        length_val = len(body)

    return {
        "alive": alive,
        "elimination": cause,
        "length": int(length_val or 0),
        "health": int(final_record.get("health", final_record.get("Health", 0)) or 0),
        "avg_latency_ms": round(sum(latencies) / len(latencies), 3) if latencies else 0.0,
    }


def parse_battlesnake_output_log(
    output_path: Path, snake_names: List[str]
) -> Dict[str, Any]:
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
            if "isDraw" in obj or "winnerId" in obj or "winnerName" in obj:
                summary = obj
            elif isinstance(obj.get("board"), dict) or "snakes" in obj or "Snakes" in obj:
                frames.append(obj)

    turns = 0
    if summary and summary.get("turn") is not None:
        turns = int(summary["turn"])
    elif frames:
        turns = max(int(f.get("turn", f.get("Turn", 0)) or 0) for f in frames)

    s1 = _extract_snake_summary(frames, summary, snake_names[0])
    s2 = _extract_snake_summary(frames, summary, snake_names[1])

    winner_name = "draw"
    outcome = "draw"
    if summary:
        is_draw = bool(summary.get("isDraw", False))
        w_name = str(summary.get("winnerName", "") or "").strip()
        if not is_draw and w_name:
            winner_name = w_name
            if w_name == snake_names[0]:
                outcome = "win_snake_1"
            elif w_name == snake_names[1]:
                outcome = "win_snake_2"
    elif s1["alive"] and not s2["alive"]:
        winner_name = snake_names[0]
        outcome = "win_snake_1"
    elif s2["alive"] and not s1["alive"]:
        winner_name = snake_names[1]
        outcome = "win_snake_2"

    return {
        "turns": turns,
        "winner": winner_name,
        "outcome": outcome,
        "snake_1": s1,
        "snake_2": s2,
    }


def run_battlesnake_cli_match(snake_endpoint_urls: List[str]) -> None:
    match_started = time.perf_counter()
    http_session = requests.Session()
    raw_names = [
        fetch_snake_display_name(http_session, url, idx)
        for idx, url in enumerate(snake_endpoint_urls)
    ]
    snake_names = disambiguate_snake_names(raw_names, snake_endpoint_urls)
    print(
        f"Matchup: {snake_names[0]} ({snake_endpoint_urls[0]}) "
        f"vs. {snake_names[1]} ({snake_endpoint_urls[1]})"
    )

    os.chdir(Path(__file__).parent.resolve())
    battlesnake_cli_executable = resolve_battlesnake_cli_executable_path()

    with tempfile.NamedTemporaryFile(
        prefix="battlesnake_cli_", suffix=".json", delete=False
    ) as tmp_file:
        temp_output_path = Path(tmp_file.name)

    try:
        cli_command = [
            battlesnake_cli_executable,
            "play",
            "-W",
            str(STANDARD_BOARD_WIDTH),
            "-H",
            str(STANDARD_BOARD_HEIGHT),
            "-v",
            "-o",
            str(temp_output_path),
            "--name",
            snake_names[0],
            "--url",
            snake_endpoint_urls[0],
            "--name",
            snake_names[1],
            "--url",
            snake_endpoint_urls[1],
        ]
        subprocess.run(cli_command, check=False)

        if DEFAULT_LOG_RESULTS_CSV:
            duration_s = time.perf_counter() - match_started
            parsed = parse_battlesnake_output_log(temp_output_path, snake_names)
            s1 = parsed["snake_1"]
            s2 = parsed["snake_2"]
            csv_path = resolve_results_csv_path()
            append_match_result_csv(
                csv_path,
                [
                    datetime.now().isoformat(timespec="seconds"),
                    snake_names[0],
                    snake_endpoint_urls[0],
                    snake_names[1],
                    snake_endpoint_urls[1],
                    parsed["winner"],
                    parsed["outcome"],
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
            print(
                f"Match result ({parsed['outcome']}, turns={parsed['turns']}) "
                f"logged -> {csv_path}"
            )
    finally:
        if temp_output_path.exists():
            temp_output_path.unlink()


if __name__ == "__main__":
    configured_snake_endpoints = [SNAKE_ONE_ENDPOINT_URL, SNAKE_TWO_ENDPOINT_URL]
    if len(sys.argv) == 3:
        configured_snake_endpoints = [
            f"http://localhost:{sys.argv[1]}",
            f"http://localhost:{sys.argv[2]}",
        ]
    run_battlesnake_cli_match(configured_snake_endpoints)
