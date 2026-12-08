"""Seed one training organ and measured-ratio examples from a synthetic bench."""
from random import Random

from psycopg.types.json import Jsonb


def seed(conn):
    conn.execute("INSERT INTO organs VALUES ('ORGAN-WIND','风桥礼堂旧踏风琴') ON CONFLICT DO NOTHING")
    conn.execute(
        "INSERT INTO organ_bellows VALUES ('BELLOWS-FEED','ORGAN-WIND','VALVE-W-1','前级踏风',.94),"
        "('BELLOWS-RESERVE','ORGAN-WIND','VALVE-W-2','后级储风',.95) ON CONFLICT DO NOTHING"
    )
    rng = Random(7713)
    observations = []
    for category in (False, True):
        for index in range(24):
            base = rng.uniform(550, 680)
            decay = rng.uniform(.015, .038) if category else rng.uniform(.001, .006)
            readings = [round(base * (1 - sample * decay) + rng.uniform(-.3, .3), 3) for sample in range(8)]
            observations.append((f"REF-{int(category)}-{index:02}", Jsonb(readings), category))
    with conn.cursor() as cursor:
        cursor.executemany("INSERT INTO calibration_traces VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", observations)
