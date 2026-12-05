"""Команды ДЗ-4: недельный отчет и сравнение двух баз"""

import argparse
import json
import logging
import platform
import sys
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from prime.hw4_storage import (
    boundaries, compare_rows, fill_days, measure, payment_reader, run_worker, )

def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("ожидается целое число от 1")
    return number

def variant_week(variant):
    offset = variant - 1
    return date(2025, 4, 7) + timedelta(days=offset), ("USD", "CNY", "JPY")[offset % 3]

def report_rows(payments, db, currency, **http):
    from prime.hw4_rates import get_rate

    for day, attempts, successful, kopecks in payments:
        rate, reason = get_rate(db, date.fromisoformat(day), currency, **http)
        effective, unit = rate or ("", "")
        converted = f"{Decimal(kopecks) / 100 / Decimal(unit):.2f}" if unit else ""
        yield (day, attempts, successful, kopecks, currency, effective, unit, converted, reason)

def table(headers, rows):
    print("| " + " | ".join(headers) + " |")
    print("| " + " | ".join("---" for _ in headers) + " |")
    for row in rows:
        print("| " + " | ".join(map(str, row)) + " |")

def report(first, currency, cache):
    from prime.hw4_rates import open_cache

    try:
        with payment_reader("postgresql") as read:
            payments = fill_days(read(*boundaries(first, 7)), first, 7)
    except Exception as error:
        logging.error("PostgreSQL: %s", type(error).__name__)
        return 1
    with closing(open_cache(cache)) as db:
        rows = list(report_rows(payments, db, currency))
    table(
        ("day (UTC)", "attempts", "successful", "revenue_kopecks", "currency",
         "Дата курса", "₽ за единицу", "Выручка в валюте", "Причина пропуска"),
        rows,)
    return 0

def benchmark(first, lengths, repeats):
    for days in lengths:
        try:
            pg = run_worker("postgresql", first, days, repeats)
            ch = run_worker("clickhouse", first, days, repeats)
            compare_rows(pg["rows"], ch["rows"])
        except (RuntimeError, ValueError) as error:
            logging.error("%s", error)
            return 1
        last = first + timedelta(days=days - 1)
        attempts = sum(row[1] for row in pg["rows"])
        active_days = sum(row[1] > 0 for row in pg["rows"])
        print(f"\nПериод UTC {first} — {last}, сверено строк: {days}.")
        print(f"Попыток оплаты: {attempts}, дней с платежами: {active_days}.")
        print(f"Клиент: Python {platform.python_version()}, {platform.platform()}.")
        print("Базы: удалённые учебные серверы PostgreSQL (psycopg) и ClickHouse (HTTPS, requests).")
        table(
            ("Хранилище", "Повторы, мс", "Медиана, мс", "Мин–макс, мс",
             "Пик RSS клиента, МиБ"),
            [
                (result["backend"], ", ".join(f"{ms:.2f}" for ms in result["times_ms"]),
                 f"{result['median_ms']:.2f}",
                 f"{min(result['times_ms']):.2f}–{max(result['times_ms']):.2f}",
                 f"{result['peak_mib']:.2f}")
                for result in (pg, ch)],)
    return 0

def main():
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("report", "benchmark", "refresh-rate"):
        commands.add_parser(name).add_argument("--variant", type=positive, required=True)
    commands.choices["benchmark"].add_argument("--days", nargs="+", type=positive, default=[7])
    commands.choices["benchmark"].add_argument("--repeats", type=positive, default=3)
    for name in ("report", "refresh-rate"):
        commands.choices[name].add_argument("--cache", type=Path, default=Path(".hw4/rates.sqlite3"))
    commands.choices["refresh-rate"].add_argument("--date", type=date.fromisoformat, required=True)

def main():
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("report", "benchmark", "refresh-rate"):
        commands.add_parser(name).add_argument("--variant", type=positive, required=True)
    commands.choices["benchmark"].add_argument("--days", nargs="+", type=positive, default=[7])
    commands.choices["benchmark"].add_argument("--repeats", type=positive, default=3)
    for name in ("report", "refresh-rate"):
        commands.choices[name].add_argument("--cache", type=Path, default=Path(".hw4/rates.sqlite3"))
    commands.choices["refresh-rate"].add_argument("--date", type=date.fromisoformat, required=True)

    worker = commands.add_parser("_measure")
    worker.add_argument("backend", choices=("postgresql", "clickhouse"))
    worker.add_argument("first", type=date.fromisoformat)
    worker.add_argument("days", type=positive)
    worker.add_argument("repeats", type=positive)
    args = parser.parse_args()
    if args.command == "_measure":
        logging.disable(logging.CRITICAL)
        try:
            result = measure(args.backend, args.first, args.days, args.repeats)
        except Exception as error:
            from datetime import datetime, timezone

            timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
            print(f"{timestamp} HW4_DB_ERROR {type(error).__name__}", file=sys.stderr)
            return 1
        print(json.dumps(result))
        return 0

    first, currency = variant_week(args.variant)
    if args.command == "report":
        return report(first, currency, args.cache)
    if args.command == "benchmark":
        if args.repeats < 3:
            parser.error("--repeats должен быть не меньше 3")
        return benchmark(first, args.days, args.repeats)

    from prime.hw4_rates import get_rate, open_cache

    if not first <= args.date < first + timedelta(days=7):
        parser.error("--date должна входить в неделю варианта")
    with closing(open_cache(args.cache)) as db:
        rate, reason = get_rate(db, args.date, currency, refresh=True)
    if rate is None:
        print(f"{args.date} {currency}: {reason}", file=sys.stderr)
        return 1
    effective, unit = rate
    print(f"{args.date} {currency}: {unit} ₽ за единицу, курс от {effective}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
