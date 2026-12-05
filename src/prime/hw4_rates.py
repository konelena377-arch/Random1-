"""Курс ЦБ за единицу валюты и локальный SQLite-кэш"""

import logging
import sqlite3
from datetime import datetime
from decimal import Decimal
from time import sleep
from xml.etree import ElementTree

import requests

URL = "https://www.cbr.ru/scripts/XML_daily.asp"
logger = logging.getLogger(__name__)

def parse_rate(xml, currency):
    root = ElementTree.fromstring(xml)
    effective = datetime.strptime(root.attrib["Date"], "%d.%m.%Y").date()
    for entry in root.findall("Valute"):
        if entry.findtext("CharCode") == currency:
            unit = entry.findtext("VunitRate")
            if unit and unit.strip():
                rate = Decimal(unit.replace(",", "."))
            else:
                value = Decimal(entry.findtext("Value", "").replace(",", "."))
                rate = value / Decimal(entry.findtext("Nominal", ""))
            if not rate.is_finite() or rate <= 0:
                raise ValueError("некорректный курс")
            return effective.isoformat(), str(rate)
    raise ValueError("валюта отсутствует в XML")   

def fetch_rate(day, currency, get, pause):
    for attempt in range(1, 4):
        retry = False
        try:
            reply = get(URL, params={"date_req": day.strftime("%d/%m/%Y")}, timeout=10)
        except (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError) as error:
            reason = type(error).__name__
            retry = True
        except requests.RequestException as error:
            reason = type(error).__name__
        else:
            status = reply.status_code
            if status == 200:
                try:
                    effective, rate = parse_rate(reply.content, currency)
                    return (effective, rate), ""
                except (ElementTree.ParseError, ValueError, ArithmeticError, LookupError):
                    reason = "некорректный XML или курс"
            else:
                reason = f"HTTP {status}"
                retry = status == 429 or 500 <= status <= 599

        logger.warning("ЦБ %s %s, попытка %d: %s", day, currency, attempt, reason)
        if not retry or attempt == 3:
            return None, reason
        pause(0.5 * 2 ** (attempt - 1))

def open_cache(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("""
        CREATE TABLE IF NOT EXISTS rates (
            request_day TEXT NOT NULL,
            currency TEXT NOT NULL,
            effective_day TEXT NOT NULL,
            rub_per_unit TEXT NOT NULL,
            PRIMARY KEY (request_day, currency))""")
    return db

def get_rate(db, day, currency, *, refresh=False, get=requests.get, pause=sleep):
    key = (day.isoformat(), currency)
    cached = db.execute(
        "SELECT effective_day, rub_per_unit FROM rates WHERE request_day=? AND currency=?",
        key,).fetchone()
    if cached and not refresh:
        return cached, ""

    rate, reason = fetch_rate(day, currency, get, pause)
    if rate is not None:
        with db:
            db.execute("""
                INSERT INTO rates VALUES (?, ?, ?, ?)
                ON CONFLICT(request_day, currency) DO UPDATE SET
                    effective_day=excluded.effective_day,
                    rub_per_unit=excluded.rub_per_unit
            """, (*key, *rate))
    return rate, reason
