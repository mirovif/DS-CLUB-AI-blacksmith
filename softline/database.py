"""PostgreSQL storage for demo profiles, purchases and the decision journal."""

from contextlib import contextmanager


SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles (
    id text PRIMARY KEY,
    name text NOT NULL,
    "group" text NOT NULL CHECK ("group" IN ('B2B', 'B2C')),
    organization_type text NOT NULL
);
CREATE TABLE IF NOT EXISTS purchases (
    profile_id text REFERENCES profiles(id) ON DELETE CASCADE,
    position integer,
    item_id text NOT NULL,
    name text NOT NULL,
    release text,
    platform text,
    PRIMARY KEY (profile_id, position)
);
CREATE TABLE IF NOT EXISTS demo_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at timestamptz NOT NULL,
    event text NOT NULL,
    decision_id text,
    details jsonb NOT NULL
);
CREATE INDEX IF NOT EXISTS demo_events_decision ON demo_events (decision_id);
CREATE UNIQUE INDEX IF NOT EXISTS demo_events_impression
    ON demo_events (decision_id, (details->>'offer_id')) WHERE event = 'impression';
"""


class DatabaseUnavailable(RuntimeError):
    pass


class PostgresStore:
    def __init__(self, dsn):
        try:
            import psycopg
            from psycopg.rows import dict_row
            from psycopg.types.json import Jsonb
        except ImportError as error:
            raise ValueError("Для PostgreSQL установите зависимости из requirements.txt.") from error
        self.driver = psycopg
        self.row_factory = dict_row
        self.jsonb = Jsonb
        self.dsn = dsn

    @contextmanager
    def connection(self):
        try:
            with self.driver.connect(self.dsn, connect_timeout=2, row_factory=self.row_factory) as conn:
                yield conn
        except self.driver.OperationalError as error:
            raise DatabaseUnavailable("База данных временно недоступна.") from error

    def initialize(self, profiles):
        with self.connection() as conn:
            conn.execute(SCHEMA)
            for profile in profiles:
                created = conn.execute(
                    'INSERT INTO profiles (id, name, "group", organization_type) VALUES (%s, %s, %s, %s) '
                    'ON CONFLICT (id) DO NOTHING RETURNING id',
                    (profile["id"], profile["name"], profile["group"], profile["organization_type"]),
                ).fetchone()
                if created:
                    with conn.cursor() as cursor:
                        cursor.executemany(
                            "INSERT INTO purchases (profile_id, position, item_id, name, release, platform) "
                            "VALUES (%s, %s, %s, %s, %s, %s)",
                            [(profile["id"], position, item["item_id"], item["name"], item.get("release"),
                              item.get("platform")) for position, item in enumerate(profile["purchases"])],
                        )

    def list_profiles(self):
        with self.connection() as conn:
            return conn.execute('SELECT id, name, "group" FROM profiles ORDER BY id').fetchall()

    def profile(self, profile_id):
        with self.connection() as conn:
            row = conn.execute(
                'SELECT id, name, "group", organization_type FROM profiles WHERE id = %s', (profile_id,),
            ).fetchone()
            if row is None:
                raise KeyError(profile_id)
            row["purchases"] = conn.execute(
                "SELECT item_id, name, release, platform FROM purchases WHERE profile_id = %s ORDER BY position",
                (profile_id,),
            ).fetchall()
            return row

    def ping(self):
        with self.connection() as conn:
            conn.execute("SELECT 1")

    def record(self, rows):
        with self.connection() as conn, conn.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO demo_events (at, event, decision_id, details) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (decision_id, (details->>'offer_id')) WHERE event = 'impression' DO NOTHING",
                [(at, event, decision, self.jsonb(details)) for at, event, decision, details in rows],
            )
