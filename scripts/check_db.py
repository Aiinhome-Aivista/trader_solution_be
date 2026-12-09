"""Connectivity check: reads MYSQL_* from .env and prints server version and charset."""
import os
from pathlib import Path

import pymysql

env = {}
for line in (Path(__file__).resolve().parent.parent / ".env").read_text().splitlines():
    if "=" in line and not line.startswith("#"):
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip()

conn = pymysql.connect(
    host=env["MYSQL_HOST"], port=int(env["MYSQL_PORT"]), user=env["MYSQL_USER"],
    password=env["MYSQL_PASSWORD"], database=env["MYSQL_DATABASE"], connect_timeout=10,
)
with conn.cursor() as cur:
    cur.execute("SELECT VERSION(), @@character_set_database, @@collation_database")
    print(cur.fetchone())
    cur.execute("SHOW TABLES")
    print("tables:", [r[0] for r in cur.fetchall()])
conn.close()
