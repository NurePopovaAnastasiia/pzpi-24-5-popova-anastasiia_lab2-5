import os

from sqlalchemy import URL


def database_url():
    if "DATABASE_URL" in os.environ:
        return os.environ["DATABASE_URL"]
    return URL.create(
        "postgresql+psycopg",
        username="diary",
        password=os.environ["DB_PASSWORD"],
        host=os.environ["DB_HOST"],
        database="diary",
    )
