"""A small, dependency-free sudoku generator.

Puzzles are seeded from the date, so the same day always produces the same
puzzle. That lets the paper print *yesterday's* solution without storing
anything on disk.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import random

Grid = list[list[int]]

# Target number of givens. Removal stops early if uniqueness would break.
CLUES = {"easy": 40, "medium": 32, "hard": 26}


def _candidates(grid: Grid, r: int, c: int) -> set[int]:
    used = set(grid[r]) | {grid[i][c] for i in range(9)}
    br, bc = 3 * (r // 3), 3 * (c // 3)
    used |= {grid[i][j] for i in range(br, br + 3) for j in range(bc, bc + 3)}
    return {n for n in range(1, 10) if n not in used}


def _find_best_empty(grid: Grid) -> tuple[int, int, set[int]] | None:
    best = None
    for r in range(9):
        for c in range(9):
            if grid[r][c] == 0:
                cands = _candidates(grid, r, c)
                if best is None or len(cands) < len(best[2]):
                    best = (r, c, cands)
                    if len(cands) <= 1:
                        return best
    return best


def count_solutions(grid: Grid, limit: int = 2) -> int:
    """Count solutions, stopping once ``limit`` is reached."""
    cell = _find_best_empty(grid)
    if cell is None:
        return 1
    r, c, cands = cell
    total = 0
    for n in cands:
        grid[r][c] = n
        total += count_solutions(grid, limit - total)
        grid[r][c] = 0
        if total >= limit:
            break
    return total


def _fill(grid: Grid, rng: random.Random) -> bool:
    cell = _find_best_empty(grid)
    if cell is None:
        return True
    r, c, cands = cell
    order = list(cands)
    rng.shuffle(order)
    for n in order:
        grid[r][c] = n
        if _fill(grid, rng):
            return True
    grid[r][c] = 0
    return False


def generate(seed: str | int, difficulty: str = "medium") -> tuple[Grid, Grid]:
    """Return ``(puzzle, solution)``; empty cells in ``puzzle`` are 0."""
    rng = random.Random(seed)
    solution: Grid = [[0] * 9 for _ in range(9)]
    _fill(solution, rng)

    puzzle = [row[:] for row in solution]
    target = CLUES.get(difficulty, CLUES["medium"])
    cells = [(r, c) for r in range(9) for c in range(9)]
    rng.shuffle(cells)
    givens = 81
    for r, c in cells:
        if givens <= target:
            break
        keep = puzzle[r][c]
        puzzle[r][c] = 0
        if count_solutions([row[:] for row in puzzle]) != 1:
            puzzle[r][c] = keep
        else:
            givens -= 1
    return puzzle, solution


def seed_for(day: dt.date, difficulty: str) -> int:
    digest = hashlib.sha256(f"a4newsbot:{day.isoformat()}:{difficulty}".encode()).digest()
    return int.from_bytes(digest[:8], "big")


def for_date(day: dt.date, difficulty: str = "medium") -> tuple[Grid, Grid]:
    return generate(seed_for(day, difficulty), difficulty)


def is_valid_solution(grid: Grid) -> bool:
    target = set(range(1, 10))
    for i in range(9):
        if set(grid[i]) != target or {grid[r][i] for r in range(9)} != target:
            return False
    for br in range(0, 9, 3):
        for bc in range(0, 9, 3):
            if {grid[r][c] for r in range(br, br + 3) for c in range(bc, bc + 3)} != target:
                return False
    return True
