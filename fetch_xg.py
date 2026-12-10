# -*- coding: utf-8 -*-
"""
fetch_xg.py — сборщик xG-форы, v2 (11.12).

Источник: football-data.co.uk (HxG/AxG — xG матча + результат).
Understat отключён: блокирует и домашние IP, и IP GitHub Actions
(проверено 10.12 — всем лигам отдаёт заглушку 26 719 байт).

РПЛ в football-data нет (отключена с 2022) — по РПЛ канал честно молчит,
конвейер остаётся на головой форме (устав, раздел 11).

Затухание half-life 5 матчей (устав, этап 0). Зависимостей нет.
"""
import csv
import io
import json
import sys
import time
import urllib.request

# наш ключ лиги -> код football-data
LEAGUES = {
    "england": "E0",
    "spain": "SP1",
    "italy": "I1",
    "germany": "D1",
    "france": "F1",
    "netherlands": "N1",
    "portugal": "P1",
    "belgium": "B1",
    "turkey": "T1",
    "scotland": "SC0",
}
SEASON = "2627"   # 2026/27
HALF_LIFE = 5
N_MAX = 10

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
_errors = {}


def fetch_csv(code):
    url = f"https://www.football-data.co.uk/mmz4281/{SEASON}/{code}.csv"
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            return urllib.request.urlopen(req, timeout=40).read().decode("utf-8-sig", "ignore")
        except Exception as e:
            last = str(e)[:250]
            time.sleep(4 * (attempt + 1))
    _errors[code] = last or "unknown"
    return None


def build_team_forms(text):
    """CSV -> {team: {all/home/away: {scored, conceded, n}}} на xG."""
    teams = {}

    def add(team, venue, xg_for, xg_against):
        t = teams.setdefault(team, {"all": [], "home": [], "away": []})
        t["all"].append((xg_for, xg_against))
        t[venue].append((xg_for, xg_against))

    rdr = csv.DictReader(io.StringIO(text))
    for row in rdr:
        home = (row.get("HomeTeam") or "").strip()
        away = (row.get("AwayTeam") or "").strip()
        if not home or not away:
            continue
        try:
            hxg = float(row["HxG"])
            axg = float(row["AxG"])
        except (KeyError, ValueError, TypeError):
            continue  # строка без xG (матч ещё не сыгран/нет данных)
        add(home, "home", hxg, axg)
        add(away, "away", axg, hxg)

    out = {}
    for team, d in teams.items():
        entry = {}
        for venue in ("all", "home", "away"):
            ms = d[venue][-N_MAX:]           # csv по датам — хвост = свежие
            ms = ms[::-1]                    # свежие первые
            if not ms:
                entry[venue] = None
                continue
            ws = [0.5 ** (i / HALF_LIFE) for i in range(len(ms))]
            s = sum(ws)
            entry[venue] = {
                "scored": round(sum(w * m[0] for w, m in zip(ws, ms)) / s, 2),
                "conceded": round(sum(w * m[1] for w, m in zip(ws, ms)) / s, 2),
                "n": len(ms),
            }
        out[team] = entry
    return out


def main():
    out = {"updated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "season": SEASON, "source": "football-data.co.uk",
           "leagues": {}, "errors": _errors}
    for key, code in LEAGUES.items():
        text = fetch_csv(code)
        if not text:
            print(f"[{code}] ПРОПУСК", file=sys.stderr)
            continue
        teams = build_team_forms(text)
        out["leagues"][key] = {"code": code, "teams": teams}
        print(f"[{code}] ок, {len(teams)} команд")
    with open("xg_forms.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print("ИТОГО лиг:", len(out["leagues"]))


if __name__ == "__main__":
    main()
