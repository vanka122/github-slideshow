"""Дром (auto.drom.ru): поиск объявлений и оценка рынка по модели/году."""
from __future__ import annotations

import html as htmlmod
import re

from common import Http, Listing, parse_int, robust_median

BASE = "https://auto.drom.ru"
BRAND_SLUG = {
    "toyota": "toyota", "honda": "honda", "audi": "audi",
    "nissan": "nissan", "bmw": "bmw", "mercedes-benz": "mercedes-benz",
}

_BLOCK = re.compile(r'data-ftid="bulls-list_bull"')
_URL = re.compile(r'href="(https://auto\.drom\.ru/([^/]+)/([^/]+)/([^/]+)/(\d+)\.html)"')
_TITLE = re.compile(r'data-ftid="bull_title"[^>]*>\s*<h3[^>]*>(.*?)</h3>', re.S)
_PRICE = re.compile(r'data-ftid="bull_price"[^>]*>(.*?)</span>', re.S)
_LOC = re.compile(r'data-ftid="bull_location"[^>]*>(.*?)</span>', re.S)
_RATING = re.compile(r"(отличная цена|хорошая цена|нормальная цена|высокая цена|без оценки)")


def _text(s: str) -> str:
    return htmlmod.unescape(re.sub(r"<[^>]+>", "", s)).replace("\xa0", " ").strip()


def parse_list(page: str) -> list[Listing]:
    starts = [m.start() for m in _BLOCK.finditer(page)] + [len(page)]
    out = []
    for a, b in zip(starts, starts[1:]):
        blk = page[a:b]
        u = _URL.search(blk)
        t = _TITLE.search(blk)
        p = _PRICE.search(blk)
        if not (u and t and p):
            continue
        title = _text(t.group(1))
        ym = re.search(r",\s*(\d{4})", title)
        price = parse_int(_text(p.group(1)))
        if not ym or not price:
            continue
        loc = _LOC.search(blk)
        rating = _RATING.search(blk)
        city = _text(loc.group(1)) if loc else ""
        km = re.search(r"≈\s*([\d\s]+)\s*км", city)
        out.append(Listing(
            source="drom", id=u.group(5), url=u.group(1),
            brand=u.group(3), model=u.group(4), year=int(ym.group(1)),
            price=price, title=title, city=city,
            broken='bull_label_broken' in blk,
            nodocs='bull_label_nodocs' in blk,
            sold='bull_sold' in blk,
            rating=rating.group(1) if rating else "",
            extra={"km": int(re.sub(r"\s", "", km.group(1))) if km else 0},
        ))
    return out


def search_url(brand: str, max_price: int, page: int = 1, order: str = "",
               min_year: int | None = None, damaged: bool = False,
               city: str = "", radius_km: int = 0) -> str:
    region = f"{city}/" if city else ""
    path = f"{BASE}/{region}{BRAND_SLUG[brand]}/do-{max_price}/all/"
    if page > 1:
        path += f"page{page}/"
    q = ["unsold=1"]  # только непроданные
    if city and radius_km:
        q.append(f"distance={radius_km}")
    if order:
        q.append(f"order={order}")
    if min_year:
        q.append(f"minyear={min_year}")
    if damaged:
        q.append("damaged=1")  # только «требует ремонта / не на ходу»
    return path + "?" + "&".join(q)


class Drom:
    name = "drom"

    def __init__(self, http: Http, city: str = "", radius_km: int = 0):
        self.http = http
        self.city, self.radius_km = city, radius_km

    def fetch(self, url: str) -> str:
        r = self.http.get(url)
        r.encoding = r.encoding or "windows-1251"
        return r.text

    def search(self, brand: str, max_price: int, pages: int, min_year: int | None) -> list[Listing]:
        seen, res = set(), []
        # 1) сортировка «с отличной ценой» — сверху самые недооценённые нормальные машины
        # 2) свежие объявления — чтобы ловить новые
        # 3) битые / не на ходу — у них Дром не ставит оценку, считаем рынок сами
        variants = [dict(order="price_category"), dict(order=""), dict(order="", damaged=True)]
        for v in variants:
            for p in range(1, pages + 1):
                items = parse_list(self.fetch(search_url(brand, max_price, p, min_year=min_year,
                                                         city=self.city, radius_km=self.radius_km, **v)))
                if not items:
                    break
                for it in items:
                    # Дром округляет радиус вверх (500→1000 км), поэтому дорезаем по точному расстоянию
                    too_far = self.radius_km and it.extra.get("km", 0) > self.radius_km
                    if it.id not in seen and not it.sold and not too_far:
                        seen.add(it.id)
                        res.append(it)
        return res

    def market_price(self, brand: str, model: str, year: int, pages: int = 2) -> tuple[int | None, int]:
        """Медиана цен целых машин с документами той же модели, год ±1."""
        prices = []
        for p in range(1, pages + 1):
            url = f"{BASE}/{BRAND_SLUG.get(brand, brand)}/{model}/"
            if p > 1:
                url += f"page{p}/"
            url += f"?minyear={year - 1}&maxyear={year + 1}&unsold=1"
            items = parse_list(self.fetch(url))
            if not items:
                break
            prices += [i.price for i in items if not i.broken and not i.nodocs]
        return robust_median(prices), len(prices)

    def is_active(self, url: str) -> bool:
        """Объявление ещё продаётся (не снято и не помечено проданным)."""
        page = self.fetch(url)
        low = page.lower()
        return not ("bull_sold" in page or "снято с продажи" in low or "объявление удалено" in low
                    or "автомобиль продан" in low or "объявление не найдено" in low)
