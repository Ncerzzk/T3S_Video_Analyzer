#!/usr/bin/env python3
"""Split a fixed-camera T3S recording at stable scoreboard changes.

Requires Python 3.10+, NumPy, OpenCV, and ffmpeg/ffprobe on PATH. If no input is
given, process the video files next to this script.
"""

import argparse
import csv
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from racket_hits import racket_hit_times
from report import write_report
from scoreboard_locator import (
    BOARD_HEIGHT, BOARD_WIDTH, CHANGE_THRESHOLD, FRAME_HEIGHT, FRAME_WIDTH, SMALL_VISIBLE_CHANGE,
    Board, BoardView, Score, Signature, digit_colors, locate_opening_scoreboard,
)


VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".m4v", ".webm"}
DETECTION_FPS = 10
STABLE_FRAMES = 3
CSV_COLUMNS = (
    "source", "clip", "game", "point", "start_sec", "score_update_sec",
    "end_sec", "duration_sec", "racket_hits", "winner", "estimated_score", "boundary",
)

@dataclass(frozen=True)
class Reading:
    time: float
    score: Score
    inner_serves: bool
    match_marker: bool


@dataclass(frozen=True)
class Point:
    game: int
    tally: tuple[int, int]
    start: float
    score_update: float
    end: float
    winner: str
    boundary: str


def video_duration(source: Path) -> float:
    result = subprocess.run(
        [video_tool("ffprobe"), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=index:format=duration", "-of", "json", str(source)],
        check=True, capture_output=True,
    )
    metadata = json.loads(result.stdout)
    duration = float(metadata.get("format", {}).get("duration", 0))
    if not metadata.get("streams") or not math.isfinite(duration) or duration <= 0:
        raise ValueError(f"无法读取视频轨道或时长：{source}")
    return duration


def manual_signature(raw: bytes, mirrored: bool) -> Signature | None:
    rgb = np.frombuffer(raw, dtype=np.uint8).reshape(BOARD_HEIGHT, BOARD_WIDTH, 3)
    pink_digits, blue_digits = digit_colors(rgb)

    # Normalize both camera angles to the fully visible side and the edge side.
    inner, outer = (blue_digits, pink_digits) if mirrored else (pink_digits, blue_digits)
    areas = (inner[:94, :116], outer[40:136, 93:], inner[88:139, :58], outer[126:175, 57:122])
    masks = tuple(int.from_bytes(np.packbits(area).tobytes(), "little") for area in areas)
    inner_points, outer_points, inner_games, outer_games = masks
    # A settings menu can leave a sliver of a game digit visible on the opposite view.
    min_game_pixels = 140 if mirrored else 30
    if inner_points.bit_count() < 80 or min(inner_games.bit_count(), outer_games.bit_count()) < min_game_pixels:
        return None
    serve_area = rgb[:82, 45:116]
    inner_serves = np.count_nonzero(np.all(serve_area > 185, axis=2)) > 30
    # On the opposite view the game-length label is fully visible. It appears
    # when the setup is complete and match scoring starts.
    match_marker = False
    if mirrored:
        center = rgb[106:163, 38:84]
        minimum = np.min(center, axis=2)
        match_marker = np.count_nonzero((minimum > 140) & (np.max(center, axis=2) - minimum < 40)) > 70
    return (inner_points, outer_points, inner_games, outer_games), inner_serves, match_marker


def video_tool(name: str) -> str:
    bundled = os.environ.get("PINGPONG_FFMPEG_DIR")
    if bundled:
        return str(Path(bundled) / f"{name}.exe")
    return name


def changed_masks(
    before: tuple[int, ...], after: tuple[int, ...], outside_threshold: float,
) -> tuple[bool, ...]:
    # Adjacent outside scores can differ only in a small visible part of the digit.
    return tuple(
        (old ^ new).bit_count() > (outside_threshold if i == 1 else CHANGE_THRESHOLD) * (old | new).bit_count()
        for i, (old, new) in enumerate(zip(before, after))
    )


def read_scoreboard(
    source: Path, board: BoardView | Board, outside_threshold: float, manual_mirror: bool,
) -> list[Reading]:
    if isinstance(board, BoardView):
        x, y, width, height = board.crop
        output_width, output_height = width, height
    else:
        x, y, width, height = board
        output_width, output_height = BOARD_WIDTH, BOARD_HEIGHT
    # Coordinates are relative to a 1920×1080 reference, independent of recording resolution.
    filters = (
        f"fps={DETECTION_FPS}:start_time=0,"
        f"crop=iw*{width}/{FRAME_WIDTH}:ih*{height}/{FRAME_HEIGHT}:"
        f"iw*{x}/{FRAME_WIDTH}:ih*{y}/{FRAME_HEIGHT}:exact=1,"
        f"scale={output_width}:{output_height}"
    )
    if manual_mirror:
        filters += ",hflip"
    command = [
        video_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(source),
        "-map", "0:v:0", "-an", "-vf", filters, "-c:v", "rawvideo", "-threads", "1",
        "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
    ]
    frame_bytes = output_width * output_height * 3
    readings = []
    candidate = None
    candidate_frame = 0
    frame = 0
    with subprocess.Popen(command, stdout=subprocess.PIPE) as decoder:
        try:
            while raw := decoder.stdout.read(frame_bytes):
                if len(raw) != frame_bytes:
                    raise ValueError(f"计分牌画面解码不完整：{source}")
                observation = board.signature(raw) if isinstance(board, BoardView) else manual_signature(raw, manual_mirror)
                if observation is None:
                    candidate = None
                    frame += 1
                    continue
                score, inner_serves, match_marker = observation
                if (readings and inner_serves == readings[-1].inner_serves
                        and match_marker == readings[-1].match_marker
                        and not any(changed_masks(readings[-1].score, score, outside_threshold))):
                    candidate = None
                elif (candidate is None or observation[1:] != candidate[1:]
                      or any(changed_masks(candidate[0], score, outside_threshold))):
                    candidate = observation
                    candidate_frame = frame
                elif frame - candidate_frame + 1 >= STABLE_FRAMES:
                    readings.append(Reading(candidate_frame / DETECTION_FPS, *candidate))
                    candidate = None
                frame += 1
        except BaseException:
            decoder.kill()
            raise
        if decoder.wait():
            raise ValueError(f"FFmpeg 未能读取计分牌：{source}")
    return readings


def won_game(score: tuple[int, int], target: int) -> bool:
    return max(score) >= target and abs(score[0] - score[1]) >= 2


def split_points(
    readings: list[Reading], duration: float, initial_score: tuple[int, int],
    target: int, post_roll: float, inside_is_blue: bool, outside_threshold: float,
) -> tuple[list[Point], list[float]]:
    marker = next((i for i, reading in enumerate(readings) if reading.match_marker), None)
    # Discard setup scores when the game label appears together with a score reset.
    # A label that becomes readable later must not shift an already detected start.
    has_match_marker = marker is not None and (
        marker == 0 or any(changed_masks(readings[marker - 1].score, readings[marker].score, outside_threshold))
    )
    opening = marker if has_match_marker else 0
    readings = readings[opening:]
    if len(readings) < 2:
        raise ValueError("没有找到稳定的比分变化。请检查计分牌是否在录制过程中保持可见和固定。")

    tally = initial_score[::-1] if inside_is_blue else initial_score
    zero = readings[0].score[:2] if tally == (0, 0) else None
    start = readings[0].time + (post_roll if opening else 0)
    game = 1
    points = []
    resets = []
    for index in range(1, len(readings)):
        before, after = readings[index - 1], readings[index]
        if has_match_marker and not before.match_marker:
            if after.match_marker:
                game += int(tally != (0, 0))
                tally, zero = (0, 0), after.score[:2]
                start = after.time + post_roll
            continue
        red, blue, red_game, blue_game = changed_masks(before.score, after.score, outside_threshold)
        reached_zero = zero is not None and not any(changed_masks(zero, after.score[:2], outside_threshold))
        reset = red_game or blue_game or (red and blue) or (reached_zero and (red or blue))
        boundary = "score_change"
        if not (red or blue or reset):
            # At deuce the serve alternates on each point. The outside units
            # digit can be off-screen while the inside serve indicator is visible.
            if (before.inner_serves == after.inner_serves or min(tally) < target - 1
                    or abs(tally[0] - tally[1]) > 1):
                continue
            blue = True
            boundary = "serve_change_inferred"

        end = min(duration, after.time + post_roll)
        if index + 1 < len(readings):
            end = min(end, (after.time + readings[index + 1].time) / 2)

        if reset:
            # T3S can clear the score on the winning point without displaying the final tally.
            for next_tally, winner in (((tally[0] + 1, tally[1]), "red"),
                                       ((tally[0], tally[1] + 1), "blue")):
                if (red or blue) and not won_game(tally, target) and won_game(next_tally, target):
                    points.append(Point(game, next_tally, start, after.time, end,
                                        winner, "game_end_inferred"))
                    break
            if tally != (0, 0):
                game += 1
            resets.append(after.time)
            zero = after.score[:2]
            tally = (0, 0)
        else:
            tally = (tally[0] + int(red), tally[1] + int(blue))
            points.append(Point(game, tally, start, after.time, end,
                                "red" if red else "blue", boundary))
        start = end
    if not points:
        raise ValueError("检测到计分牌变化，但没有找到可导出的得分回合。")
    if inside_is_blue:
        points = [
            replace(point, tally=point.tally[::-1], winner="blue" if point.winner == "red" else "red")
            for point in points
        ]
    return points, resets


def point_name(index: int, point: Point) -> str:
    return f"{index:03d}_game{point.game:02d}_point{sum(point.tally):02d}.mp4"


def hits_in_range(hits: list[float] | None, start: float, end: float) -> int | None:
    if hits is None:
        return None
    return bisect_left(hits, end) - bisect_left(hits, start)


def csv_rows(
    source: Path, points: list[Point], hits: list[float] | None, durations: list[float] | None = None,
):
    for index, point in enumerate(points, 1):
        red, blue = point.tally
        duration = point.end - point.start if durations is None else durations[index - 1]
        yield (
            source.name, point_name(index, point), point.game, sum(point.tally),
            f"{point.start:.3f}", f"{point.score_update:.3f}", f"{point.end:.3f}",
            f"{duration:.3f}", hits_in_range(hits, point.start, point.end),
            point.winner, f"{red}:{blue}", point.boundary,
        )


def export_point(source: Path, path: Path, point: Point) -> float:
    subprocess.run(
        [video_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
         "-ss", f"{point.start:.6f}", "-i", str(source), "-t", f"{point.end - point.start:.6f}",
         "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264", "-preset", "veryfast",
         "-crf", "18", "-pix_fmt", "yuv420p", "-threads", "2",
         "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(path)],
        check=True,
    )
    return video_duration(path)


def export_points(
    source: Path, destination: Path, points: list[Point], hits: list[float] | None, jobs: int,
) -> None:
    if destination.exists():
        raise FileExistsError(f"输出目录已存在，可用 --output 另选目录：{destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".pingpong-", dir=destination.parent) as temporary:
        work = Path(temporary) / "clips"
        work.mkdir()
        durations = []
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            tasks = [
                pool.submit(export_point, source, work / point_name(index, point), point)
                for index, point in enumerate(points, 1)
            ]
            for completed, task in enumerate(tasks, 1):
                durations.append(task.result())
                if completed % 10 == 0 or completed == len(points):
                    print(f"已导出 {completed}/{len(points)} 球", file=sys.stderr, flush=True)
        rows = list(csv_rows(source, points, hits, durations))
        with (work / "points.csv").open("w", newline="", encoding="utf-8-sig") as manifest:
            writer = csv.writer(manifest)
            writer.writerow(CSV_COLUMNS)
            writer.writerows(rows)
        write_report(work, source.name, rows, CSV_COLUMNS)
        if destination.exists():
            raise FileExistsError(f"输出目录已存在：{destination}")
        work.rename(destination)


def main() -> int:
    parser = argparse.ArgumentParser(description="按 T3S 固定机位录屏的比分，逐球导出 MP4。")
    parser.add_argument("input", type=Path, nargs="?", default=Path(__file__).absolute().parent,
                        help="单个视频或素材目录，默认扫描程序所在目录")
    parser.add_argument("-o", "--output", type=Path, help="输出目录，默认放在每个源视频旁")
    parser.add_argument("--dry-run", action="store_true", help="只把切点表写到标准输出")
    parser.add_argument("--board", type=int, nargs=4, metavar=("X", "Y", "W", "H"),
                        help="手动指定计分区域，以 1920×1080 为参考坐标。默认从片头检测。")
    parser.add_argument("--mirror-board", action="store_true",
                        help="用 --board 手动指定反向观战视角的计分区域")
    parser.add_argument("--initial-score", type=int, nargs=2, metavar=("RED", "BLUE"),
                        default=(0, 0), help="从一局中途开始录制时填写起始比分")
    parser.add_argument("--points-to-win", type=int, default=11, help="每局胜分，默认 11 分，需领先 2 分")
    parser.add_argument("--post-roll", type=float, default=0.25, help="比分变化后保留的秒数，默认 0.25")
    parser.add_argument("--jobs", type=int, default=2, help="同时导出的片段数，默认 2")
    args = parser.parse_args()

    if args.board:
        x, y, width, height = args.board
        if (min(x, y) < 0 or min(width, height) <= 0
                or x + width > FRAME_WIDTH or y + height > FRAME_HEIGHT):
            parser.error("--board 必须位于 1920×1080 的参考画面内")
    elif args.mirror_board:
        parser.error("--mirror-board 必须和 --board 一起使用")
    if (min(args.initial_score) < 0 or args.points_to_win < 2 or args.jobs < 1
            or not math.isfinite(args.post_roll) or args.post_roll < 0):
        parser.error("请检查起始比分、胜分、尾部保留时长和并发数")
    for executable in ("ffmpeg", "ffprobe"):
        if not shutil.which(video_tool(executable)):
            parser.error(f"PATH 中找不到 {executable}")

    input_path = args.input.absolute()
    batch = input_path.is_dir()
    sources = sorted(
        path for path in input_path.iterdir()
        if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS
    ) if batch else [input_path] if input_path.is_file() else []
    if not sources:
        parser.error(f"没有找到视频：{input_path}")

    writer = csv.writer(sys.stdout, lineterminator="\n")
    if args.dry_run:
        writer.writerow(CSV_COLUMNS)
    failed = False
    for source in sources:
        try:
            folder_name = f"{source.name}_逐球"
            destination = source.with_name(folder_name)
            if args.output:
                destination = args.output / folder_name if batch else args.output
            if not args.dry_run and destination.exists():
                raise FileExistsError(f"输出目录已存在，可用 --output 另选目录：{destination}")
            print(f"分析 {source.name}", file=sys.stderr, flush=True)
            duration = video_duration(source)
            if args.board:
                board = tuple(args.board)
                inside_is_blue = args.mirror_board
                outside_threshold = SMALL_VISIBLE_CHANGE if args.mirror_board else CHANGE_THRESHOLD
            else:
                board = locate_opening_scoreboard(source, video_tool("ffmpeg"))
                inside_is_blue = board.inside_is_blue
                outside_threshold = board.outside_threshold
            print("已确定计分牌位置，正在按比分切分", file=sys.stderr, flush=True)
            readings = read_scoreboard(source, board, outside_threshold, args.mirror_board)
            points, resets = split_points(
                readings, duration, tuple(args.initial_score), args.points_to_win, args.post_roll,
                inside_is_blue, outside_threshold,
            )
            print(f"{len(points)} 球，{len(resets)} 次比分重置", file=sys.stderr, flush=True)
            print("正在从音轨统计板数", file=sys.stderr, flush=True)
            hits = racket_hit_times(source, video_tool("ffmpeg"))
            if args.dry_run:
                writer.writerows(csv_rows(source, points, hits))
            else:
                export_points(source, destination.absolute(), points, hits, args.jobs)
                print(destination.absolute(), flush=True)
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            print(f"{source.name} 处理失败：{error}", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    # Electron reads the worker's redirected streams as UTF-8, including on Windows.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
