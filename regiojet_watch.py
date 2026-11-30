#!/usr/bin/env python3
"""
RegioJet seat watcher: upozorni, ked sa uvolni jedno zo sledovanych sedadiel.

Pouzitie:
  python3 regiojet_watch.py --test            # posle testovaciu spravu do Discordu
  python3 regiojet_watch.py --discover        # vypise surovu odpoved API + prehlad vozne/sedadla
  python3 regiojet_watch.py                   # lokalne sledovanie v nekonecnej slucke (kazdych 90 s)
  python3 regiojet_watch.py --once            # jedna kontrola (stav v state.json)
  python3 regiojet_watch.py --loop 20400 300  # kontrola kazdych 300 s, spolu 20400 s (GitHub Actions)

Webhook sa cita z premennej prostredia DISCORD_WEBHOOK_URL.
"""
import os
import sys
import time
import json
import requests

# ---------- NASTAVENIA ----------
ROUTE_ID = 8915509987          # sectionId / routeId z odkazu
FROM_STATION = 372825000
TO_STATION = 1841058002
SEAT_CLASS = "C1"              # Relax
TARIFFS = ["REGULAR"]          # tak to posiela aj web (cena sa riesi inde)

WATCH_SEATS = {
    # vozen 4: len skutocne samostatne sedadla vlavo
    # (vynechane dvojice oproti sebe so stolom: 65/66 a 75/76)
    4: [45, 55, 56, 85, 86, 95],
    # vozen 5: len skutocne samostatne sedadla vlavo
    # (vynechane dvojice oproti sebe so stolom: 68/67 a 28/24)
    5: [94, 88, 84, 78, 74, 54, 47, 44, 38, 34, 18, 14, 8, 4],
}

# Discord webhook CITA SA Z PREMENNEJ PROSTREDIA (nikdy ho nevkladajte priamo do suboru, ak ho davate na GitHub).
# Lokalne: export DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..."
DISCORD_WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "")
# Volitelne: zmienka, aby prisiel push aj na mobil, napr. "<@123456789012345678>" (vase user ID)
DISCORD_MENTION = os.environ.get("DISCORD_MENTION") or "@everyone"
# Volitelne: ntfy.sh ako zaloha; nechajte prazdne, ak ho nechcete
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
BOOKING_URL = (
    "https://regiojet.sk/reservation/seating/there?routeId=8915509987"
    "&fromStationId=372825000&toStationId=1841058002"
    "&tariffs=CZECH_STUDENT_PASS_26&seatClassKey=C1"
)
INTERVAL_SECONDS = 90
STATE_FILE = os.environ.get("STATE_FILE", "state.json")
URL = "https://brn-ybus-pubapi.sa.cz/restapi/routes/freeSeats"
# --------------------------------

HEADERS = {
    "accept": "application/json, text/plain, */*",
    "accept-language": "sk-SK,sk;q=0.9,en;q=0.7",
    "content-type": "application/1.1.0+json",
    "origin": "https://regiojet.sk",
    "referer": "https://regiojet.sk/",
    "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/154.0.0.0 Safari/537.36",
    "x-application-origin": "WEB",
    "x-currency": "EUR",
    "x-lang": "sk",
}


def fetch():
    body = {
        "sections": [{
            "sectionId": ROUTE_ID,
            "fromStationId": FROM_STATION,
            "toStationId": TO_STATION,
        }],
        "seatPreference": {"seatClass": SEAT_CLASS, "tariffs": TARIFFS},
    }
    r = requests.post(URL, data=json.dumps(body), headers=HEADERS, timeout=20)
    if not r.ok:
        print(f"HTTP {r.status_code}: {r.text[:500]}")
        r.raise_for_status()
    return r.json()


def parse(data):
    """Vrati {cislo_vozna: set(volne_sedadla)} len pre triedu SEAT_CLASS.
    Struktura odpovede: [ {vehicles: [ {number, decks: [ {freeSeats: [ {index, seatClass, selectable} ]} ]} ]} ]"""
    out = {}
    for section in data:
        for v in section.get("vehicles", []):
            car = v.get("number")
            seats = out.setdefault(car, set())
            for deck in v.get("decks", []):
                for s in deck.get("freeSeats", []):
                    if s.get("seatClass", SEAT_CLASS) != SEAT_CLASS:
                        continue
                    if s.get("selectable") is False:
                        continue
                    if s.get("index") is not None:
                        seats.add(int(s["index"]))
    return out


def notify(title, msg):
    text = f"{DISCORD_MENTION} **{title}**\n{msg}".strip()
    if "uvolnil" in msg or "volne" in msg:
        text += f"\n{BOOKING_URL}"
    if DISCORD_WEBHOOK_URL:
        try:
            r = requests.post(
                DISCORD_WEBHOOK_URL,
                json={"content": text[:1900]},
                headers={"User-Agent": "regiojet-watcher/1.0"},
                timeout=15,
            )
            if not r.ok:
                print("Discord chyba:", r.status_code, r.text[:200])
        except Exception as e:
            print("Discord notifikacia zlyhala:", e)
    if NTFY_TOPIC:
        try:
            requests.post(
                f"https://ntfy.sh/{NTFY_TOPIC}",
                data=msg.encode("utf-8"),
                headers={"Title": title.encode("utf-8"), "Priority": "high", "Tags": "train"},
                timeout=15,
            )
        except Exception as e:
            print("ntfy notifikacia zlyhala:", e)
    if not DISCORD_WEBHOOK_URL and not NTFY_TOPIC:
        print("[Ziadny kanal na upozornenia nie je nastaveny]", title, msg)


def discover():
    data = fetch()
    print("=== SUROVA ODPOVED (skratena) ===")
    print(json.dumps(data, indent=2, ensure_ascii=False)[:5000])
    print("\n=== PREHLAD ===")
    parsed = parse(data)
    for car, free in sorted(parsed.items(), key=lambda x: str(x[0])):
        print(f"Vozen {car}: volne {sorted(free)}")
    if None in parsed:
        print("\nPOZOR: niektore sedadla nemaju priradene cislo vozna - povedzte mi, ako "
              "sa v odpovedi vozen oznacuje (pozrite surovu odpoved hore).")


def watch():
    wanted = {car: set(s) for car, s in WATCH_SEATS.items()}
    prev = None
    known_cars = None   # vozne videne od startu; novy vozen = cislo, ktore tu nebolo
    print("Sledujem", WATCH_SEATS)
    notify("RegioJet watcher bezi", f"Sledujem vozne {sorted(wanted)}")
    while True:
        try:
            current = parse(fetch())
            # --- upozornenie na novy vozen ---
            if current:  # prazdna odpoved by mohla byt chyba API, nepovazujeme ju za zmenu
                cars_now = set(current)
                if known_cars is None:
                    known_cars = cars_now
                    print("Vozne v spoji:", sorted(known_cars, key=str))
                else:
                    added = cars_now - known_cars
                    for car in sorted(added, key=str):
                        free = sorted(current[car])
                        msg = (f"Pridal sa novy vozen {car} (Relax). "
                               f"Volne sedadla: {free if free else 'ziadne'}")
                        print(msg)
                        notify("NOVY VOZEN v spoji!", msg + f"\n{BOOKING_URL}")
                    known_cars |= cars_now
            now_free = {car: current.get(car, set()) & seats for car, seats in wanted.items()}
            if prev is None:
                for car, seats in now_free.items():
                    if seats:
                        msg = f"Vozen {car}: uz teraz volne {sorted(seats)}"
                        print(msg)
                        notify("Volne sedadla uz teraz", msg)
            else:
                for car, seats in now_free.items():
                    new = seats - prev.get(car, set())
                    if new:
                        msg = f"Vozen {car}: uvolnilo sa sedadlo {sorted(new)}"
                        print(msg)
                        notify("Uvolnene miesto v Relaxe!", msg)
            prev = now_free
        except Exception as e:
            print("Chyba:", e)
        time.sleep(INTERVAL_SECONDS)


def check():
    """Jedna kontrola; stav sa uklada do STATE_FILE. Pri chybe API vyhodi vynimku."""
    wanted = {car: set(s) for car, s in WATCH_SEATS.items()}
    current = parse(fetch())
    if not current:
        print("Prazdna odpoved, stav sa nemeni.")
        return
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)
    except (FileNotFoundError, ValueError):
        state = None

    now_free = {str(car): sorted(current.get(car, set()) & seats) for car, seats in wanted.items()}
    cars_now = {str(c) for c in current}

    if state is None:
        notify("RegioJet watcher bezi", f"Sledujem vozne {sorted(wanted)}")
        for car, seats in now_free.items():
            if seats:
                notify("Volne sedadla uz teraz", f"Vozen {car}: uz teraz volne {seats}")
    else:
        for car in sorted(cars_now - set(state.get("known_cars", []))):
            free = sorted(current.get(int(car), current.get(car, set())))
            notify("NOVY VOZEN v spoji!",
                   f"Pridal sa novy vozen {car} (Relax). Volne sedadla: {free if free else 'ziadne'}\n{BOOKING_URL}")
        for car, seats in now_free.items():
            new = sorted(set(seats) - set(state.get("free", {}).get(car, [])))
            if new:
                notify("Uvolnene miesto v Relaxe!", f"Vozen {car}: uvolnilo sa sedadlo {new}")

    known = sorted(cars_now | set((state or {}).get("known_cars", [])))
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"known_cars": known, "free": now_free}, f, indent=1, sort_keys=True)
    print("OK", now_free)


def once():
    """Jedna kontrola a koniec (pre cron)."""
    try:
        check()
    except Exception as e:
        print("Chyba:", e)
        sys.exit(1)


def loop(duration, interval):
    """Opakuje kontrolu kazdych `interval` sekund, spolu najviac `duration` sekund.
    Pouziva sa na GitHub Actions (jeden beh = jedna dlha slucka)."""
    start = time.time()
    ok = 0
    while True:
        try:
            check()
            ok += 1
        except Exception as e:
            print("Chyba:", e)
        if time.time() - start + interval > duration:
            break
        time.sleep(interval)
    if ok == 0:
        sys.exit(1)


if __name__ == "__main__":
    if "--test" in sys.argv:
        notify("Test", "Testovacia sprava z regiojet_watch.py - upozornenia funguju.")
    elif "--discover" in sys.argv:
        discover()
    elif "--loop" in sys.argv:
        i = sys.argv.index("--loop")
        loop(int(sys.argv[i + 1]), int(sys.argv[i + 2]))
    elif "--once" in sys.argv:
        once()
    else:
        watch()
