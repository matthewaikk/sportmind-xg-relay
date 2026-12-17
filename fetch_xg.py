# -*- coding: utf-8 -*-
"""
fetch_xg.py — сборщик xG-форы, v3 (16.12). «xG-фабрика».

Два источника, один JSON. Ключи лиг = ключи скана (sport_intel.LEAGUES).

ИСТОЧНИК 1 — football-data.co.uk (HxG/AxG, настоящий xG матча).
  14 лиг скана, надёжно отдаёт с любых IP. Лимит: нет кубков/ЛЧ/ЛЕ/Скандинавии.

ИСТОЧНИК 2 — Sofascore (shotmap -> сумма xG матча).
  Покрывает всё остальное: кубки Италии/Франции/Англии, ЛЧ, ЛЕ, Бразилия,
  Аргентина, США, Мексика, Норвегия, Дания, Швеция.
  С машины Матвея отдаёт 403 (Cloudflare) — поэтому сбор идёт здесь,
  с серверов GitHub. Если и здесь 403 — лига честно уходит в errors,
  конвейер остаётся на головой форме (устав, раздел 11).

Форма: затухание half-life 5 матчей, макс 10, свежие первые (устав, этап 0).
Зависимостей нет — только стандартная библиотека.
"""
import csv
import io
import json
import re
import sys
import time
import urllib.parse
import urllib.request

SEASON = "2627"
HALF_LIFE = 5
N_MAX = 10
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                         "AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/126.0 Safari/537.36",
           "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
           "Accept-Language": "en-US,en;q=0.9"}
_errors = {}

# Транспорт: curl_cffi имитирует TLS-почерк Chrome — Cloudflare (Sofascore)
# часто пропускает такие запросы даже с датацентерных IP (GitHub Actions),
# где чистый urllib получает 403. Нет библиотеки — честный fallback.
try:
    from curl_cffi import requests as _cffi
except Exception:
    _cffi = None

# --- Источник 1: football-data (ключ скана -> код лиги) ---
FD_LEAGUES = {
    "england": "E0", "spain": "SP1", "france": "F1", "germany": "D1",
    "italy": "I1", "turkey": "T1", "netherlands": "N1", "portugal": "P1",
    "belgium": "B1", "spain2": "SP2", "italy2": "I2", "germany2": "D2",
    "france2": "F2", "scotland": "SC0",
}

# --- Источник 2: Sofascore (ключ скана -> имя турнира для поиска) ---
SOFA_LEAGUES = {
    "italycup":    "Coppa Italia",
    "francecup":   "Coupe de France",
    "englandcup":  "FA Cup",
    "champions":   "UEFA Champions League",
    "europa":      "UEFA Europa League",
    "brazil":      "Brasileirão",
    "argentina":   "Primera División Argentina",
    "usa":         "Major League Soccer",
    "mexico":      "Liga MX",
    "norway":      "Eliteserien",
    "denmark":     "Superliga",
    "sweden":      "Allsvenskan",
}


def _get(url, binary=False):
    last = None
    for attempt in range(3):
        try:
            if _cffi is not None:
                r = _cffi.get(url, headers=HEADERS, timeout=40, impersonate="chrome")
                if r.status_code != 200:
                    raise RuntimeError(f"HTTP {r.status_code}")
                data = r.content
            else:
                req = urllib.request.Request(url, headers=HEADERS)
                data = urllib.request.urlopen(req, timeout=40).read()
            return data if binary else data.decode("utf-8", "ignore")
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:150]}"
            time.sleep(3 * (attempt + 1))
    return None if not last else (_err(last) or None)


def _err(msg):
    _errors.setdefault("http", []).append(msg)
    return None


def decay(matches):
    """[(xg_for, xg_against), свежие первые] -> взвешенная форма."""
    if not matches:
        return None
    ws = [0.5 ** (i / HALF_LIFE) for i in range(len(matches))]
    s = sum(ws)
    return {"scored": round(sum(w * m[0] for w, m in zip(ws, matches)) / s, 2),
            "conceded": round(sum(w * m[1] for w, m in zip(ws, matches)) / s, 2),
            "n": len(matches)}


# ==================== ИСТОЧНИК 1: football-data ====================

def build_team_forms_fd(text):
    teams = {}

    def add(team, venue, xf, xa):
        t = teams.setdefault(team, {"all": [], "home": [], "away": []})
        t["all"].append((xf, xa))
        t[venue].append((xf, xa))

    for row in csv.DictReader(io.StringIO(text)):
        home = (row.get("HomeTeam") or "").strip()
        away = (row.get("AwayTeam") or "").strip()
        if not home or not away:
            continue
        try:
            hxg, axg = float(row["HxG"]), float(row["AxG"])
        except (KeyError, ValueError, TypeError):
            continue
        add(home, "home", hxg, axg)
        add(away, "away", axg, hxg)

    out = {}
    for team, d in teams.items():
        out[team] = {}
        for venue in ("all", "home", "away"):
            ms = d[venue][-N_MAX:][::-1]
            out[team][venue] = decay(ms)
    return out


def fetch_fd():
    leagues = {}
    for key, code in FD_LEAGUES.items():
        url = f"https://www.football-data.co.uk/mmz4281/{SEASON}/{code}.csv"
        text = _get(url)
        if not text or "HomeTeam" not in text[:300]:
            print(f"[fd:{code}] ПРОПУСК", file=sys.stderr)
            continue
        teams = build_team_forms_fd(text)
        leagues[key] = {"code": code, "source": "football-data", "teams": teams}
        print(f"[fd:{code}] ок, {len(teams)} команд")
    return leagues


# ==================== ИСТОЧНИК 2: Sofascore ====================

def _jget(url):
    txt = _get(url)
    if not txt:
        return None
    try:
        return json.loads(txt)
    except Exception:
        return None


def _norm(s):
    return re.sub(r"[^a-z0-9 ]", "", (s or "").lower()).strip()


def _find_tournament(name):
    d = _jget("https://www.sofascore.com/api/v1/search/all?q="
              + urllib.parse.quote(name))
    if not d:
        return None
    found = []

    def walk(o):
        if isinstance(o, dict):
            t = o.get("uniqueTournament")
            if isinstance(t, dict) and t.get("id"):
                found.append(t)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(d)
    want = _norm(name)
    for t in found:
        if _norm(t.get("name", "")) == want:
            return t
    return found[0] if found else None


def _season_id(tid):
    d = _jget(f"https://www.sofascore.com/api/v1/unique-tournament/{tid}/seasons")
    for s in (d or {}).get("seasons", []):
        if s.get("year") == "26/27" or s.get("year") == "2026/2027":
            return s["id"]
    seasons = (d or {}).get("seasons") or []
    return seasons[0]["id"] if seasons else None


def _xg_from_shotmap(eid, home_id, away_id):
    """Сумма xG по shotmap матча -> (home_xg, away_xg) | None."""
    d = _jget(f"https://www.sofascore.com/api/v1/event/{eid}/shotmap")
    shots = (d or {}).get("shotmap") or []
    if not shots:
        return None
    hxg = axg = 0.0
    for sh in shots:
        xg = sh.get("expectedGoals")
        if xg is None:
            continue
        tid = (sh.get("team") or {}).get("id")
        if tid == home_id:
            hxg += xg
        elif tid == away_id:
            axg += xg
    if hxg == 0.0 and axg == 0.0:
        return None
    return round(hxg, 2), round(axg, 2)


def _team_events(tid):
    d = _jget(f"https://www.sofascore.com/api/v1/team/{tid}/events/last/0")
    events = []
    for ev in (d or {}).get("events", []):
        if (ev.get("status") or {}).get("type") != "finished":
            continue
        events.append(ev)
    return events


def fetch_sofa():
    leagues = {}
    for key, name in SOFA_LEAGUES.items():
        tour = _find_tournament(name)
        if not tour:
            print(f"[sofa:{key}] турнир не найден: {name}", file=sys.stderr)
            continue
        sid = _season_id(tour["id"])
        if not sid:
            print(f"[sofa:{key}] сезон не найден", file=sys.stderr)
            continue
        td = _jget(f"https://www.sofascore.com/api/v1/unique-tournament/"
                   f"{tour['id']}/season/{sid}/teams")
        teams_raw = (td or {}).get("teams") or []
        teams = {}
        n_done = 0
        for t in teams_raw:
            title = t.get("name") or t.get("shortName")
            tid = t.get("id")
            if not title or not tid:
                continue
            entry = teams.setdefault(title, {"all": [], "home": [], "away": []})
            events = _team_events(tid)[:N_MAX]
            for ev in events:
                hid = ((ev.get("homeTeam") or {}).get("id"))
                aid = ((ev.get("awayTeam") or {}).get("id"))
                res = _xg_from_shotmap(ev["id"], hid, aid)
                if not res:
                    continue
                is_home = hid == tid
                xf, xa = (res[0], res[1]) if is_home else (res[1], res[0])
                entry["all"].append((xf, xa))
                entry["home" if is_home else "away"].append((xf, xa))
                n_done += 1
                time.sleep(0.25)  # не душим API
            time.sleep(0.15)
        out = {}
        for team, d in teams.items():
            out[team] = {v: decay(d[v]) for v in ("all", "home", "away")}
        leagues[key] = {"sofa_id": tour["id"], "source": "sofascore",
                        "teams": out}
        have_xg = sum(1 for t in out.values() if t["all"])
        print(f"[sofa:{key}] {name}: команд {len(out)}, с xG {have_xg}")
        if have_xg == 0:
            _errors.setdefault("sofa_no_xg", []).append(key)
    return leagues


def _ensure_cffi():
    """curl_cffi не в stdlib, а workflow на GitHub его не ставит — ставим
    сами при старте (Actions имеют интернет). Не вышло — честный urllib."""
    global _cffi
    if _cffi is not None:
        return
    try:
        import subprocess
        subprocess.run([sys.executable, "-m", "pip", "install", "-q",
                        "curl_cffi"], timeout=240, check=False)
        from curl_cffi import requests as r
        _cffi = r
    except Exception:
        _cffi = None


def main():
    _ensure_cffi()
    out = {"updated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "season": SEASON,
           "leagues": {}, "errors": _errors}
    out["leagues"].update(fetch_fd())
    print("--- football-data готово, лиг:", len(out["leagues"]))
    out["leagues"].update(fetch_sofa())
    out["errors"] = _errors
    with open("xg_forms.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print("ИТОГО лиг:", len(out["leagues"]))


if __name__ == "__main__":
    main()
