"""Дневные агрегаты и замеры клиентского процесса"""

import json
import os
import subprocess
import sys
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from statistics import median
from time import perf_counter

from dotenv import find_dotenv, load_dotenv

PG_SQL = """
SELECT CAST(paid_at AS date) AS day,
       count(*), count(*) FILTER (WHERE status = 'success'),
       CAST(COALESCE(sum(amount) FILTER (WHERE status = 'success'), 0) * 100 AS bigint)
FROM prime.payments
WHERE paid_at >= :start AND paid_at < :stop
GROUP BY 1 ORDER BY 1
"""

CH_SQL = """
SELECT toDate(paid_at, 'UTC') AS day,
       count(), countIf(status = 'success'),
       toInt64(round(sumIf(amount, status = 'success') * 100))
FROM prime.payments
WHERE paid_at >= {start:DateTime('UTC')} AND paid_at < {stop:DateTime('UTC')}
GROUP BY day ORDER BY day
FORMAT JSONCompact
"""


@contextmanager
def payment_reader(backend):
    load_dotenv(find_dotenv(usecwd=True))
    if backend == "postgresql":
        from sqlalchemy import text
        from prime.config import get_engine

        query = text(PG_SQL)
        engine = get_engine()
        try:
            with engine.connect() as connection:
                connection.exec_driver_sql("SET TIME ZONE 'UTC'")

                def read(start, stop):
                    return connection.execute(
                        query, {"start": start, "stop": stop}
                    ).fetchall()

                yield read
        finally:
            engine.dispose()
    else:
        import requests

        url = f"https://{os.environ['CH_HOST']}:{int(os.environ['CH_PORT'])}/"
        database = os.environ.get("CH_DATABASE", "prime")
        with requests.Session() as session:
            session.auth = (os.environ["CH_USER"], os.environ["CH_PASSWORD"])

            def read(start, stop):
                response = session.post(
                    url,
                    params={
                        "database": database,
                        "param_start": start.strftime("%Y-%m-%d %H:%M:%S"),
                        "param_stop": stop.strftime("%Y-%m-%d %H:%M:%S"),
                    },
                    data=CH_SQL.encode("utf-8"),
                    timeout=(10, 60),
                    allow_redirects=False,)
                response.raise_for_status()
                if response.status_code != 200:
                    raise RuntimeError(f"неожиданный статус ClickHouse: {response.status_code}")
                return [
                    (date.fromisoformat(day), attempts, successful, kopecks)
                    for day, attempts, successful, kopecks in response.json()["data"]]

            yield read

def boundaries(first, days):
    start = datetime.combine(first, time.min, tzinfo=timezone.utc)
    return start, start + timedelta(days=days)

def fill_days(rows, first, days):
    by_day = {day: (int(a), int(s), int(r)) for day, a, s, r in rows}
    return [
        (day.isoformat(), *by_day.get(day, (0, 0, 0)))
        for day in (first + timedelta(days=index) for index in range(days))]

def compare_rows(postgres, clickhouse):
    for pg, ch in zip(postgres, clickhouse, strict=True):
        if pg != ch:
            raise ValueError(f"{pg[0]}: PostgreSQL {pg[1:]}, ClickHouse {ch[1:]}")


def peak_mib():
    if sys.platform == "win32":
        import psutil

        return psutil.Process().memory_info().peak_wset / 2**20

    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (2**20 if sys.platform == "darwin" else 2**10)


def measure(backend, first, days, repeats):
    start, stop = boundaries(first, days)
    elapsed = []
    with payment_reader(backend) as read:
        read(start, stop)
        for _ in range(repeats):
            before = perf_counter()
            rows = read(start, stop)
            elapsed.append((perf_counter() - before) * 1000)
        memory = peak_mib()
    return {
        "backend": backend,
        "times_ms": elapsed,
        "median_ms": median(elapsed),
        "peak_mib": memory,
        "rows": fill_days(rows, first, days),}

def run_worker(backend, first, days, repeats):
    worker = subprocess.run(
        [sys.executable, "-m", "prime.hw4", "_measure", backend,
         first.isoformat(), str(days), str(repeats)],
        capture_output=True,
        text=True, )
    if worker.returncode:
        # Worker emits only a timestamp, backend and an exception class.
        lines = worker.stderr.strip().splitlines()
        last = lines[-1] if lines else ""
        reason = last if " HW4_DB_ERROR " in last else "сбой процесса замера"
        raise RuntimeError(f"{backend}: {reason}")
    return json.loads(worker.stdout)
