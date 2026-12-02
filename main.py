
import os
import logging
import math
import json
import psycopg 
import requests

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes
)

# =====================================
# FAVOUR GOAL PREDICTOR
# =====================================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
API_KEY = os.getenv("API_NINJAS_KEY")

API_URL = "https://api.api-ninjas.com/v1/soccermatches"
NIGERIA_TZ = ZoneInfo("Africa/Lagos")

LEAGUES = [
    "epl",
    "laliga",
    "bundesliga",
    "seriea",
    "ligue1",
    "ucl",
    "uel"
]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)

session = requests.Session()
session.headers.update({"X-Api-Key": API_KEY or ""})

# =====================================
# API CONNECTION
# =====================================

def api_get(params):
    if not API_KEY:
        raise ValueError("API_NINJAS_KEY is missing.")

    response = session.get(
        API_URL,
        params=params,
        timeout=25
    )

    if response.status_code == 401:
        raise ValueError("Invalid API Ninjas key.")

    if response.status_code == 403:
        raise ValueError("API access denied. Check your API plan.")

    if response.status_code == 429:
        raise ValueError("API request limit reached. Try again later.")

    response.raise_for_status()

    data = response.json()

    if not isinstance(data, list):
        raise ValueError("Unexpected football API response.")

    return data

def get_match_by_id(game_id):
    matches = api_get({
        "game_id": str(game_id)
    })

    if not matches:
        return None

    match = matches[0]

    if match.get("game_id") != str(game_id):
        return None

    return match

def team_name(team):
    return team.get("name", "Unknown team")


def match_time(match):
    value = match.get("start_time")

    if not value:
        return "Time unavailable"

    try:
        dt = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

        return dt.astimezone(NIGERIA_TZ).strftime(
            "%A, %d %B %Y - %I:%M %p WAT"
        )

    except Exception:
        return "Time unavailable"


def venue_name(match):
    venue = match.get("venue") or {}

    if not isinstance(venue, dict):
        return "Venue not provided"

    country_names = {
        "ES": "Spain",
        "DE": "Germany",
        "IT": "Italy",
        "FR": "France",
        "GB": "United Kingdom"
    }

    country = country_names.get(
        venue.get("country"),
        venue.get("country")
    )

    parts = [
        venue.get("name"),
        country
    ]

    result = ", ".join(str(x) for x in parts if x)

    return result or "Venue not provided"


def get_team_id(match, side):
    team = match.get(side) or {}
    return team.get("team_id")


# =====================================
# UPCOMING MATCHES
# =====================================

def get_upcoming_matches(days=7):
    found = {}

    today = datetime.now(timezone.utc).date()

    for league in LEAGUES:
        for offset in range(days + 1):

            match_date = today + timedelta(days=offset)

            try:
                matches = api_get({
                    "league": league,
                    "date": match_date.isoformat()
                })

                for match in matches:
                    if match.get("status") != "scheduled":
                        continue

                    game_id = match.get("game_id")

                    if game_id:
                        found[game_id] = match

            except Exception as error:
                logging.warning(
                    "Upcoming %s %s: %s",
                    league,
                    match_date,
                    error
                )

    result = list(found.values())

    result.sort(
        key=lambda x: x.get("start_time", "")
    )

    return result


# =====================================
# LIVE MATCH LIST
# =====================================

def get_live_matches():
    found = {}

    for league in LEAGUES:
        try:
            matches = api_get({"league": league})

            for match in matches:
                if match.get("status") == "in_progress":
                    game_id = match.get("game_id")

                    if game_id:
                        found[game_id] = match

        except Exception as error:
            logging.warning(
                "Live %s: %s",
                league,
                error
            )

    return list(found.values())


# =====================================
# RECENT TEAM RESULTS
# =====================================

def get_recent_results(team_id):
    matches = api_get({"team": team_id})

    finished = []

    for match in matches:
        if match.get("status") != "final":
            continue

        if match.get("home_score") is None:
            continue

        if match.get("away_score") is None:
            continue

        finished.append(match)

    finished.sort(
        key=lambda x: x.get("start_time", ""),
        reverse=True
    )

    return finished[:10]

def get_head_to_head(home_id, away_id):
    try:
        matches = api_get({"team": home_id})
    except Exception as error:
        logging.warning("Head-to-head unavailable: %s", error)
        return []

    meetings = []

    for match in matches:
        home_team_id = get_team_id(match, "home_team")
        away_team_id = get_team_id(match, "away_team")

        if {home_team_id, away_team_id} != {home_id, away_id}:
            continue

        if match.get("status") != "final":
            continue

        if match.get("home_score") is None:
            continue

        if match.get("away_score") is None:
            continue

        meetings.append(match)

    meetings.sort(
        key=lambda x: x.get("start_time", ""),
        reverse=True
    )

    return meetings[:5]

    
def team_goal_averages(matches, team_id):
    scored = []
    conceded = []

    for match in matches:
        home_id = get_team_id(match, "home_team")

        if home_id == team_id:
            scored.append(match["home_score"])
            conceded.append(match["away_score"])
        else:
            scored.append(match["away_score"])
            conceded.append(match["home_score"])

    if not scored:
        raise ValueError("No recent team results.")

    weights = list(range(len(scored), 0, -1))
    total_weight = sum(weights)

    weighted_scored = sum(
        goal * weight
        for goal, weight in zip(scored, weights)
    ) / total_weight

    weighted_conceded = sum(
        goal * weight
        for goal, weight in zip(conceded, weights)
    ) / total_weight

    return weighted_scored, weighted_conceded 


# =====================================
# TEAM FORM ANALYSIS
# =====================================

def team_form_summary(matches, team_id):
    form = []
    wins = 0
    draws = 0
    losses = 0

    for match in matches[:5]:
        home_id = get_team_id(match, "home_team")

        if home_id == team_id:
            scored = match["home_score"]
            conceded = match["away_score"]
        else:
            scored = match["away_score"]
            conceded = match["home_score"]

        if scored > conceded:
            form.append("W")
            wins += 1
        elif scored == conceded:
            form.append("D")
            draws += 1
        else:
            form.append("L")
            losses += 1

    return {
        "form": " - ".join(form) if form else "Unavailable",
        "wins": wins,
        "draws": draws,
        "losses": losses
    }

# =====================================
# POISSON GOAL MODEL
# =====================================

def poisson(mean, goals):
    return (
        math.exp(-mean)
        * mean ** goals
        / math.factorial(goals)
    )


def calculate_markets(home_mean, away_mean):
    home_win = 0
    draw = 0
    away_win = 0

    over = {
        0.5: 0,
        1.5: 0,
        2.5: 0,
        3.5: 0,
        4.5: 0
    }

    btts_yes = 0

    for home_goals in range(10):
        for away_goals in range(10):

            probability = (
                poisson(home_mean, home_goals)
                * poisson(away_mean, away_goals)
            )

            if home_goals > away_goals:
                home_win += probability
            elif home_goals == away_goals:
                draw += probability
            else:
                away_win += probability

            total_goals = home_goals + away_goals

            for line in over:
                if total_goals > line:
                    over[line] += probability

            if home_goals > 0 and away_goals > 0:
                btts_yes += probability

    markets = {
        "Home Win": home_win,
        "Draw": draw,
        "Away Win": away_win,
        "1X": home_win + draw,
        "X2": draw + away_win,
        "12": home_win + away_win,
        "BTTS Yes": btts_yes,
        "BTTS No": 1 - btts_yes
    }

    for line, probability in over.items():
        markets[f"Over {line}"] = probability
        markets[f"Under {line}"] = 1 - probability

    return markets


# =====================================
# MATCH ANALYSIS
# =====================================


def analyse_match(match):
    home = match.get("home_team") or {}
    away = match.get("away_team") or {}

    home_id = home.get("team_id")
    away_id = away.get("team_id")

    if not home_id or not away_id:
        return "NO SAFE PREDICTION: Missing team information."

    home_games = [
        game for game in get_recent_results(home_id)
        if get_team_id(game, "home_team") == home_id
    ]

    away_games = [
        game for game in get_recent_results(away_id)
        if get_team_id(game, "away_team") == away_id
    ]

    if len(home_games) < 3 or len(away_games) < 3:
        return "NO SAFE PREDICTION: Insufficient recent results."




    home_form = team_form_summary(home_games, home_id)
    away_form = team_form_summary(away_games, away_id)
    h2h_matches = get_head_to_head(home_id, away_id)


    home_scored, home_conceded = team_goal_averages(
        home_games, home_id
    )

    away_scored, away_conceded = team_goal_averages(
        away_games, away_id
    )

    home_mean = max(
        0.15,
        (home_scored + away_conceded) / 2
    )

    away_mean = max(
        0.15,
        (away_scored + home_conceded) / 2
    )

    markets = calculate_markets(
        home_mean,
        away_mean
    )

    outcomes = {
        "Home Win": markets["Home Win"],
        "Draw": markets["Draw"],
        "Away Win": markets["Away Win"]
    }

    ranked = sorted(
        outcomes.items(),
        key=lambda item: item[1],
        reverse=True
    )

    best_name, best_probability = ranked[0]

    margin = best_probability - ranked[1][1]

    lines = [
   
    f"🤝 HEAD-TO-HEAD: {len(h2h_matches)} meetings found this season"
if h2h_matches else
"🤝 HEAD-TO-HEAD: No H2H data found this season",
   *[
    f"{m['home_team']['name']} {m['home_score']}-{m['away_score']} {m['away_team']['name']}"
    for m in h2h_matches
], 
"⚽ FAVOUR GOAL PREDICTOR",     
        "",
        f"{team_name(home)} vs {team_name(away)}",
        "",
        "📅 " + match_time(match),
        "🏟️ " + venue_name(match),
        f"🏆 Competition: {match.get('league', 'Unknown').upper()}",
        "",
         "📊 MATCH OUTCOME",

        f"🏠 Home Recent Form: {home_form['form']}",
        f"✈️ Away Recent Form: {away_form['form']}",
        "",
        f"Home Win: {markets['Home Win']:.1%}",
        f"Draw: {markets['Draw']:.1%}",
        f"Away Win: {markets['Away Win']:.1%}",
        "",
        f"🏠 Home Goals Scored/Match: {home_scored:.2f}",
        f"🏠 Home Goals Conceded/Match: {home_conceded:.2f}",
        f"✈️ Away Goals Scored/Match: {away_scored:.2f}",
        f"✈️ Away Goals Conceded/Match: {away_conceded:.2f}",
        "",
        "🔀 DOUBLE CHANCE",
        f"1X: {markets['1X']:.1%}",
        f"X2: {markets['X2']:.1%}",
        f"12: {markets['12']:.1%}",
        "",
        "⚽ OVER / UNDER GOALS"
    ]

        
    for line in [0.5, 1.5, 2.5, 3.5, 4.5]:
        lines.append(
            f"Over {line}: {markets[f'Over {line}']:.1%}"
        )
        lines.append(
            f"Under {line}: {markets[f'Under {line}']:.1%}"
        )

    lines.extend([
        "",
        "🥅 BOTH TEAMS TO SCORE",
        f"BTTS Yes: {markets['BTTS Yes']:.1%}",
        f"BTTS No: {markets['BTTS No']:.1%}",
        "",
        "📌 PREDICTION FILTER"
    ])
    if best_probability >= 0.60 and margin >= 0.12:
        lines.append(
            f"SAFE RESULT LEAN: {best_name} "
            f"({best_probability:.1%})"
        )
    else:
        lines.append(
            "NO CLEAR MATCH RESULT"
        )
    
    # =====================================
    # STAGE 5: BETTER MARKET SELECTION
    # =====================================
    selected_markets = {}

    market_groups = {
        "DOUBLE CHANCE": {
            "1X": markets["1X"],
            "X2": markets["X2"],
            "12": markets["12"]
        },
        "GOALS": {
            "Over 1.5": markets["Over 1.5"],
            "Over 2.5": markets["Over 2.5"],
            "Under 2.5": markets["Under 2.5"],
            "Under 3.5": markets["Under 3.5"]
        },
        "BTTS": {
            "BTTS Yes": markets["BTTS Yes"],
            "BTTS No": markets["BTTS No"]
        }
    }

    lines.append("📌 STAGE 5 MARKET SELECTION")

    for group_name, group_markets in market_groups.items():
        top_name, top_probability = max(
            group_markets.items(),
            key=lambda item: item[1]
        )

        if top_probability >= 0.75:
            selected_markets[group_name] = {
                "market": top_name,
                "probability": top_probability
            }

            lines.append(
                f"{group_name}: {top_name} "
                f"({top_probability:.1%})"
            )
        else:
            lines.append(
                f"{group_name}: NO SAFE MARKET "
                f"(Best: {top_name} {top_probability:.1%})"
            )


    lines.extend([
        "",
        "Model: Recent-results Poisson estimate.",
        "Not a guarantee or a verified betting edge."
    ])

    report = "\n".join(lines)

    outcome_probabilities = {
        "Home Win": markets["Home Win"],
        "Draw": markets["Draw"],
        "Away Win": markets["Away Win"]
    }

    predicted_outcome = max(
        outcome_probabilities,
        key=outcome_probabilities.get
    )

    record_prediction({
        "game_id": match.get("game_id"),
        "home_team": (match.get("home_team") or {}).get("name"),
        "away_team": (match.get("away_team") or {}).get("name"),
        "home_team_id": (match.get("home_team") or {}).get("team_id"),
        "away_team_id": (match.get("away_team") or {}).get("team_id"),
        "start_time": match.get("start_time"),
        "league": match.get("league"),
        "report": report,
        "status": "pending",
        "predicted_outcome": predicted_outcome,
        "selected_markets": selected_markets,
        "market_probabilities": markets
    })

    return report



# =====================================
# TELEGRAM COMMANDS
# =====================================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "⚽ Welcome to Favour Goal Predictor!\n\n"
        "Your football analysis assistant.\n\n"
        "/live - Live match listings\n"
        "/upcoming - Upcoming fixtures\n"
        "/predict - Match predictions\n"
        "/help - Commands\n\n"
        "Predictions are estimates, not guarantees."
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "⚽ FAVOUR GOAL PREDICTOR\n\n"
        "/live - Matches in progress\n"
        "/upcoming - Fixtures, dates, times and venues\n"
        "/predict - Analyse upcoming matches\n"
        "/start - Start the bot\n\n"
        "All kickoff times are displayed in Nigeria time (WAT)."
    )


async def live(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🔴 Checking football matches..."
    )

    try:
        matches = get_live_matches()

        if not matches:
            await update.message.reply_text(
                "No matches currently reported as in progress."
            )
            return

        for match in matches[:10]:
            home = team_name(match.get("home_team") or {})
            away = team_name(match.get("away_team") or {})

            home_score = match.get("home_score")
            away_score = match.get("away_score")

            if home_score is None or away_score is None:
                score = "Live score unavailable on your API plan"
            else:
                score = f"{home_score} - {away_score}"

            await update.message.reply_text(
                f"🔴 {home} vs {away}\n"
                f"Score: {score}\n"
                f"Status: {match.get('status')}\n"
                f"🏟️ {venue_name(match)}\n"
                f"🕒 {match_time(match)}"
            )

    except Exception as error:
        logging.exception("Live command failed")
        await update.message.reply_text(
            f"Live service error: {error}"
        )


async def upcoming(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📅 Finding upcoming fixtures..."
    )

    try:
        matches = get_upcoming_matches()

        if not matches:
            await update.message.reply_text(
                "No upcoming fixtures were returned."
            )
            return

        for match in matches[:15]:
            home = team_name(match.get("home_team") or {})
            away = team_name(match.get("away_team") or {})

            await update.message.reply_text(
                f"⚽ {home} vs {away}\n"
                f"🏆 {match.get('league', 'Unknown').upper()}\n"
                f"📅 {match_time(match)}\n"
                f"🏟️ {venue_name(match)}"
            )

    except Exception as error:
        logging.exception("Upcoming command failed")
        await update.message.reply_text(
            f"Upcoming fixtures error: {error}"
        )


async def predict(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🧠 Analysing upcoming matches...\n"
        "This may take a little time."
    )

    try:
        matches = get_upcoming_matches()

        if not matches:
            await update.message.reply_text(
                "No upcoming fixtures found."
            )
            return

        count = 0

        for match in matches[:5]:
            try:
                report = analyse_match(match)

                await update.message.reply_text(report)

                count += 1

            except Exception as error:
                logging.warning(
                    "Could not analyse match: %s",
                    error
                )

        if count == 0:
            await update.message.reply_text(
                "No predictions could be calculated. "
                "The API may not have enough completed results."
            )
    except Exception as error:
        logging.exception("Prediction command failed")
        await update.message.reply_text(
            f"Prediction service error: {error}"
        )
    
async def accuracy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        check_prediction_results()

        predictions = load_predictions()

        # MATCH OUTCOME STATISTICS
        outcome_total = sum(
            1 for p in predictions
            if p.get("status") in ("correct", "incorrect")
        )

        outcome_correct = sum(
            1 for p in predictions
            if p.get("status") == "correct"
        )

        outcome_incorrect = sum(
            1 for p in predictions
            if p.get("status") == "incorrect"
        )

        outcome_pending = sum(
            1 for p in predictions
            if p.get("status") == "pending"
        )

        outcome_accuracy = (
            outcome_correct / outcome_total * 100
            if outcome_total else 0
        )

        # OTHER MARKET STATISTICS
        market_stats = {
            "DOUBLE CHANCE": {"correct": 0, "incorrect": 0},
            "GOALS": {"correct": 0, "incorrect": 0},
            "BTTS": {"correct": 0, "incorrect": 0}
        }

        for prediction in predictions:
            results = prediction.get("market_results", {})

            for group_name, result in results.items():
                if group_name in market_stats:
                    status = result.get("status")

                    if status in ("correct", "incorrect"):
                        market_stats[group_name][status] += 1

        # CALCULATE MARKET ACCURACY
        for group_name, stats in market_stats.items():
            stats["total"] = (
                stats["correct"] + stats["incorrect"]
            )

            stats["accuracy"] = (
                stats["correct"] / stats["total"] * 100
                if stats["total"] else 0
            )

        # BUILD ACCURACY REPORT
        message = (
            "📊 FAVOUR GOAL PREDICTOR\n"
            "PREDICTION ACCURACY\n\n"

            "⚽ MATCH OUTCOME\n"
            f"Checked: {outcome_total}\n"
            f"Correct: {outcome_correct}\n"
            f"Incorrect: {outcome_incorrect}\n"
            f"Pending: {outcome_pending}\n"
            f"Accuracy: {outcome_accuracy:.1f}%\n\n"

            "🔀 DOUBLE CHANCE\n"
            f"Checked: {market_stats['DOUBLE CHANCE']['total']}\n"
            f"Correct: {market_stats['DOUBLE CHANCE']['correct']}\n"
            f"Incorrect: {market_stats['DOUBLE CHANCE']['incorrect']}\n"
            f"Accuracy: {market_stats['DOUBLE CHANCE']['accuracy']:.1f}%\n\n"

            "⚽ OVER/UNDER GOALS\n"
            f"Checked: {market_stats['GOALS']['total']}\n"
            f"Correct: {market_stats['GOALS']['correct']}\n"
            f"Incorrect: {market_stats['GOALS']['incorrect']}\n"
            f"Accuracy: {market_stats['GOALS']['accuracy']:.1f}%\n\n"

            "🥅 BOTH TEAMS TO SCORE\n"
            f"Checked: {market_stats['BTTS']['total']}\n"
            f"Correct: {market_stats['BTTS']['correct']}\n"
            f"Incorrect: {market_stats['BTTS']['incorrect']}\n"
            f"Accuracy: {market_stats['BTTS']['accuracy']:.1f}%\n\n"

            "Historical results are not a guarantee "
            "of future predictions."
        )

        await update.message.reply_text(message)

    except Exception as error:
        logging.exception("Accuracy command failed")
        await update.message.reply_text(
            f"Accuracy error: {error}"
        )


# =====================================
# STAGE 8: PREDICTION ACCURACY TRACKING
# =====================================

def get_db_connection():
    database_url = os.getenv("DATABASE_URL")

    if not database_url:
        raise RuntimeError("DATABASE_URL is missing.")

    return psycopg.connect(database_url)


def init_prediction_db():
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS predictions (
                    game_id TEXT PRIMARY KEY,
                    prediction JSONB NOT NULL
                )
            """)


def load_predictions():
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT prediction FROM predictions"
            )
            return [row[0] for row in cur.fetchall()]


def record_prediction(prediction):
    game_id = prediction.get("game_id")

    if game_id is None:
        logging.warning(
            "Prediction not saved: missing game ID."
        )
        return

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO predictions (game_id, prediction)
                VALUES (%s, %s::jsonb)
                ON CONFLICT (game_id) DO NOTHING
            """, (str(game_id), json.dumps(prediction)))

def update_prediction(prediction):
    game_id = prediction.get("game_id")

    if game_id is None:
        return

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE predictions
                SET prediction = %s::jsonb
                WHERE game_id = %s
            """, (json.dumps(prediction), str(game_id)))


def check_prediction_results():
    predictions = load_predictions()
    checked = 0

    for prediction in predictions:
        if prediction.get("status") != "pending":
            continue

        game_id = prediction.get("game_id")

        try:
            match = get_match_by_id(game_id)

            if not match:
                continue

            if match.get("status") != "final":
                continue

            home_score = match.get("home_score")
            away_score = match.get("away_score")

            if home_score is None or away_score is None:
                continue

            total_goals = home_score + away_score

            # MATCH OUTCOME
            if home_score > away_score:
                actual_outcome = "Home Win"
            elif home_score < away_score:
                actual_outcome = "Away Win"
            else:
                actual_outcome = "Draw"

            prediction["actual_outcome"] = actual_outcome
            prediction["home_score"] = home_score
            prediction["away_score"] = away_score

            prediction["status"] = (
                "correct"
                if prediction.get("predicted_outcome") == actual_outcome
                else "incorrect"
            )

            # RESULTS FOR OTHER MARKETS
            market_results = {}

            selected_markets = prediction.get(
                "selected_markets", {}
            )

            for group_name, selection in selected_markets.items():
                market = selection.get("market")
                result = None

                if group_name == "DOUBLE CHANCE":
                    if market == "1X":
                        result = home_score >= away_score
                    elif market == "X2":
                        result = away_score >= home_score
                    elif market == "12":
                        result = home_score != away_score

                elif group_name == "GOALS":
                    if market and market.startswith("Over "):
                        line = float(market.split()[1])
                        result = total_goals > line

                    elif market and market.startswith("Under "):
                        line = float(market.split()[1])
                        result = total_goals < line

                elif group_name == "BTTS":
                    both_scored = (
                        home_score > 0 and away_score > 0
                    )

                    if market == "BTTS Yes":
                        result = both_scored
                    elif market == "BTTS No":
                        result = not both_scored

                if result is not None:
                    market_results[group_name] = {
                        "market": market,
                        "status": (
                            "correct" if result else "incorrect"
                        )
                    }

            prediction["market_results"] = market_results

            update_prediction(prediction)
            checked += 1

        except Exception as error:
            logging.warning(
                "Could not check prediction %s: %s",
                game_id,
                error
            )

    return checked


# =====================================
# START BOT
# =====================================

def main():
    if not BOT_TOKEN:
        raise ValueError("TELEGRAM_BOT_TOKEN is missing.")

    if not API_KEY:
        raise ValueError("API_NINJAS_KEY is missing.")

    init_prediction_db()

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("live", live))
    app.add_handler(CommandHandler("upcoming", upcoming))
    app.add_handler(CommandHandler("predict", predict))
    app.add_handler(CommandHandler("accuracy", accuracy))

    logging.info("Favour Goal Predictor is running.")

    app.run_polling()


if __name__ == "__main__":
    main() 

