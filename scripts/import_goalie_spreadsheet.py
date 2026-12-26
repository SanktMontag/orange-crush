"""One-time import of the Log sheet of Goalie_Stats.xlsx into personal.goalie_game.

Usage (needs openpyxl, which the deployed app doesn't):
    python scripts/import_goalie_spreadsheet.py path/to/Goalie_Stats.xlsx [--dry-run]

Column A marks where each season or stretch starts and runs until the next
marker. "P" starts playoffs and "S" goes back to the regular season within the
current season. A team other than Orange Crush or Old Navy is a sub game. Rows
with a date but no result become scheduled games. The TOI column isn't kept.
Refuses to run if the table already has games, so it can't double-import.
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

import openpyxl
import psycopg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Column A marker -> (season name used on the main site, game type), or a
# game-type change within the current season.
SEASON_MARKERS = {
    "Winter 24": ("Fall Winter 24/25", "regular"),
    "Winter 24 Playoffs": ("Fall Winter 24/25", "playoff"),
    "Summer 25": ("Summer 25", "regular"),
    "Winter 25": ("Fall Winter 25/26", "regular"),
    "Summer 26": ("Summer 26", "regular"),
    "F/W": ("Fall Winter 26/27", "regular"),
}
TYPE_MARKERS = {"P": "playoff", "S": "regular"}
OWN_TEAMS = {"Orange Crush", "Old Navy"}


def read_rows(path: Path) -> list[dict]:
    sheet = openpyxl.load_workbook(path, data_only=True)["Log"]
    rows, season, game_type = [], None, None
    for marker, when, team, opponent, result, gf, ga, sa, sv, *_ in sheet.iter_rows(
        min_row=2, max_col=11, values_only=True
    ):
        if when is None or not team:
            break  # the summary block starts after the log
        if marker in SEASON_MARKERS:
            season, game_type = SEASON_MARKERS[marker]
        elif marker in TYPE_MARKERS:
            game_type = TYPE_MARKERS[marker]
        elif marker:
            raise ValueError(f"Unknown marker {marker!r} on {when:%Y-%m-%d}")
        rows.append(
            {
                "season": season,
                "game_date": when.date(),
                "game_type": game_type,
                "team": team.strip(),
                "is_sub": team.strip() not in OWN_TEAMS,
                "opponent": (opponent or "TBD").strip(),
                "result": result or None,
                "gf": gf if result else None,
                "ga": ga if result else None,
                "sa": sa if result else None,
                "sv": sv if result else None,
                "opp_sa": None,
                "notes": None,
            }
        )
    return rows


def main() -> None:
    args = [arg for arg in sys.argv[1:] if not arg.startswith("--")]
    path = Path(args[0]) if args else ROOT / "assets" / "docs" / "Goalie_Stats.xlsx"
    rows = read_rows(path)
    played = sum(1 for row in rows if row["result"])
    print(f"{len(rows)} games read ({played} played, {len(rows) - played} scheduled).")
    if "--dry-run" in sys.argv:
        for row in rows:
            print(row)
        return

    secrets = tomllib.loads((ROOT / ".streamlit" / "secrets.toml").read_text())
    import os

    os.environ.setdefault("GOALIE_DB_URL", secrets["GOALIE_DB_URL"])
    from lib.goalie_log import EDITABLE, _connect

    with _connect() as connection:
        existing = connection.execute("SELECT count(*) FROM personal.goalie_game").fetchone()[0]
        if existing:
            sys.exit(f"personal.goalie_game already has {existing} games; not importing.")
        with connection.cursor() as cursor:
            cursor.executemany(
                f"INSERT INTO personal.goalie_game ({', '.join(EDITABLE)}) "
                f"VALUES ({', '.join(f'%({c})s' for c in EDITABLE)})",
                rows,
            )
    print("Imported.")


if __name__ == "__main__":
    main()
