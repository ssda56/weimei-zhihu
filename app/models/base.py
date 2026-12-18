"""SQLAlchemy 2.0 DeclarativeBase and MySQL/SQLite compatible helpers."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import BigInteger, Integer
from sqlalchemy.orm import DeclarativeBase

MYSQL_TZ = timezone(timedelta(hours=8))

# Maps to BIGINT on MySQL and INTEGER on SQLite for autoincrement PKs.
AutoBigInt = BigInteger().with_variant(Integer, "sqlite")


def now_mysql_naive() -> datetime:
    """Return current UTC+08:00 wall-clock time as naive datetime matching MySQL session TZ."""
    return datetime.now(tz=MYSQL_TZ).replace(tzinfo=None)


def to_mysql_naive(value: datetime | None) -> datetime | None:
    """Normalize timezone-aware datetimes to naive UTC+08:00; leave naive datetimes unchanged."""
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(MYSQL_TZ).replace(tzinfo=None)
    return value


class Base(DeclarativeBase):
    """Shared SQLAlchemy ORM base for `weimei_db`."""
