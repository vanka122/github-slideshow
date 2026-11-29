"""Общие типы и утилиты."""
from __future__ import annotations

import random
import re
import statistics
import time
from dataclasses import dataclass, field, asdict

import requests

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


@dataclass
class Listing:
    source: str            # drom / autoru / avito
    id: str
    url: str
    brand: str             # нормализованный слаг марки: toyota, bmw, mercedes-benz ...
    model: str             # нормализованный слаг модели: corolla, 3-series, e-class ...
    year: int
    price: int
    title: str = ""
    city: str = ""
    broken: bool = False   # битая / требует ремонта / не на ходу
    nodocs: bool = False   # без документов / проблемы с ПТС
    sold: bool = False
    rating: str = ""       # оценка цены площадкой («отличная цена» и т.п.)
    extra: dict = field(default_factory=dict)

    def key(self) -> str:
        return f"{self.source}:{self.id}"

    def to_dict(self) -> dict:
        return asdict(self)


def parse_int(text: str) -> int | None:
    digits = re.sub(r"[^\d]", "", text or "")
    return int(digits) if digits else None


def robust_median(prices: list[int]) -> int | None:
    """Медиана после отсечения 10% самых дешёвых и самых дорогих."""
    prices = sorted(p for p in prices if p and p > 10_000)
    if len(prices) < 3:
        return None
    cut = len(prices) // 10
    trimmed = prices[cut: len(prices) - cut] if cut else prices
    return int(statistics.median(trimmed))


class Http:
    """requests.Session с паузами и повторами (бережно к сайтам)."""

    def __init__(self, delay: tuple[float, float] = (2.0, 5.0)):
        self.s = requests.Session()
        self.s.headers.update({
            "User-Agent": UA,
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.5",
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        })
        self.delay = delay

    def _sleep(self):
        time.sleep(random.uniform(*self.delay))

    def get(self, url: str, **kw) -> requests.Response:
        return self._req("GET", url, **kw)

    def post(self, url: str, **kw) -> requests.Response:
        return self._req("POST", url, **kw)

    def _req(self, method: str, url: str, **kw) -> requests.Response:
        last = None
        for attempt in range(3):
            self._sleep()
            try:
                r = self.s.request(method, url, timeout=30, **kw)
                if r.status_code in (429, 439, 503):
                    time.sleep(20 * (attempt + 1))
                    last = r
                    continue
                return r
            except requests.RequestException as e:  # сеть
                last = e
                time.sleep(5 * (attempt + 1))
        if isinstance(last, requests.Response):
            return last
        raise RuntimeError(f"{url}: {last}")


# ---- нормализация названий моделей между площадками -----------------------

BRAND_ALIASES = {
    "toyota": "toyota", "тойота": "toyota",
    "honda": "honda", "хонда": "honda",
    "audi": "audi", "ауди": "audi",
    "nissan": "nissan", "ниссан": "nissan",
    "bmw": "bmw", "бмв": "bmw",
    "mercedes-benz": "mercedes-benz", "mercedes": "mercedes-benz", "мерседес": "mercedes-benz",
}


def norm_model(raw: str) -> str:
    """'3 серия' -> '3-series', 'E-класс' -> 'e-class', 'Land Cruiser Prado' -> 'land_cruiser_prado'."""
    m = (raw or "").strip().lower()
    m = re.sub(r"\s*серия$", "-series", m)
    m = re.sub(r"\s*series$", "-series", m)
    m = re.sub(r"[\s-]*класс$", "-class", m)
    m = re.sub(r"[\s-]*klasse$", "-class", m)
    m = re.sub(r"[\s-]*class$", "-class", m)
    m = m.replace(" ", "_")
    return m


# ---- гео ---------------------------------------------------------------------
import math  # noqa: E402

# город: (слаг Дрома, слаг Авито, geo_id Авто.ру, широта, долгота)
CITIES = {
    "novokuznetsk": ("novokuznetsk", "novokuznetsk", 237, 53.7557, 87.1099),
    "kemerovo": ("kemerovo", "kemerovo", 64, 55.3547, 86.0873),
    "novosibirsk": ("novosibirsk", "novosibirsk", 65, 55.0302, 82.9204),
    "barnaul": ("barnaul", "barnaul", 197, 53.3474, 83.7784),
}


def km_between(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a)) * 1.2  # *1.2 — грубая поправка «по дороге»
