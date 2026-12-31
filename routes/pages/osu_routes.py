from flask import Blueprint, render_template, request

import environment
from api.osu_api import get_matches, fetch_osu_data, get_recent_scores, get_best_scores, get_score_count, get_match_participation_points
from objects.Account import Account

osu_blueprint = Blueprint('osu_blueprint', __name__)


@osu_blueprint.route("/")
def osu():
    request_id = Account.id_from_session(request.cookies.get('session'))
    account = None
    if request_id:
        account = Account(request_id)

    return render_template("osu/index.html", matches=get_matches(), account=account)


@osu_blueprint.route("/match/<int:id>")
def osu_match(id):
    match = environment.database.fetch_to_dict(
        "SELECT *, (SELECT COUNT(*) from osu.match_users WHERE match_id = osu.matches.id) as player_count FROM osu.matches WHERE id = %s",
        params=(id,)
    )
    player_ids = [player_id[0] for player_id in environment.database.fetch_all(
        "SELECT user_id FROM osu.match_users WHERE match_id = %s AND placement <= 100 ORDER BY placement LIMIT 100", params=(id,))]
    recent_scores = get_recent_scores(id, limit=10)
    best_scores = get_best_scores(id, limit=10)
    score_count = get_score_count(id)
    team_ids = [team[0] for team in environment.database.fetch_all(
        """
        SELECT id FROM osu.teams WHERE match_id = %s
        """,
        params=(id,)
    )]
    titles = environment.database.fetch_all_to_dict(
        """
        SELECT t.user_id,
               u.username,
               u.avatar,
               t.title,
               t.title_metric,
               t.suffix
        FROM osu.titles t
        JOIN osu.users u ON t.user_id = u.id
        WHERE match_id = %s
        """,
        params=(id,)
    )

    print(team_ids)

    if not match:
        return "Match not found", 404

    current_osu_id = None
    request_id = Account.id_from_session(request.cookies.get("session"))
    is_creator = str(request_id) == str(match["opener_id"])
    is_admin = False
    is_supporter = False
    if request_id:
        account = Account(request_id)
        is_supporter = account.supporter
        is_admin = bool(account.is_admin)
        osu_data = account.get_osu_data()
        if osu_data:
            current_osu_id = osu_data["id"]

    in_match = False
    if current_osu_id:
        result = environment.database.fetch_one("SELECT 1 FROM osu.match_users WHERE match_id = %s AND user_id = %s",
                                                params=(id, current_osu_id))
        in_match = True if result else False

    if in_match and current_osu_id not in player_ids:
        player_ids.append(current_osu_id)

    return render_template(
        'osu/match.html',
        match=match,
        match_ended=match["ended"],
        is_supporter=is_supporter,
        current_osu_id=current_osu_id,
        is_creator=is_creator,
        is_admin=is_admin,
        match_id=id,
        score_count=score_count,
        id=request_id,
        in_match=in_match,
        websocket_url=environment.frontend_websocket_url,
        player_ids=player_ids,
        recent_scores=recent_scores,
        best_scores=best_scores,
        team_ids=team_ids,
        titles=titles,
        points=get_match_participation_points(match.get("player_count", 0))
    )


@osu_blueprint.route("/leaderboard")
def participation_leaderboard():
    request_id = Account.id_from_session(request.cookies.get('session'))
    players = environment.database.fetch_all_to_dict('''
        SELECT u.id, u.username, u.avatar, u.participation,
               COALESCE(pm.match_count, 0) AS pinned_matches,
               RANK() OVER (ORDER BY u.participation DESC) AS position
        FROM osu.users u
        LEFT JOIN (
            SELECT mu.user_id, COUNT(DISTINCT mu.match_id) AS match_count
            FROM osu.match_users mu
            JOIN osu.matches m ON m.id = mu.match_id
            WHERE m.pinned IS TRUE
            GROUP BY mu.user_id
        ) pm ON pm.user_id = u.id
        WHERE u.participation > 0
        ORDER BY u.participation DESC, u.username, u.id
    ''')
    return render_template("osu/leaderboard.html", players=players,
                           account=Account(request_id) if request_id else None)
