"""Personal goalie log: storage and stats.

Kept apart from the league data on purpose. Games live in their own table,
``personal.goalie_game``, reached through their own login (``GOALIE_DB_URL``),
which can read and write that one table and nothing else. Nothing here touches
the league snapshot in ``lib.db``.

Each row is one game from the goalie's point of view. ``gf``/``ga`` are the
final score and ``sa``/``sv`` are the goalie's own shots against and saves; the
two can disagree (an empty-net goal counts in GA but not against the goalie).
``opp_sa`` is the shots my team put on the other goalie, if recorded.
A row with no result is a scheduled game.
"""

from __future__ import annotations

import hmac
import math
import os
from datetime import date
from urllib.parse import quote, unquote

import pandas as pd
import psycopg
import streamlit as st

RESULTS = ["W", "L", "T", "SOL"]
RESULT_LABELS = {"W": "Win", "L": "Loss", "T": "Tie", "SOL": "Shootout loss"}
GAME_TYPES = {"regular": "Regular season", "playoff": "Playoffs"}
SUB = "Sub"

# Games in the season the points pace is projected over.
PACE_GAMES = 82

# Form index: the save percentage that counts as an average stretch, and the
# window it is measured over. Both come from the Log sheet of Goalie_Stats.xlsx.
FORM_PAR = 0.87
FORM_WINDOW = 5


MAIN_LEAGUE = "main"
OVER_40 = "40+"
# The team whose games define the 40+ league: its opponents play there too.
OVER_40_TEAM = "Old Navy"

# Shots faced and goals allowed by *other* goalies, by season and league. My own
# games are left out so I'm not compared with myself. To add a season, add a row;
# a missing one falls back to the overall average. The 40+ league isn't here: its
# average comes from the opponents' shots in the log (see _over_40_totals).
OTHER_GOALIES = {
    # Goalie_Stats.xlsx: sheet "10" (79 games) and sheet "9B" (75 games).
    ("Fall Winter 24/25", MAIN_LEAGUE): (2009, 259),
    ("Summer 25", MAIN_LEAGUE): (1717, 313),
    # Orange Crush scoresheets in the league database, through Dec 13, 2026.
    ("Fall Winter 25/26", MAIN_LEAGUE): (834, 115),
    ("Summer 26", MAIN_LEAGUE): (428, 66),
    ("Fall Winter 26/27", MAIN_LEAGUE): (282, 36),
}
# Each season's average is blended with this many shots at the overall average,
# so a small sample can't swing it. Fitted to how much the seasons above differ.
PRIOR_SHOTS = 363
OVERALL_GOAL_RATE = sum(g for _, g in OTHER_GOALIES.values()) / sum(
    shots for shots, _ in OTHER_GOALIES.values()
)

# Game score points per goal saved. Across the 214 games above, one standard
# deviation of GSAA is about 2.3 goals, so 25 points is about one deviation.
POINTS_PER_GOAL = 10

COLUMNS = [
    "goalie_game_id", "season", "game_date", "game_type", "team", "is_sub",
    "opponent", "result", "gf", "ga", "sa", "sv", "opp_sa", "notes",
]
EDITABLE = [column for column in COLUMNS if column != "goalie_game_id"]


class NotConfigured(RuntimeError):
    """Raised when GOALIE_DB_URL is not set."""


def _secret(name: str) -> str | None:
    value = os.getenv(name)
    if value:
        return value
    try:
        return st.secrets.get(name)
    except FileNotFoundError:
        return None


def _database_url() -> str:
    url = _secret("GOALIE_DB_URL")
    if not url:
        raise NotConfigured("GOALIE_DB_URL is not configured.")
    # Re-encode the password so special characters don't break parsing.
    scheme, _, remainder = url.partition("://")
    credentials, at, address = remainder.rpartition("@")
    user, colon, password = credentials.partition(":")
    if not at or not colon:
        return url
    return f"{scheme}://{user}:{quote(unquote(password), safe='')}@{address}"


def _connect() -> psycopg.Connection:
    return psycopg.connect(
        _database_url(), connect_timeout=10, options="-c statement_timeout=15000"
    )


def edit_password_matches(attempt: str) -> bool:
    expected = _secret("GOALIE_EDIT_PASSWORD")
    return bool(expected) and hmac.compare_digest(attempt.encode(), expected.encode())


# --- Reading and writing -----------------------------------------------------

@st.cache_data(ttl="10m", max_entries=1, show_spinner="Loading the goalie log…")
def load_games() -> pd.DataFrame:
    """Every game, oldest first, with derived columns. Cleared on every write."""
    with _connect() as connection:
        cursor = connection.execute(
            f"SELECT {', '.join(COLUMNS)} FROM personal.goalie_game "
            "ORDER BY game_date, goalie_game_id"
        )
        rows = cursor.fetchall()
    return _shape(pd.DataFrame(rows, columns=COLUMNS))


def _shape(games: pd.DataFrame) -> pd.DataFrame:
    games["game_date"] = pd.to_datetime(games["game_date"])
    for column in ("gf", "ga", "sa", "sv", "opp_sa"):
        games[column] = pd.to_numeric(games[column]).astype("Int64")
    games["is_sub"] = games["is_sub"].astype(bool)
    games["played"] = games["result"].notna()
    games["role"] = games["team"].where(~games["is_sub"], SUB)
    games["sv_pct"] = (games["sv"] / games["sa"].replace(0, pd.NA)).astype("Float64")
    leagues = _leagues(games)
    over_40 = _over_40_totals(games.loc[leagues.eq(OVER_40)])
    ratings = [
        _rate(expected_goal_rate(season, league, over_40), sa, sv) if played else (None, None)
        for season, league, sa, sv, played in zip(
            games["season"], leagues, games["sa"], games["sv"], games["played"]
        )
    ]
    games["game_score"] = pd.array([score for score, _ in ratings], dtype="Int64")
    games["gsaa"] = pd.array([gsaa for _, gsaa in ratings], dtype="Float64")
    return games


def _leagues(games: pd.DataFrame) -> pd.Series:
    """Which league each game was in, worked out from who was playing.

    A game is 40+ when both teams are Old Navy or someone Old Navy has played,
    which also catches sub games in that league.
    """
    over_40 = {OVER_40_TEAM, *games.loc[games["team"].eq(OVER_40_TEAM), "opponent"]}
    both = games["team"].isin(over_40) & games["opponent"].isin(over_40)
    return both.map({True: OVER_40, False: MAIN_LEAGUE})


def _over_40_totals(games: pd.DataFrame) -> tuple[int, int]:
    """Shots faced and goals allowed by the other goalies in 40+ games.

    Only games with ``opp_sa`` recorded count. All seasons are pooled, because
    one season of this league is a small sample.
    """
    known = games.loc[games["played"] & games["opp_sa"].notna()]
    return int(known["opp_sa"].sum()), int(known["gf"].sum())


def expected_goal_rate(
    season: str, league: str, over_40: tuple[int, int] = (0, 0)
) -> float:
    """Share of shots an average goalie lets in, for one season and league."""
    if league == OVER_40:
        shots, goals = over_40
    else:
        shots, goals = OTHER_GOALIES.get((season, league), (0, 0))
    return (goals + PRIOR_SHOTS * OVERALL_GOAL_RATE) / (shots + PRIOR_SHOTS)


def _rate(goal_rate: float, sa: int, sv: int) -> tuple[int | None, float | None]:
    """Game score and goals saved above average for one game.

    GSAA is the goals an average goalie would allow on the same shots, minus the
    goals allowed (SA - SV, so empty-net goals don't count). Game score is 50
    plus 10 points per goal saved, kept between 0 and 100.
    """
    if pd.isna(sa) or pd.isna(sv) or sa == 0:
        return None, None
    gsaa = float(sa * goal_rate - (sa - sv))
    score = math.floor(50 + POINTS_PER_GOAL * gsaa + 0.5)
    return min(100, max(0, score)), gsaa


def save_game(values: dict, goalie_game_id: int | None = None) -> None:
    """Insert a new game, or update one when ``goalie_game_id`` is given."""
    params = {column: values.get(column) for column in EDITABLE}
    with _connect() as connection:
        if goalie_game_id is None:
            connection.execute(
                f"INSERT INTO personal.goalie_game ({', '.join(EDITABLE)}) "
                f"VALUES ({', '.join(f'%({c})s' for c in EDITABLE)})",
                params,
            )
        else:
            assignments = ", ".join(f"{c} = %({c})s" for c in EDITABLE)
            connection.execute(
                f"UPDATE personal.goalie_game SET {assignments}, updated_at = now() "
                "WHERE goalie_game_id = %(id)s",
                {**params, "id": goalie_game_id},
            )
    load_games.clear()


def delete_game(goalie_game_id: int) -> None:
    with _connect() as connection:
        connection.execute(
            "DELETE FROM personal.goalie_game WHERE goalie_game_id = %s", (goalie_game_id,)
        )
    load_games.clear()


def validate(values: dict) -> list[str]:
    """Problems that would make a game's numbers wrong, as readable messages."""
    problems = []
    if not values.get("season"):
        problems.append("Pick or type a season.")
    if not values.get("team"):
        problems.append("Pick or type the team you played for.")
    if not values.get("opponent"):
        problems.append("Pick or type the opponent.")
    result = values.get("result")
    if result is None:
        return problems
    gf, ga, sa, sv = (values.get(c) for c in ("gf", "ga", "sa", "sv"))
    if None in (gf, ga, sa, sv):
        problems.append("A played game needs GF, GA, SA and SV.")
        return problems
    if sv > sa:
        problems.append("Saves can't be more than shots against.")
    if values.get("opp_sa") is not None and values["opp_sa"] < gf:
        problems.append("Shots for can't be fewer than goals for.")
    expected = {"W": gf > ga, "L": gf < ga, "T": gf == ga, "SOL": gf < ga}
    if result in expected and not expected[result]:
        problems.append(
            f"A {RESULT_LABELS[result].lower()} doesn't match a {gf}-{ga} score."
        )
    return problems


# --- Stats -------------------------------------------------------------------

def summary(games: pd.DataFrame) -> dict:
    """Totals over played games."""
    played = games.loc[games["played"]]
    gp = len(played)
    counts = played["result"].value_counts()
    w, l, t, sol = (int(counts.get(r, 0)) for r in RESULTS)
    sa, sv = int(played["sa"].sum()), int(played["sv"].sum())
    gf, ga = int(played["gf"].sum()), int(played["ga"].sum())
    pts_pct = (2 * w + t + sol) / (2 * gp) if gp else None
    scores = played["game_score"].dropna()
    return {
        "GP": gp,
        "Record": f"{w}-{l}-{t}-{sol}",
        "W": w, "L": l, "T": t, "SOL": sol,
        "GF": gf,
        "GA": ga,
        "SA": sa,
        "SV": sv,
        "SV%": sv / sa if sa else None,
        "GAA": ga / gp if gp else None,
        "SA/GP": sa / gp if gp else None,
        "SO": int(played["ga"].eq(0).sum()),
        "Diff/GP": (gf - ga) / gp if gp else None,
        "Pts %": pts_pct,
        "Pace": round(pts_pct * 2 * PACE_GAMES) if gp else None,
        "Score": float(scores.mean()) if len(scores) else None,
        "GSAA": float(played["gsaa"].sum()) if len(scores) else None,
    }


def split(games: pd.DataFrame, by: str, *, order: list[str] | None = None) -> pd.DataFrame:
    """One row of totals per value of ``by``, over played games."""
    played = games.loc[games["played"]]
    rows = [{by: key, **summary(group)} for key, group in played.groupby(by, sort=False)]
    table = pd.DataFrame(rows)
    if table.empty:
        return table
    if order:
        table[by] = pd.Categorical(table[by], categories=order, ordered=True)
        table = table.sort_values(by)
    else:
        table = table.sort_values(["GP", by], ascending=[False, True])
    return table[[by, "GP", "Record", "W", "L", "T", "SOL", "GF", "GA",
                  "SA", "SV", "SV%", "GAA", "SA/GP", "SO", "Diff/GP", "Pts %", "Pace",
                  "Score", "GSAA"]]


def recent_form(games: pd.DataFrame, count: int = 5) -> tuple[list[str], str]:
    """Last ``count`` results (oldest first) and the current streak."""
    results = games.loc[games["played"], "result"].tolist()
    if not results:
        return [], ""
    current, length = results[-1], 0
    for result in reversed(results):
        if result != current:
            break
        length += 1
    return results[-count:], f"{current}{length}"


def form_index(sa: pd.Series, sv: pd.Series) -> pd.Series:
    """How hot the last few games are, from -50 to 150 with 50 as average.

    Matches the N-Form column of the spreadsheet: rolling save percentage over
    par, run through Excel's one-tailed Z.TEST against every other stretch (with
    its standard deviation of 2), then stretched so 50 is an average stretch.
    Being relative, past values shift slightly as games are added.
    """
    rolling = sv.rolling(FORM_WINDOW, min_periods=FORM_WINDOW - 1).sum() / sa.rolling(
        FORM_WINDOW, min_periods=FORM_WINDOW - 1
    ).sum()
    relative = rolling / FORM_PAR
    count = relative.count()
    if count == 0:
        return relative
    z = (relative.mean() - relative) / (2 / math.sqrt(count))
    upper_tail = z.map(lambda value: 0.5 * math.erfc(value / math.sqrt(2)), na_action="ignore")
    return 200 * (upper_tail - 0.5) + 50


def workload(games: pd.DataFrame) -> pd.DataFrame:
    """Running shots against per game, separately for each team, in game order."""
    played = games.loc[games["played"]].copy()
    grouped = played.groupby("role", sort=False)["sa"]
    played["team_game"] = grouped.cumcount() + 1
    played["Shots per game"] = grouped.cumsum().astype(float) / played["team_game"]
    return played


def trend(games: pd.DataFrame, window: int = 5) -> pd.DataFrame:
    """Per-game numbers with their running and rolling averages, in game order."""
    played = games.loc[games["played"]].copy()
    played["game_number"] = range(1, len(played) + 1)
    sa, sv = played["sa"].astype(float), played["sv"].astype(float)
    played["Running SV%"] = sv.cumsum() / sa.cumsum()
    played[f"Last {window} SV%"] = (
        sv.rolling(window, min_periods=1).sum() / sa.rolling(window, min_periods=1).sum()
    )
    ga = played["ga"].astype(float)
    played["Running GAA"] = ga.cumsum() / played["game_number"]
    played[f"Last {window} GAA"] = ga.rolling(window, min_periods=1).mean()
    played["Form"] = form_index(sa, sv)
    played["Total GSAA"] = played["gsaa"].astype(float).fillna(0).cumsum()
    return played


def seasons_newest_first(games: pd.DataFrame) -> list[str]:
    first_game = games.groupby("season")["game_date"].min().sort_values(ascending=False)
    return first_game.index.tolist()


def known(games: pd.DataFrame, column: str) -> list[str]:
    """Values used before, most used first, for pickers."""
    return games[column].dropna().value_counts().index.tolist()


def default_season(games: pd.DataFrame, on: date) -> str | None:
    """The season of the closest earlier game."""
    earlier = games.loc[games["game_date"].dt.date <= on]
    return None if earlier.empty else str(earlier.iloc[-1]["season"])
