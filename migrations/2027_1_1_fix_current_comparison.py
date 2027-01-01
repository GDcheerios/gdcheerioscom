import sys, pathlib
sys.path.append(str(pathlib.Path(__file__).resolve().parents[1]))
import environment

matches = environment.database.fetch_all("SELECT id FROM osu.matches WHERE objective != 'reconstructed_pp' and ended = true")
for id in matches:
    id = id[0]
    print(f"updating {id}")
    environment.database.execute("""
     WITH ranked_users AS (SELECT mu.user_id,
                             CASE LOWER(TRIM(m.objective))
                                 WHEN 'reconstructed_pp'
                                     THEN DENSE_RANK() OVER (ORDER BY mu.reconstructed_pp DESC)
                                 ELSE DENSE_RANK() OVER (
                                     ORDER BY (mu.ending_stats ->> m.objective)::numeric -
                                              (mu.starting_stats ->> m.objective)::numeric DESC
                                     )
                                 END      AS placement
                      FROM osu.match_users mu
                        JOIN osu.matches m
                          ON m.id = mu.match_id
                      WHERE mu.match_id = %s)
         UPDATE osu.match_users AS mu
             SET placement = ru.placement
             FROM ranked_users ru
             WHERE mu.user_id = ru.user_id and mu.match_id = %s
    """, (id, id))