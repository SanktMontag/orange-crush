"""Personal goalie log: view stats, and add or edit games behind a password.

Separate from the league data the rest of the site reads (see lib.goalie_log).
"""

from datetime import date

import altair as alt
import pandas as pd
import psycopg
import streamlit as st

from lib import goalie_log as gl

ALL_SEASONS = "All seasons"
ALL_TYPES = "All games"
NEW_GAME = 0

st.title("Goalie log")
st.caption(
    "My own goalie stats from every game, entered after each one. "
    "This log is kept separate from the league database the rest of the site uses."
)

try:
    games = gl.load_games()
except gl.NotConfigured:
    st.info(
        "Add GOALIE_DB_URL to the app's secrets to connect the goalie log.",
        title="The goalie log isn't set up yet",
        icon=":material/settings:",
    )
    st.stop()
except psycopg.Error as error:
    st.error(f"The goalie log couldn't be loaded: {error}", title="Database error")
    st.stop()


# --- Helpers -------------------------------------------------------------------

def sv_pct(value: float | None) -> str:
    return "—" if value is None else f"{value:.3f}".removeprefix("0")


def game_label(game: pd.Series) -> str:
    when = game["game_date"]
    team = f"{game['team']} (sub)" if game["is_sub"] else game["team"]
    outcome = (
        f"{game['result']} {game['gf']}-{game['ga']}" if game["played"] else "scheduled"
    )
    return f"{when:%b} {when.day}, {when.year} · {team} vs {game['opponent']} · {outcome}"


def role_order(frame: pd.DataFrame) -> list[str]:
    """Regular teams by games played, with subbing last."""
    teams = gl.known(frame.loc[~frame["is_sub"]], "team")
    return [*teams, gl.SUB] if frame["is_sub"].any() else teams


SCORE_HELP = (
    "Game score: 50 is an average game, and each goal saved above average adds "
    f"{gl.POINTS_PER_GOAL} points. Runs from 0 to 100."
)
GSAA_HELP = "Goals saved above what an average goalie would have, on the same shots."
BASELINE_NOTE = (
    "Game score and GSAA compare against other goalies in the same season, not counting my "
    "own games. The 40+ league's average comes from the Shots for entered in this log, and "
    "leans on the overall average until enough games have it."
)


def line_chart(
    played: pd.DataFrame,
    lines: list[str],
    *,
    title: str,
    number: str,
    reference: float | None = None,
) -> None:
    """One or two measures by game number; the first is the emphasized one."""
    long = played.melt(
        id_vars=["game_number", "game_date", "opponent", "result"],
        value_vars=lines,
        var_name="Line",
        value_name="Value",
    ).dropna(subset="Value")
    chart = (
        alt.Chart(long)
        .mark_line(strokeWidth=2)
        .encode(
            x=alt.X("game_number:Q", title="Game", axis=alt.Axis(tickMinStep=1)),
            y=alt.Y("Value:Q", title=None, scale=alt.Scale(zero=False), axis=alt.Axis(format=number)),
            color=alt.Color(
                "Line:N",
                scale=alt.Scale(domain=lines, range=["#F47920", "#8A949C"][: len(lines)]),
                legend=alt.Legend(orient="bottom", title=None) if len(lines) > 1 else None,
            ),
            strokeDash=alt.StrokeDash(
                "Line:N",
                scale=alt.Scale(domain=lines, range=[[1, 0], [6, 4]][: len(lines)]),
                legend=None,
            ),
            tooltip=[
                alt.Tooltip("game_number:Q", title="Game"),
                alt.Tooltip("game_date:T", title="Date", format="%b %-d, %Y"),
                alt.Tooltip("opponent:N", title="Opponent"),
                alt.Tooltip("result:N", title="Result"),
                alt.Tooltip("Line:N", title="Measure"),
                alt.Tooltip("Value:Q", format=number),
            ],
        )
    )
    if reference is not None:
        rule = alt.Chart(pd.DataFrame({"y": [reference]})).mark_rule(color="#8A949C").encode(y="y:Q")
        chart = rule + chart
    st.altair_chart(chart.properties(height=280, title=title), alt=f"{title} by game")


def shots_chart(frame: pd.DataFrame) -> alt.Chart:
    """Running shots against per game, one line per team."""
    order = role_order(frame.loc[frame["played"]])
    colors = ["#F47920", "#3B82F6", "#2E9E5B", "#A855F7", "#D64545"]
    return (
        alt.Chart(gl.workload(frame))
        .mark_line(strokeWidth=2)
        .encode(
            x=alt.X("team_game:Q", title="Game with that team", axis=alt.Axis(tickMinStep=1)),
            y=alt.Y("Shots per game:Q", title=None, scale=alt.Scale(zero=False)),
            color=alt.Color(
                "role:N",
                scale=alt.Scale(
                    domain=order, range=[colors[i % len(colors)] for i in range(len(order))]
                ),
                legend=alt.Legend(orient="bottom", title=None),
            ),
            tooltip=[
                alt.Tooltip("role:N", title="Team"),
                alt.Tooltip("team_game:Q", title="Game"),
                alt.Tooltip("game_date:T", title="Date", format="%b %-d, %Y"),
                alt.Tooltip("opponent:N", title="Opponent"),
                alt.Tooltip("sa:Q", title="Shots that game"),
                alt.Tooltip("Shots per game:Q", format=".1f"),
            ],
        )
        .properties(height=280, title="Shots against per game")
    )


SPLIT_COLUMN_CONFIG = {
    "GP": st.column_config.NumberColumn(help="Games played"),
    "Record": st.column_config.TextColumn(help="Wins-losses-ties-shootout losses"),
    "GF": st.column_config.NumberColumn(help="Goals for"),
    "GA": st.column_config.NumberColumn(help="Goals against (final score)"),
    "SA": st.column_config.NumberColumn(help="Shots against"),
    "SV": st.column_config.NumberColumn(help="Saves"),
    "SV%": st.column_config.NumberColumn(format="%.3f", help="Save percentage"),
    "GAA": st.column_config.NumberColumn(format="%.2f", help="Goals against per game"),
    "SO": st.column_config.NumberColumn(help="Shutouts"),
    "Pts %": st.column_config.NumberColumn(
        format="percent",
        help="Two points for a win, one for a tie or shootout loss, out of two per game.",
    ),
    "SA/GP": st.column_config.NumberColumn(format="%.1f", help="Shots against per game"),
    "Diff/GP": st.column_config.NumberColumn(format="%+.2f", help="Goal differential per game"),
    "Pace": st.column_config.NumberColumn(
        help=f"Standings points over a {gl.PACE_GAMES}-game season at this rate"
    ),
    "Score": st.column_config.NumberColumn(format="%.0f", help=f"Average. {SCORE_HELP}"),
    "GSAA": st.column_config.NumberColumn(format="%+.1f", help=GSAA_HELP),
}


# --- Filters ---------------------------------------------------------------------

with st.container(horizontal=True, vertical_alignment="bottom"):
    season = st.selectbox(
        "Season",
        [ALL_SEASONS, *gl.seasons_newest_first(games)],
        key="goalie_season",
        bind="query-params",
        width=260,
    )
    game_type = st.segmented_control(
        "Game type",
        [ALL_TYPES, *gl.GAME_TYPES.values()],
        default=ALL_TYPES,
        required=True,
        key="goalie_type",
        bind="query-params",
    )
    roles = role_order(games)
    teams = st.pills(
        "Team",
        roles,
        selection_mode="multi",
        default=roles,
        key="goalie_teams",
    )

shown = games
if season != ALL_SEASONS:
    shown = shown.loc[shown["season"].eq(season)]
if game_type != ALL_TYPES:
    type_key = {label: key for key, label in gl.GAME_TYPES.items()}[game_type]
    shown = shown.loc[shown["game_type"].eq(type_key)]
shown = shown.loc[shown["role"].isin(teams)]


# --- Headline numbers ------------------------------------------------------------

totals = gl.summary(shown)
last_five, streak = gl.recent_form(shown)
with st.container(horizontal=True):
    st.metric("Games played", totals["GP"], border=True)
    st.metric(
        "Record",
        totals["Record"],
        border=True,
        help="Wins-losses-ties-shootout losses.",
    )
    st.metric("Save %", sv_pct(totals["SV%"]), border=True)
    st.metric(
        "GAA",
        "—" if totals["GAA"] is None else f"{totals['GAA']:.2f}",
        border=True,
        help="Goals against per game, from the final score.",
    )
    st.metric(
        "Shots per game",
        "—" if totals["SA/GP"] is None else f"{totals['SA/GP']:.1f}",
        border=True,
    )
    st.metric("Shutouts", totals["SO"], border=True)
    st.metric(
        "GSAA",
        "—" if totals["GSAA"] is None else f"{totals['GSAA']:+.1f}",
        border=True,
        help=f"{GSAA_HELP} {BASELINE_NOTE}",
    )
    if last_five:
        st.metric(
            "Last 5",
            " ".join(last_five),
            border=True,
            help=f"Most recent game last. Current streak: {streak}.",
        )


# --- Views ----------------------------------------------------------------------

view = st.segmented_control(
    "View",
    ["Games", "Splits", "Trends"],
    default="Games",
    required=True,
    key="goalie_view",
    bind="query-params",
)

if view == "Games":
    played = shown.loc[shown["played"]].iloc[::-1]
    if played.empty:
        st.info("No played games match these filters.")
    else:
        log = pd.DataFrame(
            {
                "Date": played["game_date"],
                "Season": played["season"],
                "Type": played["game_type"].map(gl.GAME_TYPES),
                "Team": played["team"].where(~played["is_sub"], played["team"] + " (sub)"),
                "Opponent": played["opponent"],
                "Result": played["result"],
                "Score": played["gf"].astype(str) + "-" + played["ga"].astype(str),
                "SA": played["sa"],
                "SV": played["sv"],
                "SV%": played["sv_pct"],
                "Game score": played["game_score"],
                "GSAA": played["gsaa"],
                "Shots for": played["opp_sa"],
                "Notes": played["notes"],
            }
        )
        st.dataframe(
            log,
            hide_index=True,
            column_config={
                "Date": st.column_config.DateColumn(format="MMM D, YYYY", pinned=True),
                "Result": st.column_config.TextColumn(
                    help="W, L, T, or SOL for a shootout loss"
                ),
                "SA": st.column_config.NumberColumn(help="Shots against"),
                "SV": st.column_config.NumberColumn(help="Saves"),
                "SV%": st.column_config.NumberColumn(format="%.3f", help="Save percentage"),
                "Game score": st.column_config.NumberColumn(help=SCORE_HELP),
                "Shots for": st.column_config.NumberColumn(
                    help="My team's shots on the other goalie, if recorded"
                ),
                "GSAA": st.column_config.NumberColumn(format="%+.1f", help=GSAA_HELP),
            },
            alt="Goalie game log, newest game first",
        )

    pending = shown.loc[~shown["played"]]
    past = pending["game_date"].dt.date < date.today()
    for heading, rows in (
        ("Waiting for a result", pending.loc[past]),
        ("Upcoming games", pending.loc[~past]),
    ):
        if rows.empty:
            continue
        st.subheader(heading)
        st.dataframe(
            pd.DataFrame(
                {
                    "Date": rows["game_date"],
                    "Season": rows["season"],
                    "Team": rows["team"],
                    "Opponent": rows["opponent"],
                    "Notes": rows["notes"],
                }
            ),
            hide_index=True,
            column_config={"Date": st.column_config.DateColumn(format="MMM D, YYYY")},
            alt=heading,
        )

elif view == "Splits":
    by = st.segmented_control(
        "Split by",
        ["Team", "Season", "Opponent", "Game type"],
        default="Team",
        required=True,
        key="goalie_split",
    )
    if by == "Team":
        table = gl.split(shown, "role", order=role_order(shown)).rename(columns={"role": "Team"})
    elif by == "Season":
        table = gl.split(shown, "season", order=gl.seasons_newest_first(shown)).rename(
            columns={"season": "Season"}
        )
    elif by == "Opponent":
        table = gl.split(shown, "opponent").rename(columns={"opponent": "Opponent"})
    else:
        typed = shown.assign(game_type_label=shown["game_type"].map(gl.GAME_TYPES))
        table = gl.split(typed, "game_type_label", order=list(gl.GAME_TYPES.values())).rename(
            columns={"game_type_label": "Game type"}
        )
    if table.empty:
        st.info("No played games match these filters.")
    else:
        st.dataframe(
            table,
            hide_index=True,
            column_config={by: st.column_config.TextColumn(pinned=True), **SPLIT_COLUMN_CONFIG},
            alt=f"Goalie stats split by {by.lower()}",
        )

else:
    window = gl.FORM_WINDOW
    played = gl.trend(shown, window)
    if len(played) < 2:
        st.info("Trends need at least two played games.")
    else:
        line_chart(
            played, [f"Last {window} SV%", "Running SV%"], title="Save percentage", number=".3f"
        )
        left, right = st.columns(2)
        with left:
            line_chart(
                played,
                [f"Last {window} GAA", "Running GAA"],
                title="Goals-against average",
                number=".2f",
            )
        with right:
            st.altair_chart(shots_chart(shown), alt="Running shots against per game, by team")
        left, right = st.columns(2)
        with left:
            if played["Form"].notna().any():
                line_chart(played, ["Form"], title="Form index", number=".0f", reference=50)
                st.caption(
                    f"Save percentage over the last {window} games against all the "
                    "stretches shown. 50 is average; higher is hotter."
                )
        with right:
            line_chart(
                played,
                ["Total GSAA"],
                title="Goals saved above average, running total",
                number="+.1f",
                reference=0,
            )
            st.caption(BASELINE_NOTE)


# --- Add or edit -------------------------------------------------------------------

st.divider()
st.subheader("Add or edit a game")

if message := st.session_state.pop("goalie_message", None):
    st.toast(message, icon=":material/check_circle:")

if not st.session_state.get("goalie_unlocked"):
    with st.form("goalie_unlock", border=False):
        with st.container(horizontal=True, vertical_alignment="bottom"):
            attempt = st.text_input("Password", type="password", width=260)
            unlocked = st.form_submit_button("Unlock", icon=":material/lock_open:")
    if unlocked:
        if gl.edit_password_matches(attempt):
            st.session_state["goalie_unlocked"] = True
            st.rerun()
        st.error("That password isn't right.")
    st.stop()


def form_values(form_id: int) -> dict:
    get = lambda name: st.session_state.get(f"goalie_{name}_{form_id}")  # noqa: E731
    result = get("result")
    values = {
        "game_date": get("date"),
        "season": (get("season") or "").strip(),
        "game_type": {label: key for key, label in gl.GAME_TYPES.items()}[get("type")],
        "team": (get("team") or "").strip(),
        "is_sub": bool(get("sub")),
        "opponent": (get("opponent") or "").strip(),
        "result": result,
        "notes": (get("notes") or "").strip() or None,
    }
    for column in ("gf", "ga", "sa", "sv", "opp_sa"):
        value = get(column)
        values[column] = None if value is None else int(value)
    return values


def on_save(form_id: int) -> None:
    values = form_values(form_id)
    problems = gl.validate(values)
    if problems:
        st.session_state["goalie_problems"] = problems
        return
    gl.save_game(values, None if form_id == NEW_GAME else form_id)
    st.session_state["goalie_message"] = "Game saved."
    st.session_state.pop("goalie_choice", None)
    # Start the next new game from a blank form.
    for state_key in [k for k in st.session_state if str(k).endswith(f"_{NEW_GAME}")]:
        del st.session_state[state_key]


def on_delete(form_id: int) -> None:
    if not st.session_state.get(f"goalie_confirm_{form_id}"):
        st.session_state["goalie_problems"] = ["Tick the confirmation box to delete this game."]
        return
    gl.delete_game(form_id)
    st.session_state["goalie_message"] = "Game deleted."
    st.session_state.pop("goalie_choice", None)


scheduled = games.loc[~games["played"]]
recent = games.loc[games["played"]].iloc[::-1]
labels = {NEW_GAME: "New game"}
labels.update({int(row.goalie_game_id): game_label(row) for _, row in scheduled.iterrows()})
labels.update({int(row.goalie_game_id): game_label(row) for _, row in recent.iterrows()})

with st.container(horizontal=True, vertical_alignment="bottom"):
    choice = st.selectbox(
        "Game",
        list(labels),
        format_func=labels.get,
        key="goalie_choice",
        help="Pick a scheduled game to enter its result, or any past game to fix it.",
        width=520,
    )
    if st.button("Lock", icon=":material/lock:"):
        st.session_state["goalie_unlocked"] = False
        st.rerun()

existing = None if choice == NEW_GAME else games.loc[games["goalie_game_id"].eq(choice)].iloc[0]


def current(column: str, fallback=None):
    if existing is None:
        return fallback
    value = existing[column]
    return None if pd.isna(value) else value


def picker(label: str, options: list[str], value: str | None, key: str) -> None:
    if value and value not in options:
        options = [value, *options]
    st.selectbox(
        label,
        options,
        index=options.index(value) if value in options else None,
        accept_new_options=True,
        placeholder="Pick or type a new one",
        key=key,
    )


today = date.today()
form_id = int(choice)
key = lambda name: f"goalie_{name}_{form_id}"  # noqa: E731

for problem in st.session_state.pop("goalie_problems", []):
    st.error(problem)

with st.form(f"goalie_game_{form_id}"):
    col1, col2, col3 = st.columns(3)
    with col1:
        game_date = current("game_date")
        st.date_input("Date", value=game_date.date() if game_date is not None else today, key=key("date"))
    with col2:
        picker(
            "Season",
            gl.seasons_newest_first(games),
            current("season", gl.default_season(games, today)),
            key("season"),
        )
    with col3:
        st.segmented_control(
            "Game type",
            list(gl.GAME_TYPES.values()),
            default=gl.GAME_TYPES[current("game_type", "regular")],
            required=True,
            key=key("type"),
        )

    col1, col2, col3 = st.columns(3)
    with col1:
        regular_teams = gl.known(games.loc[~games["is_sub"]], "team")
        picker(
            "Team I played for",
            gl.known(games, "team"),
            current("team", regular_teams[0] if regular_teams else None),
            key("team"),
        )
    with col2:
        picker("Opponent", gl.known(games, "opponent"), current("opponent"), key("opponent"))
    with col3:
        st.checkbox(
            "Played as a sub",
            value=bool(current("is_sub", False)),
            key=key("sub"),
            help="Subbing for a team other than my own; counted separately in the splits.",
        )

    st.segmented_control(
        "Result",
        gl.RESULTS,
        default=current("result"),
        format_func=gl.RESULT_LABELS.get,
        key=key("result"),
        help="Leave empty for a game that hasn't been played yet.",
    )
    with st.container(horizontal=True):
        for column, label, help_text in (
            ("gf", "GF", "Goals for (final score)"),
            ("ga", "GA", "Goals against (final score)"),
            ("sa", "SA", "Shots against me"),
            ("sv", "SV", "Saves"),
            (
                "opp_sa",
                "Shots for",
                "My team's shots on the other goalie. Optional; sets the 40+ league average.",
            ),
        ):
            value = current(column)
            st.number_input(
                label,
                min_value=0,
                max_value=150,
                step=1,
                value=None if value is None else int(value),
                help=help_text,
                key=key(column),
            )
    st.text_input("Notes", value=current("notes", "") or "", key=key("notes"))

    with st.container(horizontal=True, vertical_alignment="center"):
        st.form_submit_button(
            "Save game",
            type="primary",
            icon=":material/save:",
            on_click=on_save,
            args=(form_id,),
        )
        if existing is not None:
            st.checkbox("Yes, delete this game", key=f"goalie_confirm_{form_id}")
            st.form_submit_button(
                "Delete",
                icon=":material/delete:",
                on_click=on_delete,
                args=(form_id,),
            )
