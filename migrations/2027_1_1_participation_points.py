import json
import pathlib
import sys

sys.path.append(str(pathlib.Path(__file__).resolve().parents[1]))
import environment
from api import osu_api


def main():
    matches = environment.database.fetch_all("""
        SELECT m.id, COUNT(*)
        FROM osu.matches m
        JOIN osu.match_users mu ON mu.match_id = m.id
        WHERE m.ended AND m.pinned
        GROUP BY m.id
    """)
    rewards = {
        match_id: osu_api.get_match_participation_points(player_count)
        for match_id, player_count in matches
    }

    environment.database.execute(
        """
        WITH participants AS (
            SELECT mu.match_id, mu.user_id, mu.placement, rules.value AS rewards,
                   COUNT(*) OVER (PARTITION BY mu.match_id) AS player_count
            FROM jsonb_each(%s::jsonb) rules
            JOIN osu.match_users mu ON mu.match_id = rules.key::bigint
        ),
        awards AS (
            SELECT p.match_id, p.user_id, MAX(r.value::int) AS points
            FROM participants p
            CROSS JOIN jsonb_each_text(p.rewards) AS r
            WHERE CASE
                WHEN r.key = 'participation' THEN true
                WHEN p.placement IS NULL OR p.placement < 1 THEN false
                WHEN left(r.key, 3) = 'top' THEN p.placement <= substr(r.key, 4)::int
                ELSE p.placement * 100 <= p.player_count * left(r.key, -1)::int
            END
            GROUP BY p.match_id, p.user_id
        ),
        totals AS (
            SELECT user_id, SUM(points) AS points
            FROM awards
            GROUP BY user_id
        )
        UPDATE osu.users u
        SET participation = t.points
        FROM totals t
        WHERE u.id = t.user_id AND u.participation IS DISTINCT FROM t.points
        """,
        params=(json.dumps(rewards),)
    )


if __name__ == "__main__":
    main()
