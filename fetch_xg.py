# -*- coding: utf-8 -*-
"""
fetch_xg.py — сборщик xG-форы с Understat для GitHub Actions (вариант А).

Работает на серверах GitHub (их IP не заблокирован understat).
Раз в час: тянет 6 лиг, считает взвешенные xG-форы команд
(затухание half-life 5 матчей, как в уставе этап 0), пишет xg_forms.json.

Зависимостей нет — только стандартный Python (в Actions он 3.12).
"""
import json
import math
import re
import sys
import time
import urllib.request

LEAGUES = {
    "england": "EPL",
    "spain": "La_liga",
    "italy": "Serie_A",
    "germany": "Bundesliga",
    "france": "Ligue_1",
    "russia": "RFPL",
}
SEASON = "2026"  # сезон 2026/27
HALF_LIFE = 5    # устав: свежие матчи весят больше
N_MAX = 10       # глубина форы

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

_errors = {}  # диагностика пишется в JSON — читаем извне без доступа к логам


def fetch_league(code):
    url = f"https://understat.com/league/{code}/{SEASON}"
    cookie = None
    for attempt in range(3):
        try:
            hdr = dict(HEADERS)
            if cookie:
                hdr["Cookie"] = cookie
            req = urllib.request.Request(url, headers=hdr)
            resp = urllib.request.urlopen(req, timeout=30)
            set_cookie = resp.headers.get("Set-Cookie")
            if set_cookie:
                cookie = set_cookie.split(";")[0]
            html = resp.read().decode("utf-8", "ignore")
            if "teamsData" not in html:
                raise ValueError(f"страница без teamsData: http={resp.status} "
                                 f"len={len(html)} head={html[:120]!r}")
            m = re.search(r"teamsData\s*=\s*JSON\.parse\('(.*?)'\)", html, re.S)
            if not m:
                raise ValueError("teamsData есть, но паттерн не сматчился")
            raw = m.group(1).encode("utf-8").decode("unicode_escape")
            return json.loads(raw)
        except Exception as e:
            print(f"[{code}] попытка {attempt+1}: {e}", file=sys.stderr)
            _errors[code] = str(e)[:300]
            time.sleep(5 * (attempt + 1))
    return None


def decay_avg(matches, k_for, k_against, venue=None):
    ms = [m for m in matches if venue is None or m["home"] == (venue == "h")]
    ms = ms[:N_MAX]
    if not ms:
        return None
    ws = [0.5 ** (i / HALF_LIFE) for i in range(len(ms))]
    s = sum(ws)
    return {
        "scored": round(sum(w * m[k_for] for w, m in zip(ws, ms)) / s, 2),
        "conceded": round(sum(w * m[k_against] for w, m in zip(ws, ms)) / s, 2),
        "n": len(ms),
    }


def main():
    out = {"updated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "season": SEASON, "leagues": {}, "errors": _errors}
    for key, code in LEAGUES.items():
        data = fetch_league(code)
        if not data:
            print(f"[{code}] ПРОПУСК — не скачалось", file=sys.stderr)
            continue
        teams = {}
        for tid, t in data.items():
            hist = []
            for d in (t.get("history") or {}).values():
                hist.append({
                    "date": d.get("date", ""),
                    "home": d.get("h_a") == "h",
                    "xg_for": float(d.get("xG", 0) or 0),
                    "xg_against": float(d.get("xGA", 0) or 0),
                    "scored": int(d.get("scored", 0) or 0),
                    "missed": int(d.get("missed", 0) or 0),
                })
            hist.sort(key=lambda x: x["date"], reverse=True)
            teams[t["title"]] = {
                "all": decay_avg(hist, "xg_for", "xg_against"),
                "home": decay_avg(hist, "xg_for", "xg_against", venue="h"),
                "away": decay_avg(hist, "xg_for", "xg_against", venue="a"),
            }
        out["leagues"][key] = {"code": code, "teams": teams}
        print(f"[{code}] ок, {len(teams)} команд")
    with open("xg_forms.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print("ИТОГО лиг:", len(out["leagues"]), "| файл: xg_forms.json")


if __name__ == "__main__":
    main()
