from sqlalchemy import MetaData, Table

from src.database import engine

metadata = MetaData()


# 이 모듈을 import할 때 아래 Table들을 DB에서 reflection한다.
sessions = Table(
    "sessions",
    metadata,
    schema="ops",
    autoload_with=engine,
)

users = Table(
    "users",
    metadata,
    schema="ops",
    autoload_with=engine,
)

resource_transactions = Table(
    "resource_transactions",
    metadata,
    schema="ops",
    autoload_with=engine,
)

growth_events = Table(
    "growth_events",
    metadata,
    schema="ops",
    autoload_with=engine,
)

user_characters = Table(
    "user_characters",
    metadata,
    schema="ops",
    autoload_with=engine,
)

user_resources = Table(
    "user_resources",
    metadata,
    schema="ops",
    autoload_with=engine,
)

crash_events = Table(
    "crash_events",
    metadata,
    schema="ops",
    autoload_with=engine,
)

incident_rules = Table(
    "incident_rules",
    metadata,
    schema="simulation",
    autoload_with=engine,
)

cs_tickets = Table(
    "cs_tickets",
    metadata,
    schema="ops",
    autoload_with=engine,
)

products = Table(
    "products",
    metadata,
    schema="ops",
    autoload_with=engine,
)

payments = Table(
    "payments",
    metadata,
    schema="ops",
    autoload_with=engine,
)

historical_payment_grant_snapshots = Table(
    "historical_payment_grant_snapshots",
    metadata,
    schema="ops",
    autoload_with=engine,
)

refunds = Table(
    "refunds",
    metadata,
    schema="ops",
    autoload_with=engine,
)

user_profiles = Table(
    "user_profiles",
    metadata,
    schema="simulation",
    autoload_with=engine,
)
