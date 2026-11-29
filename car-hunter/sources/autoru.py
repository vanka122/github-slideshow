"""Авто.ру: внутренний JSON-эндпоинт листинга (тот же, что использует сайт).

Работает только с российского IP. Если Авто.ру показал капчу — запустите
с флагом --autoru-cookies и вставьте cookie из браузера в config.yaml
(autoru.cookie), тогда запросы пойдут от имени вашей сессии.
"""
from __future__ import annotations

from common import CITIES, Http, Listing, km_between, norm_model, robust_median

BASE = "https://auto.ru"
MARK = {
    "toyota": "TOYOTA", "honda": "HONDA", "audi": "AUDI",
    "nissan": "NISSAN", "bmw": "BMW", "mercedes-benz": "MERCEDES",
}
MARK_BACK = {v: k for k, v in MARK.items()}


class AutoRu:
    name = "autoru"

    def __init__(self, http: Http, cookie: str = "", city: str = "", radius_km: int = 0):
        self.http = http
        self.city, self.radius_km = CITIES.get(city), radius_km
        self.ready = False
        if cookie:
            self.http.s.headers["Cookie"] = cookie

    def _init(self):
        if self.ready:
            return
        self.http.get(BASE + "/")  # получаем _csrf_token
        token = self.http.s.cookies.get("_csrf_token", "")
        if not token and "Cookie" in self.http.s.headers:
            for part in self.http.s.headers["Cookie"].split(";"):
                k, _, v = part.strip().partition("=")
                if k == "_csrf_token":
                    token = v
        self.http.s.headers.update({
            "x-csrf-token": token,
            "x-client-app-version": "1",
            "x-requested-with": "XMLHttpRequest",
            "content-type": "application/json",
            "origin": BASE,
            "referer": BASE + "/rossiya/cars/all/",
        })
        self.ready = True

    def _listing(self, body: dict) -> list[dict]:
        self._init()
        r = self.http.post(BASE + "/-/ajax/desktop/listing/", json=body)
        if r.status_code != 200:
            raise RuntimeError(f"auto.ru HTTP {r.status_code} (капча? см. README)")
        return r.json().get("offers", [])

    @staticmethod
    def _to_listing(o: dict) -> Listing | None:
        try:
            vi = o["vehicle_info"]
            mark = vi["mark_info"]["code"]
            model = vi["model_info"]["code"]
            price = int(o["price_info"]["RUR"])
            year = int(o["documents"]["year"])
        except (KeyError, TypeError, ValueError):
            return None
        state = o.get("state", {})
        url = f"{BASE}/cars/used/sale/{mark.lower()}/{model.lower()}/{o['id']}-{o['hash']}/"
        loc = o.get("seller", {}).get("location", {}) or {}
        city = (loc.get("region_info") or {}).get("name", "")
        coord = loc.get("coord") or {}
        return Listing(
            source="autoru", id=f"{o['id']}-{o['hash']}", url=url,
            brand=MARK_BACK.get(mark, mark.lower()), model=norm_model(vi["model_info"].get("name", model)),
            year=year, price=price,
            title=f"{vi['mark_info'].get('name', mark)} {vi['model_info'].get('name', model)}, {year}",
            city=city,
            broken=not state.get("state_not_beaten", True),
            nodocs=o.get("documents", {}).get("pts") == "NO_PTS",
            extra={"model_code": model, "lat": coord.get("latitude"), "lon": coord.get("longitude")},
        )

    def search(self, brand: str, max_price: int, pages: int, min_year: int | None) -> list[Listing]:
        res = []
        for sort in ("fresh_relevance_1-desc", "price-asc"):
            for p in range(1, pages + 1):
                body = {
                    "category": "cars", "section": "all", "output_type": "list",
                    "catalog_filter": [{"mark": MARK[brand]}],
                    "price_to": max_price, "damage_group": "ANY", "customs_state_group": "DOESNT_MATTER",
                    "sort": sort, "page": p, "geo_id": [225],  # 225 = вся Россия
                }
                if self.city and self.radius_km:
                    # Авто.ру знает радиусы 100…500 и 1000 — берём ближайший больший и дорезаем по координатам
                    body["geo_id"] = [self.city[2]]
                    body["geo_radius"] = next(r for r in (100, 200, 300, 400, 500, 1000, 2000) if r >= self.radius_km)
                if min_year:
                    body["year_from"] = min_year
                offers = self._listing(body)
                if not offers:
                    break
                for l in map(self._to_listing, offers):
                    if not l:
                        continue
                    if self.city and self.radius_km and l.extra.get("lat"):
                        km = km_between(self.city[3], self.city[4], l.extra["lat"], l.extra["lon"])
                        if km > self.radius_km:
                            continue
                        l.city = f"{l.city} (≈ {int(km)} км)"
                    res.append(l)
        uniq = {l.id: l for l in res}
        return list(uniq.values())

    def market_price(self, brand: str, model_code: str, year: int) -> tuple[int | None, int]:
        body = {
            "category": "cars", "section": "all", "output_type": "list",
            "catalog_filter": [{"mark": MARK.get(brand, brand.upper()), "model": model_code.upper()}],
            "year_from": year - 1, "year_to": year + 1, "damage_group": "NOT_BEATEN",
            "sort": "fresh_relevance_1-desc", "page": 1, "geo_id": [225],
        }
        prices = [int(o["price_info"]["RUR"]) for o in self._listing(body) if o.get("price_info")]
        return robust_median(prices), len(prices)
