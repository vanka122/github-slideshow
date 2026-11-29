#!/usr/bin/env python3
"""Car Hunter — мониторинг недооценённых авто на Дроме, Авто.ру и Авито.

Логика: берём объявления выбранных марок дешевле max_price, для каждой
модели+года считаем «рынок» = медиану цен целых машин с документами
(год ±1) и оставляем те, где рынок >= min_market. Новые находки шлём в
Telegram и складываем в report.html / found.csv.

  python hunter.py --once        # один проход
  python hunter.py               # бесконечный мониторинг раз в interval_minutes
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import os
import sqlite3
import sys
import time
import traceback
from datetime import datetime

import requests
import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import Http, Listing  # noqa: E402
from sources.drom import Drom  # noqa: E402
from sources.autoru import AutoRu  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "hunter.db")
MARKET_TTL = 3 * 24 * 3600


class Store:
    def __init__(self, path=DB):
        self.c = sqlite3.connect(path)
        self.c.execute("create table if not exists seen(key text primary key, ts real, data text, market int)")
        self.c.execute("create table if not exists market(key text primary key, ts real, price int, n int)")

    def market_get(self, key):
        r = self.c.execute("select ts, price, n from market where key=?", (key,)).fetchone()
        if r and time.time() - r[0] < MARKET_TTL:
            return r[1], r[2]
        return None

    def market_put(self, key, price, n):
        self.c.execute("replace into market values(?,?,?,?)", (key, time.time(), price, n))
        self.c.commit()

    def is_new(self, key):
        return self.c.execute("select 1 from seen where key=?", (key,)).fetchone() is None

    def add(self, l: Listing, market: int):
        self.c.execute("replace into seen values(?,?,?,?)", (l.key(), time.time(), json.dumps(l.to_dict(), ensure_ascii=False), market))
        self.c.commit()

    def all_found(self):
        rows = self.c.execute("select data, market, ts from seen order by ts desc").fetchall()
        return [(Listing(**json.loads(d)), m, ts) for d, m, ts in rows]


class Hunter:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.store = Store()
        self.drom = Drom(Http(), cfg.get("home_city", ""), cfg.get("radius_km", 0))
        self.sources = []
        if cfg["sources"].get("drom"):
            self.sources.append(self.drom)
        if cfg["sources"].get("autoru"):
            self.autoru = AutoRu(Http(), cfg.get("autoru", {}).get("cookie", ""),
                                 cfg.get("home_city", ""), cfg.get("radius_km", 0))
            self.sources.append(self.autoru)
        if cfg["sources"].get("avito"):
            try:
                from sources.avito import Avito
                self.sources.append(Avito(False, cfg.get("home_city", ""), cfg.get("radius_km", 0)))
            except ImportError:
                print("[avito] не установлен Playwright: pip install playwright && python -m playwright install chromium")

    # «рынок»: сначала по Дрому (у него лучше всего структурированы модели), фолбэк — Авто.ру
    def market(self, l: Listing) -> tuple[int | None, int]:
        key = f"{l.brand}/{l.model}/{l.year}"
        cached = self.store.market_get(key)
        if cached:
            return cached
        price, n = None, 0
        try:
            price, n = self.drom.market_price(l.brand, l.model, l.year)
        except Exception as e:
            print(f"  [market drom] {key}: {e}")
        if price is None and l.source == "autoru" and hasattr(self, "autoru"):
            try:
                price, n = self.autoru.market_price(l.brand, l.extra.get("model_code", l.model), l.year)
            except Exception as e:
                print(f"  [market autoru] {key}: {e}")
        self.store.market_put(key, price or 0, n)
        return price or 0, n

    def run_once(self) -> list[tuple[Listing, int]]:
        c = self.cfg
        hits = []
        for src in self.sources:
            for brand in c["brands"]:
                try:
                    items = src.search(brand, c["max_price"], c["pages_per_search"], c.get("min_year"))
                except Exception as e:
                    print(f"[{src.name}/{brand}] ошибка: {e}")
                    continue
                print(f"[{src.name}/{brand}] объявлений: {len(items)}")
                for l in items:
                    if l.price > c["max_price"] or not self.store.is_new(l.key()):
                        continue
                    if l.broken and not c["include_broken"]:
                        continue
                    if l.nodocs and not c["include_nodocs"]:
                        continue
                    m, n = self.market(l)
                    disc = 100 - l.price * 100 // m if m else 0
                    if (m >= c["min_market"] and m <= c.get("max_market", 10**9)
                            and disc <= c.get("max_discount", 100) and n >= 4):
                        # перед отправкой убеждаемся, что машина ещё не продана
                        if l.source == "drom":
                            try:
                                if not self.drom.is_active(l.url):
                                    continue
                            except Exception:
                                pass
                        l.extra["market_n"] = n
                        self.store.add(l, m)
                        hits.append((l, m))
                        self.notify(l, m)
                        print(f"  НАШЁЛ: {l.title} {l.price:,} ₽ (рынок ~{m:,}) {l.url}")
        self.report()
        return hits

    def notify(self, l: Listing, m: int):
        t = self.cfg.get("telegram", {})
        if not t.get("bot_token") or not t.get("chat_id"):
            return
        tags = " ".join(x for x in ["🔧 битая/не на ходу" if l.broken else "", "📄 без док." if l.nodocs else ""] if x)
        text = (f"🚗 <b>{html.escape(l.title)}</b> — {l.city}\n"
                f"Цена: <b>{l.price:,} ₽</b> | рынок ~{m:,} ₽ (−{100 - l.price * 100 // m}%)\n"
                f"{tags}\n{l.source}: {l.url}").replace(",", " ")
        try:
            requests.post(f"https://api.telegram.org/bot{t['bot_token']}/sendMessage",
                          data={"chat_id": t["chat_id"], "text": text, "parse_mode": "HTML"}, timeout=20)
        except requests.RequestException as e:
            print(f"[telegram] {e}")

    def report(self):
        rows = self.store.all_found()
        sp = lambda n: f"{n:,}".replace(",", " ")
        disc = lambda l, m: 100 - l.price * 100 // max(m, 1)
        # CSV для Excel: ссылка через ГИПЕРССЫЛКА, чтобы кликалась
        with open(os.path.join(HERE, "found.csv"), "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(["найдено", "площадка", "авто", "год", "цена", "рынок", "скидка %", "битая", "город",
                        "со слов продавца", "ссылка"])
            for l, m, ts in rows:
                w.writerow([datetime.fromtimestamp(ts).strftime("%d.%m %H:%M"), l.source, l.title, l.year, l.price, m,
                            disc(l, m), "да" if l.broken else "", l.city, l.extra.get("note", ""),
                            l.url])
        # Excel-файл с настоящими кликабельными ссылками
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Font
            wb = Workbook()
            ws = wb.active
            ws.title = "Находки"
            ws.append(["Авто", "Цена ₽", "Рынок ₽", "Ниже %", "Битая", "Город", "Со слов продавца", "Ссылка", "Сайт", "Найдено"])
            for c in ws[1]:
                c.font = Font(bold=True)
            for l, m, ts in rows:
                ws.append([l.title, l.price, m, disc(l, m), "да" if l.broken else "", l.city,
                           l.extra.get("note", ""), "открыть", l.source, datetime.fromtimestamp(ts).strftime("%d.%m %H:%M")])
                for col in (1, 8):
                    cell = ws.cell(row=ws.max_row, column=col)
                    cell.hyperlink = l.url
                    cell.font = Font(color="0563C1", underline="single")
            for col, wdt in zip("ABCDEFGHIJ", (32, 10, 10, 8, 7, 26, 55, 10, 8, 12)):
                ws.column_dimensions[col].width = wdt
            wb.save(os.path.join(HERE, "found.xlsx"))
        except ImportError:
            pass
        cards = "\n".join(f"""<div class="card">
  <a class="title" href="{html.escape(l.url)}" target="_blank" rel="noopener">{html.escape(l.title)}</a>
  <div class="price"><b>{sp(l.price)} ₽</b> · рынок ~{sp(m)} ₽ · <span class="d">−{disc(l, m)}%</span>{' · 🔧 битая/не на ходу' if l.broken else ''}</div>
  <div>{html.escape(l.city)} · {l.source}</div>
  <div class="note">{html.escape(l.extra.get('note', ''))}</div>
  <a class="url" href="{html.escape(l.url)}" target="_blank" rel="noopener">{html.escape(l.url)}</a>
</div>""" for l, m, ts in rows)
        page = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Car Hunter</title>
<style>body{{font-family:system-ui,sans-serif;margin:16px;background:#fff;color:#111}}
.card{{border:1px solid #ddd;border-radius:10px;padding:12px;margin:10px 0}}
.title{{font-size:18px;font-weight:600}} a{{color:#0a58ca}} .d{{color:#198754;font-weight:600}}
.note{{color:#555;margin:4px 0}} .url{{font-size:13px;word-break:break-all}}</style></head>
<body><h2>Найдено: {len(rows)}</h2>{cards}</body></html>"""
        with open(os.path.join(HERE, "report.html"), "w", encoding="utf-8") as f:
            f.write(page)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="один проход и выход")
    ap.add_argument("--config", default=os.path.join(HERE, "config.yaml"))
    a = ap.parse_args()
    cfg = yaml.safe_load(open(a.config, encoding="utf-8"))
    h = Hunter(cfg)
    while True:
        print(f"\n=== Проход {datetime.now():%d.%m %H:%M} ===")
        try:
            hits = h.run_once()
            print(f"Новых находок: {len(hits)}. Отчёт: report.html, found.xlsx")
        except Exception:
            traceback.print_exc()
        if a.once:
            break
        time.sleep(cfg.get("interval_minutes", 20) * 60)


if __name__ == "__main__":
    main()
