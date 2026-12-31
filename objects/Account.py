import hashlib
import json
import secrets
import urllib.parse

from datetime import datetime, timedelta, timezone

from opentelemetry.metrics import Observation

import environment
from utils.logger import setup_logger, TaskTracker

database = environment.database
from api.osu_api import fetch_osu_data
from api.gentrys_quest.user_api import get_ranking, get_score, get_money
from objects.EmailManager import EmailManager

logger = setup_logger("objects.account")


class Account:
    id: int
    username: str
    password: str
    email: str
    links: list
    about: str
    pfp: str
    status: str
    tags: list
    gq_scores: list
    osu_data: dict
    osu_matches: list
    exists: bool
    is_admin: bool

    def __init__(self, identifier):
        logger.debug("Loading account %s", identifier)
        load_task = TaskTracker(logger, "account_load")
        load_task.start("parse identifier")
        try:
            identifier = int(identifier)
            from_query_string = "id = %s"
        except ValueError:
            from_query_string = "username = %s"
        load_task.done("parse identifier")

        load_task.start("fetch account data")
        result = database.fetch_to_dict(
            f"""
            SELECT 
                u.id,
                u.username,
                u.password,
                u.email,
                u.about,
                u.status,
                u.created,
                u.is_supporter,
                u.last_support,
                u.supporter_lasts,
                u.is_admin,
                EXISTS (
                    SELECT 1
                    FROM gq.profiles
                    WHERE gq.profiles.account_id = u.id
                ) AS has_gq
            FROM account.users u
            WHERE u.{from_query_string}
            """,
            params=(identifier,)
        )
        load_task.done("fetch account data")

        load_task.start("initialize data")
        self.pfp = ""

        try:
            self.id = result["id"]
            self.username = result["username"]
            self.password = result["password"]
            self.email = result["email"]
            self.has_gqc = False
            self.has_gq = result["has_gq"] != 0
            self.links = database.fetch_all_to_dict("SELECT * FROM auth.identities WHERE user_id = %s",
                                                    params=(self.id,)) or []
            self.about = result["about"]
            self.status = result["status"]
            self.created = result["created"]
            self.last_support = result["last_support"]
            self.supporter_lasts = result["supporter_lasts"]
            self.tags = database.fetch_all_to_dict("SELECT * FROM account.tags WHERE account_id = %s",
                                                   params=(self.id,)) or []
            self.exists = True
            self.is_admin = result["is_admin"]

            load_task.start_subtask("initialize data", "check supporter status")
            if result["supporter_lasts"]:
                if datetime.now(tz=timezone.utc) > result["supporter_lasts"]:
                    database.execute(f"UPDATE account.users SET is_supporter = FALSE WHERE {from_query_string}",
                                     params=(identifier,))
                    self.supporter = False
                else:
                    self.supporter = True
            else:
                self.supporter = result["is_supporter"]
            load_task.done_subtask("initialize data", "check supporter status")

            load_task.start_subtask("initialize data", "fetch osu matches")
            self.osu_matches = []
            osu_data = self.get_osu_data()
            osu_id = None
            if osu_data:
                osu_id = osu_data.get("id")
                self.osu_matches = database.fetch_all_to_dict(
                    """
                    SELECT m.id, m.name, m.open, m.pinned, m.ended, m.started_at, m.opener_id, m.ended_at,
                           (SELECT count(*) FROM osu.match_users WHERE match_id = m.id) AS users,
                           COALESCE(
                                   (
                                       SELECT json_agg(t.title)
                                       FROM osu.titles t
                                       WHERE t.match_id = m.id
                                         AND t.user_id = mu.user_id
                                   ),
                                   '[]'::json
                           ) AS titles,
                           mu.*
                    FROM osu.matches m
                             JOIN osu.match_users mu
                                  ON m.id = mu.match_id
                    WHERE mu.user_id = %s
                    ORDER BY m.started_at DESC
                    """,
                    params=(osu_id,)
                )

            load_task.done_subtask("initialize data", "fetch osu matches")

        except TypeError:
            self.id = 0
            self.username = "User not found"
            self.password = ""
            self.email = ""
            self.links = []
            self.has_gqc = False
            self.has_gq = False
            self.about = "This user does not exist"
            self.status = "offline"
            self.created = datetime.now()
            self.supporter = False
            self.last_support = None
            self.supporter_lasts = None
            self.tags = []
            self.exists = False
            self.is_admin = False
            self.osu_matches = []

        self.osu_data = {}
        self.gq_data = {}

        load_task.start_subtask("initialize data", "fetch osu data")
        if self.get_link("osu"):
            self.osu_data = self.get_osu_data()
        load_task.done_subtask("initialize data", "fetch osu data")

        if self.has_gq:
            load_task.start_subtask("initialize data", "fetch gq data")
            gq_scores = database.fetch_all_to_dict(
                """
                SELECT id,
                       score,
                       (SELECT gq.leaderboards.name
                        from gq.leaderboards
                        where gq.leaderboards.id = gq.scores.leaderboard_id) as name
                FROM gq.scores
                WHERE user_id = %s
                """,
                params=(self.id,)
            ) or []

            leaderboards = {}
            for score in gq_scores:
                if score["name"] not in leaderboards:
                    leaderboards[score["name"]] = []

            for score in gq_scores:
                leaderboards[score["name"]].append({
                    "score": score["score"],
                    "id": score["id"]
                })

            stats = environment.database.fetch_all_to_dict(
                """
                SELECT "type",
                       COALESCE(SUM(amount), 0) AS total
                FROM gq.statistics
                WHERE user_id = %s
                GROUP BY "type"
                """,
                params=(self.id,)
            ) or []

            self.gq_data = {
                "scores": leaderboards,
                "stats": stats,
                "metrics": environment.database.fetch_all_to_dict(
                    """SELECT *
                       FROM gq.metrics
                       WHERE user_id = %s
                       ORDER BY recorded_at desc""",
                    params=(self.id,)),
                "metadata": {
                    "money": get_money(self.id),
                    "score": get_score(self.id),
                },
                "ranking": get_ranking(self.id),
                "items": environment.database.fetch_all_to_dict(
                    """SELECT *
                       FROM gq.items
                       WHERE owner_id = %s""",
                    params=(self.id,))
            }

            level = 0
            for i, threshold in enumerate(environment.gq_levels):
                if self.gq_data["metadata"]["score"] >= threshold:
                    level = i + 1
                else:
                    break
            self.gq_data["metadata"]["level"] = level
            self.gq_data["metadata"]["required"] = environment.gq_levels[level]
            load_task.done_subtask("initialize data", "fetch gq data")

        load_task.done("initialize data")
        load_task.complete()

    @staticmethod
    def from_session(session):
        id = database.fetch_one("SELECT user_id FROM account.sessions WHERE id = %s", params=(session,))
        if id:
            return Account(id[0])
        return None

    @staticmethod
    def id_from_session(session):
        id = database.fetch_one("SELECT user_id FROM account.sessions WHERE id = %s", params=(session,))
        if id:
            return id[0]
        return None

    @staticmethod
    def create_session(id: int):
        session_id = database.fetch_one("INSERT INTO account.sessions (user_id) VALUES (%s) RETURNING id", params=(id,))
        return session_id[0]

    @staticmethod
    def revoke_session(session_id):
        if session_id is None:
            return

        database.execute("DELETE FROM account.sessions WHERE id = %s", params=(session_id,))

    @staticmethod
    def search(query: str):
        return database.fetch_all_to_dict(
            f"SELECT id, username FROM account.users WHERE username ILIKE %s OR about ILIKE %s LIMIT 5;",
            params=(f"%{query}%", f"%{query}%"))

    # <editor-fold desc="Modifiers">
    @staticmethod
    def create(username: str, password: str, email: str, about: str, supporter_id: str = None, osu_id: int | str = None) -> "Account":
        query = """
                WITH account AS (
                    INSERT INTO account.users (username, password, email, about)
                        VALUES (%s, %s, %s, %s)
                        RETURNING id
                )
                INSERT INTO gq.profiles (account_id)
                SELECT id FROM account
                RETURNING account_id as id;
                """

        params = (
            username,
            password,
            email,
            about
        )

        id = database.fetch_one(query, params)[0]
        if supporter_id:
            Account.claim_supporter(supporter_id, id)

        if osu_id:
            database.execute(
                """
                INSERT INTO auth.identities (user_id, provider, provider_subject)
                VALUES (%s, %s, %s)
                """,
                params=(id, "osu", osu_id)
            )

        return Account(id)

    @staticmethod
    def queue(username: str, password: str, email: str, about: str, supporter_id=None, osu_id=None, google_info=None):

        now = datetime.now(tz=timezone.utc)
        database.execute(
            """
            DELETE
            FROM account.pending
            WHERE expires < %s;
            """,
            params=(now,)
        )
        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
        pending_id = database.fetch_one(
            """
            INSERT INTO account.pending (username, password, email, about, token, supporter_id, osu_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id
            """,
            params=(username, password, email, about, token_hash, supporter_id, osu_id)
        )[0]

        try:
            url_parts = [
                f"{environment.domain}/api/account/verify?",
                f"sid={pending_id}",
                f"&token={raw_token}"
            ]

            verification_url = "".join(url_parts)
            EmailManager.send_verification_email(email, username, verification_url)
        except ValueError as e:
            return {
                "success": False,
                "message": f"{e}"
            }

        return {
            "success": True,
            "message": "Verification email sent. Please check your inbox."
        }

    @staticmethod
    def get_password_hash(password: str):
        return str(environment.bcrypt.generate_password_hash(password))[2:-1]  # remove the byte chars

    @staticmethod
    def set_status(id: int, status: str):
        database.execute("UPDATE account.users SET status = %s where id = %s", params=(status, id))

    @staticmethod
    def change_username(id: int, new_username: str):
        """
        Change username
        """

        database.execute(f"update account.users set username = %s where id = %s;", params=(new_username, id))

    @staticmethod
    def change_about(id: int, new_about: str):
        """
        Change about
        """

        database.execute(f"update account.users set about = %s where id = %s;", params=(new_about, id))

    @staticmethod
    def make_supporter(id: int, weeks: int = 1):
        """
        Grants supporter status to an account.
        If the user is already a supporter, adds time to the expiration date.
        Otherwise, sets expiration to NOW + weeks.
        """
        database.execute(
            """
            UPDATE account.users
            SET is_supporter    = TRUE,
                last_support    = NOW(),
                supporter_lasts = GREATEST(COALESCE(supporter_lasts, NOW()), NOW()) + (INTERVAL '1 week' * %s)
            WHERE id = %s
            """,
            params=(weeks, id)
        )

    @staticmethod
    def claim_supporter(supporter_id, id: int):
        weeks = database.fetch_one(
            """
            UPDATE account.supports
            SET user_id = %s
            WHERE id = %s RETURNING weeks
            """,
            params=(id, supporter_id)
        )
        if weeks:
            Account.make_supporter(id, weeks[0])

    @staticmethod
    def insert_supporter(id: int, weeks: int = 1, purchased: bool = False):
        database.execute(
            """
            INSERT INTO account.supports (user_id, weeks, purchased)
            VALUES (%s, %s, %s)
            """,
            params=(id, weeks, purchased)
        )

    @staticmethod
    def buy_supporter(id: int, weeks: int = 1):
        """
        Method specific for after purchase
        """
        Account.make_supporter(id, weeks)
        Account.insert_supporter(id, weeks, purchased=True)

    # </editor-fold>

    # <editor-fold desc="Checks">

    @staticmethod
    def name_exists(name: str) -> bool:
        """
        Check if a username exists
        :return: true or false, depending on if the username exists in the database
        """

        result = database.fetch_all(f"select username from account.users where username = %s;", params=(name,))
        return len(result) > 0

    @staticmethod
    def email_exists(email: str) -> bool:
        """
        Check if an email exists
        :return: true or false, depending on if the email exists in the database
        """

        result = database.fetch_all(f"select email from account.users where email = %s;", params=(email,))
        return len(result) > 0

    # </editor-fold>

    # <editor-fold desc="Osu">

    def set_osu_id(self, osu_id):
        data = fetch_osu_data(osu_id)
        if data:
            database.execute(
                """
                INSERT INTO auth.identities (user_id, provider, provider_subject)
                VALUES (%s, %s, %s)
                """,
                params=(self.id, "osu", osu_id)
            )

            return data
        return None

    def get_osu_data(self):
        link = self.get_link("osu")
        if link:
            data = database.fetch_to_dict(
                """
                SELECT u.*,
                       (SELECT COUNT(*) + 1
                        FROM osu.users other
                        WHERE COALESCE(other.participation, 0) > COALESCE(u.participation, 0)) AS farm_rank
                FROM osu.users u
                WHERE u.id = %s
                """,
                params=(link["provider_subject"],)
            )
            if data:
                return data

        return None

    # </editor-fold>

    def get_link(self, provider):
        """
        Retrieves the provider link for the account.

        :param provider: Provider name
        :return: provider subject
        """

        for link in self.links:
            if link["provider"] == provider:
                return link

        return None

    def has_tag(self, tag_type: str) -> bool:
        return any(tag.get("type") == tag_type for tag in self.tags)

    def add_tag(self, title: str, tag_type: str) -> dict:
        """Add a profile tag and return the created row."""
        tag = database.fetch_to_dict(
            """
            INSERT INTO account.tags (account_id, title, type)
            VALUES (%s, %s, %s)
            RETURNING *
            """,
            params=(self.id, title, tag_type)
        )
        self.tags.append(tag)
        return tag

    def delete_tag(self, tag_id: int) -> bool:
        """Delete one of this account's profile tags."""
        deleted = database.fetch_one(
            """
            DELETE FROM account.tags
            WHERE id = %s AND account_id = %s
            RETURNING id
            """,
            params=(tag_id, self.id)
        )
        if deleted:
            self.tags = [tag for tag in self.tags if tag.get("id") != tag_id]
        return bool(deleted)

    def get_timecard(self, start=None, end=None) -> list:
        """
        Retrieves the timecard for the account.

        :param start: Start date
        :param end: End date
        :return: Timecard data
        """
        if not environment.dev_timecard_exists:
            return []

        conditions = ["user_id = %s"]
        params = [self.id]
        if start is not None:
            conditions.append("started_at >= %s")
            params.append(start)
        if end is not None:
            conditions.append("started_at <= %s")
            params.append(end)

        return database.fetch_all_to_dict(
            f"""
            SELECT id, project_name, started_at, ended_at
            FROM dev.timecard
            WHERE {' AND '.join(conditions)}
            ORDER BY started_at DESC
            """,
            params=tuple(params)
        ) or []

    def start_shift(self, project: str):
        """
        Starts the timecard for the account.

        :return: None
        """
        return database.fetch_to_dict(
            """
            INSERT INTO dev.timecard (project_name, user_id, started_at)
            VALUES (%s, %s, NOW())
            RETURNING id, project_name, started_at, ended_at
            """,
            params=(project, self.id)
        )

    def end_shift(self, shift_id):
        """
        Ends a shift for the account.

        :param shift_id: The shift ID.
        :return: The ended shift, or None if it was not active.
        """
        return database.fetch_to_dict(
            """
            UPDATE dev.timecard
            SET ended_at = NOW()
            WHERE id = %s
              AND user_id = %s
              AND ended_at IS NULL
            RETURNING id, project_name, started_at, ended_at
            """,
            params=(shift_id, self.id)
        )

    @staticmethod
    def get_accounts(options):
        count = database.fetch_one("SELECT COUNT(*) FROM account.users;")[0]
        logger.info(f"account poll: {count}")
        yield Observation(count)

    @staticmethod
    def get_supporters(options):
        count = database.fetch_one("SELECT COUNT(*) FROM account.users WHERE is_supporter = TRUE;")[0]
        logger.info(f"supporter poll: {count}")
        yield Observation(count)

    @staticmethod
    def get_pending(options):
        count = database.fetch_one("SELECT COUNT(*) FROM account.pending;")[0]
        logger.info(f"pending poll: {count}")
        yield Observation(count)

    def jsonify(self) -> dict:
        return {
            "id": self.id,
            "username": self.username,
            "email": self.email,
            "osu data": self.osu_data,
            "matches": self.osu_matches,
            "gq data": self.gq_data,
            "about": self.about,
            "pfp": self.pfp,
            "status": self.status,
            "supporter": self.supporter,
            "last_support": self.last_support,
            "supporter_lasts": self.supporter_lasts,
            "tags": self.tags
        }


account_counter = environment.meter.create_observable_gauge(
    "gdcheerioscom_account_count",
    callbacks=[Account.get_accounts],
    description="The number of accounts on the site",
    unit="1"
)
support_counter = environment.meter.create_observable_gauge(
    "gdcheerioscom_support_count",
    callbacks=[Account.get_supporters],
    description="The number of supporters on the site",
    unit="1"
)
pending_counter = environment.meter.create_observable_gauge(
    "gdcheerioscom_pending_count",
    callbacks=[Account.get_pending],
    description="The number of pending supporters on the site",
    unit="1"
)
