import os
import psycopg2
from dotenv import load_dotenv

load_dotenv()
DB_HOST = os.environ["DB_HOST"]
DB_NAME = os.environ["DB_NAME"]
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_PORT = int(os.getenv("DB_PORT", "5432"))


def get_connection():
    options = dict(host=DB_HOST, dbname=DB_NAME, user=DB_USER,
                   password=DB_PASSWORD, port=DB_PORT, connect_timeout=10,
                   sslmode=os.getenv("DB_SSLMODE", "require"))
    if os.getenv("DB_SSLROOTCERT"):
        options["sslrootcert"] = os.environ["DB_SSLROOTCERT"]
    return psycopg2.connect(**options)
