"""Find the T3S scoreboard from its panel and colored score glyphs."""

from dataclasses import dataclass
from pathlib import Path
import subprocess

import cv2
import numpy as np


FRAME_WIDTH, FRAME_HEIGHT = 1920, 1080
BOARD_WIDTH, BOARD_HEIGHT = 152, 180  # Reference dimensions of the manual crop.
CHANGE_THRESHOLD = 0.17
SMALL_VISIBLE_CHANGE = 0.048

Board = tuple[int, int, int, int]
Score = tuple[int, int, int, int]
Signature = tuple[Score, bool, bool]


def digit_colors(frame: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    red, green, blue = frame.astype(np.int16).transpose(2, 0, 1)
    pink = (red > 135) & (red - green > 36) & (red - blue > 21)
    purple = (blue > 135) & (blue - red > 16) & (blue - green > 24)
    return pink, purple


@dataclass(frozen=True)
class Digit:
    area: int
    center: np.ndarray
    left: int
    right: int


@dataclass(frozen=True)
class BoardView:
    crop: Board
    points: np.ndarray
    games: np.ndarray
    serve: np.ndarray
    match: np.ndarray
    game_areas: tuple[int, int]
    inside_is_blue: bool
    outside_threshold: float

    def signature(self, raw: bytes) -> Signature | None:
        _, _, width, height = self.crop
        frame = np.frombuffer(raw, dtype=np.uint8).reshape(height, width, 3)
        pink, purple = digit_colors(frame)
        inside, outside = (purple, pink) if self.inside_is_blue else (pink, purple)
        areas = (inside[self.points], outside[self.points], inside[self.games], outside[self.games])
        counts = [np.count_nonzero(area) for area in areas]
        if (counts[0] < self.game_areas[0] * .20
                or any(count < expected * .42 for count, expected in zip(counts[2:], self.game_areas))):
            # A settings panel sometimes covers part of the scoreboard during setup.
            return None
        words = tuple(int.from_bytes(np.packbits(area).tobytes(), "little") for area in areas)
        serves = np.count_nonzero(np.all(frame[self.serve] > 185, axis=1)) > max(5, .06 * self.game_areas[0])
        center = frame[self.match]
        gray = np.min(center, axis=1)
        marker = np.count_nonzero((gray > 130) & (np.max(center, axis=1) - gray < 42)) > .12 * min(self.game_areas)
        return words, serves, marker


def score_and_game_digits(mask: np.ndarray, height: int) -> tuple[Digit, Digit] | None:
    _, _, stats, centers = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    digits = [
        Digit(int(area), center, int(x), int(x + width))
        for (x, _, width, glyph_height, area), center in zip(stats[1:], centers[1:])
        if width >= 4 and height * .073 <= glyph_height <= height * .47 and area >= height**2 * .0018
    ]
    if len(digits) < 2:
        return None
    game = max(digits, key=lambda digit: digit.center[1])
    score = max((digit for digit in digits if digit is not game), key=lambda digit: digit.area)
    if not height * .12 < game.center[1] - score.center[1] < height * .40:
        return None
    return score, game


def locate_digits(frame: np.ndarray, contour: np.ndarray) -> BoardView | None:
    x, y, width, height = cv2.boundingRect(contour)
    hull = cv2.convexHull(contour) - np.array([x, y], dtype=np.int32)
    region = np.zeros((height, width), dtype=np.uint8)
    cv2.fillConvexPoly(region, hull, 1)
    panel = region.astype(bool)
    pink, purple = digit_colors(frame[y:y + height, x:x + width])
    red_digits = score_and_game_digits(pink & panel, height)
    blue_digits = score_and_game_digits(purple & panel, height)
    if red_digits is None or blue_digits is None:
        return None

    red_score, red_game = red_digits
    blue_score, blue_game = blue_digits
    across = blue_game.center - red_game.center
    spacing = np.linalg.norm(across)
    if not height * .18 < spacing < height * .55:
        return None
    across /= spacing
    down = np.array([-across[1], across[0]])
    if np.dot(down, red_game.center - red_score.center) < 0:
        down *= -1
    gaps = [np.dot(down, game.center - score.center) for score, game in (red_digits, blue_digits)]
    if min(gaps) < height * .15 or max(gaps) > height * .42:
        return None

    # Prefer a score glyph clear of the panel's clipped edge for the serve marker.
    reaches_edge = [
        score.left <= 2 or score.right >= width - 2 for score in (red_score, blue_score)
    ]
    ratios = (red_score.area / red_game.area, blue_score.area / blue_game.area)
    inside = max(range(2), key=lambda i: (not reaches_edge[i], ratios[i]))
    outside = 1 - inside
    gap = gaps[inside]
    mostly_clipped = reaches_edge[outside] and ratios[outside] < .60 * ratios[inside]

    rows, columns = np.indices((height, width))
    dx, dy = columns - red_game.center[0], rows - red_game.center[1]
    vertical = dx * down[0] + dy * down[1]
    horizontal = dx * across[0] + dy * across[1]
    points = panel & (vertical >= -1.55 * gap) & (vertical <= -.39 * gap)
    games = panel & (vertical > -.30 * gap) & (vertical < .38 * gap)
    serve = panel & (vertical >= -1.88 * gap) & (vertical <= -1.37 * gap)
    serve &= np.abs(horizontal - inside * spacing) < .55 * spacing
    match = panel & (np.abs(vertical) < .32 * gap) & (np.abs(horizontal - .5 * spacing) < .25 * spacing)
    game_areas = (blue_game.area, red_game.area) if inside == 1 else (red_game.area, blue_game.area)
    return BoardView(
        (x, y, width, height), points, games, serve, match, game_areas, inside == 1,
        SMALL_VISIBLE_CHANGE if mostly_clipped else CHANGE_THRESHOLD,
    )


def find_scoreboard(frame: np.ndarray) -> BoardView | None:
    red, green, blue = frame.astype(np.int16).transpose(2, 0, 1)
    dark_blue = ((red >= 12) & (red <= 80) & (np.abs(red - green) < 15)
                 & (blue - red >= 10) & (blue - red <= 56)
                 & (blue - green >= 8) & (blue - green <= 50))
    contours, _ = cv2.findContours(dark_blue.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for contour in sorted(contours, key=cv2.contourArea, reverse=True):
        if cv2.contourArea(contour) < 1500:
            break
        _, _, width, height = cv2.boundingRect(contour)
        if 45 <= width <= 700 and 70 <= height <= 800:
            board = locate_digits(frame, contour)
            if board is not None:
                return board
    return None


def locate_opening_scoreboard(source: Path, ffmpeg: str) -> BoardView:
    # Try the first decoded frame, then sample every half second during the opening.
    select = r"select=not(n)+gte(t-prev_selected_t\,0.5)"
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-t", "4", "-i", str(source),
        "-map", "0:v:0", "-an",
        "-vf", f"{select},setpts=N/(2*TB),fps=2,scale={FRAME_WIDTH}:{FRAME_HEIGHT}",
        "-c:v", "rawvideo", "-threads", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
    ]
    frame_size = FRAME_HEIGHT * FRAME_WIDTH * 3
    with subprocess.Popen(command, stdout=subprocess.PIPE) as decoder:
        try:
            while raw := decoder.stdout.read(frame_size):
                if len(raw) != frame_size:
                    break
                frame = np.frombuffer(raw, dtype=np.uint8).reshape(FRAME_HEIGHT, FRAME_WIDTH, 3)
                board = find_scoreboard(frame)
                if board is not None:
                    return board
        finally:
            if decoder.poll() is None:
                decoder.kill()
    raise ValueError("开头 4 秒内没有找到清楚的红蓝比分和局分。请检查计分牌是否被遮挡，或用 --board 手动指定。")
