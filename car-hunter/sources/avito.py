"""Авито: у Авито жёсткая защита от ботов, поэтому идём через настоящий браузер
(Playwright) с сохранённым профилем. При первом запуске окно браузера откроется,
если Авито покажет проверку «я не робот» — пройдите её руками один раз,
дальше профиль запомнится (папка .avito_profile).
"""
from __future__ import annotations

import random
import re
import time

from common import CITIES, Listing, norm_model, parse_int

BRAND_SLUG = {
    "toyota": "toyota", "honda": "honda", "audi": "audi",
    "nissan": "nissan", "bmw": "bmw", "mercedes-benz": "mercedes-benz",
}
TITLE_RE = re.compile(r"^(?P<brand>[^,]+?)\s+(?P<model>.+?),\s*(?P<year>\d{4})")


class Avito:
    name = "avito"

    def __init__(self, headless: bool = False, city: str = "", radius_km: int = 0):
        self.city, self.radius_km = CITIES.get(city), radius_km
        from playwright.sync_api import sync_playwright  # импорт тут: Авито — опционально
        self._pw = sync_playwright().start()
        self.ctx = self._pw.chromium.launch_persistent_context(
            ".avito_profile", headless=headless, locale="ru-RU",
            viewport={"width": 1366, "height": 900},
        )
        self.page = self.ctx.new_page()

    def close(self):
        self.ctx.close()
        self._pw.stop()

    def _open(self, url: str):
        self.page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        time.sleep(random.uniform(3, 6))
        if "Доступ ограничен" in self.page.title():
            print("[avito] Проверка безопасности — пройдите её в окне браузера, жду до 3 минут…")
            self.page.wait_for_function("!document.title.includes('Доступ ограничен')", timeout=180_000)

    def _parse(self, brand: str) -> list[Listing]:
        out = []
        for el in self.page.query_selector_all('[data-marker="item"]'):
            a = el.query_selector('[data-marker="item-title"]')
            pr = el.query_selector('[itemprop="price"]')
            if not a or not pr:
                continue
            title = (a.get_attribute("title") or a.inner_text()).strip()
            m = TITLE_RE.match(title)
            price = parse_int(pr.get_attribute("content") or "")
            if not m or not price:
                continue
            text = el.inner_text().lower()
            geo = el.query_selector('[data-marker="item-address"]') or el.query_selector('[class*="geo"]')
            href = a.get_attribute("href") or ""
            out.append(Listing(
                source="avito", id=el.get_attribute("data-item-id") or href, url="https://www.avito.ru" + href,
                brand=brand, model=norm_model(m.group("model")), year=int(m.group("year")),
                price=price, title=title, city=geo.inner_text().strip() if geo else "",
                broken=("битый" in text or "не на ходу" in text or "требует ремонта" in text),
            ))
        return out

    def search(self, brand: str, max_price: int, pages: int, min_year: int | None) -> list[Listing]:
        res = {}
        for p in range(1, pages + 1):
            region = self.city[1] if self.city else "rossiya"
            url = f"https://www.avito.ru/{region}/avtomobili/{BRAND_SLUG[brand]}?pmax={max_price}&s=104&p={p}"
            if self.city and self.radius_km:
                # у Авито максимальный радиус в фильтре — 500 км
                url += f"&radius={min(self.radius_km, 500)}"
            self._open(url)
            items = self._parse(brand)
            if not items:
                break
            for it in items:
                if not min_year or it.year >= min_year:
                    res[it.id] = it
        return list(res.values())
