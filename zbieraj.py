"""
Zbieranie danych o jakości powietrza w Warszawie (uruchamiane automatycznie przez GitHub Actions).

1) Sensor.Community – bieżące pomiary (średnie 5-minutowe) wszystkich czujników w promieniu 15 km
   od centrum Warszawy: pył (SDS011, PMS…, SPS30) oraz temperatura/wilgotność/ciśnienie (BME280, DHT22, SHT3x…).
   Zapis: dane/sensor_community/RRRR-MM-DD/GGMM.csv (czas UTC; jeden plik na każde pobranie).
2) GIOŚ – godzinowe PM2.5 i PM10 ze stacji w Warszawie (API zwraca ostatnie ~3 doby).
   Zapis: dane/gios/RRRR-MM/pobranie_*.csv (dwa razy na dobę).

Tylko biblioteka standardowa Pythona – nic nie trzeba instalować.
"""
import csv
import json
import os
import time
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
SC_URL = "https://data.sensor.community/airrohr/v1/filter/area=52.2297,21.0122,15"
GIOS_URL = "https://api.gios.gov.pl/pjp-api/v1/rest/data/getData/{id}?size=500"
# stanowiska GIOŚ w Warszawie: (id stanowiska, stacja, wskaźnik)
GIOS_SENSORS = [
    (3585, "Al. Niepodległości", "PM2.5"), (18038, "ul. Tołstoja", "PM2.5"),
    (3731, "ul. Wokalna", "PM2.5"), (14688, "ul. Kondratowicza", "PM2.5"),
    (18201, "ul. Chrościckiego", "PM2.5"), (18198, "ul. Bajkowa", "PM2.5"),
    (32378, "ul. Grochowska", "PM2.5"), (32382, "Al. Solidarności", "PM2.5"),
]
SC_FIELDS = ["czas_utc", "sensor_id", "typ", "location_id", "lat", "lon", "wewnatrz",
             "P1_pm10", "P2_pm25", "P0_pm1", "temperatura", "wilgotnosc", "cisnienie"]
VALUE_MAP = {"P1": "P1_pm10", "P2": "P2_pm25", "P0": "P0_pm1", "temperature": "temperatura",
             "humidity": "wilgotnosc", "pressure": "cisnienie", "pressure_at_sealevel": None}


def get_json(url, tries=2):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "air-quality-thesis-collector"})
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            print(f"blad {url}: {e}", flush=True)
            time.sleep(3)
    return None


def merge_csv(path, fields, new_rows, key):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    rows = {}
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                rows[key(r)] = r
    before = len(rows)
    for r in new_rows:
        rows[key(r)] = {k: ("" if r.get(k) is None else str(r.get(k))) for k in fields}
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for k in sorted(rows):
            w.writerow(rows[k])
    return len(rows) - before


def collect_sensor_community():
    data = get_json(SC_URL)
    if not data:
        return 0
    by_day = {}
    for m in data:
        row = {"czas_utc": m["timestamp"], "sensor_id": m["sensor"]["id"],
               "typ": m["sensor"]["sensor_type"]["name"], "location_id": m["location"]["id"],
               "lat": m["location"]["latitude"], "lon": m["location"]["longitude"],
               "wewnatrz": m["location"].get("indoor", "")}
        for v in m.get("sensordatavalues", []):
            col = VALUE_MAP.get(v["value_type"])
            if col:
                row[col] = v["value"]
        by_day.setdefault(m["timestamp"][:10], []).append(row)
    # każde pobranie do osobnego, małego pliku (repozytorium nie rośnie przez nadpisywanie dużych plików);
    # duplikaty (ten sam sensor_id i czas_utc) usuwa się na etapie analizy
    stamp = datetime.now(timezone.utc).strftime("%H%M")
    added = 0
    for day, rows in by_day.items():
        added += merge_csv(os.path.join(ROOT, "dane", "sensor_community", day, f"{stamp}.csv"), SC_FIELDS, rows,
                           key=lambda r: (str(r["sensor_id"]), str(r["czas_utc"])))
    return added


def collect_gios():
    by_month = {}
    deadline = time.time() + 150  # maks. 2,5 min na GIOŚ
    for sid, station, ind in GIOS_SENSORS:
        if time.time() > deadline:
            print("GIOS: przekroczony czas, reszta stacji przy nastepnym pobraniu", flush=True)
            break
        j = get_json(GIOS_URL.format(id=sid))
        print(f"GIOS {sid}: {'ok' if j else 'brak'}", flush=True)
        if not j:
            continue
        lst = next((v for v in j.values() if isinstance(v, list)), [])
        for r in lst:
            val = r.get("Wartość")
            if val is None:
                continue
            d = r.get("Data", "")
            by_month.setdefault(d[:7], []).append(
                {"data_lokalna": d, "stanowisko": sid, "stacja": station, "wskaznik": ind, "wartosc": val})
        time.sleep(1)
    added = 0
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M")
    for month, rows in by_month.items():
        added += merge_csv(os.path.join(ROOT, "dane", "gios", month, f"pobranie_{stamp}.csv"),
                           ["data_lokalna", "stanowisko", "stacja", "wskaznik", "wartosc"], rows,
                           key=lambda r: (str(r["stanowisko"]), str(r["data_lokalna"])))
    return added


if __name__ == "__main__":
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    sc = collect_sensor_community()
    print(f"Sensor.Community: +{sc} wierszy", flush=True)
    t = datetime.now(timezone.utc)
    # GIOŚ udostępnia ostatnie ~3 doby, więc wystarczą 2 pobrania na dobę (raz przed i raz po 12:00 UTC);
    # znacznik w pliku stanu zapobiega wielokrotnemu pobieraniu w tej samej połówce doby
    bucket = t.strftime("%Y-%m-%d") + ("_rano" if t.hour < 12 else "_popoludnie")
    state = os.path.join(ROOT, "dane", "gios", "ostatnie_pobranie.txt")
    last = open(state, encoding="utf-8").read().strip() if os.path.exists(state) else ""
    gios = 0
    if last != bucket:
        gios = collect_gios()
        if gios >= 0:
            os.makedirs(os.path.dirname(state), exist_ok=True)
            open(state, "w", encoding="utf-8").write(bucket)
    print(f"{now} UTC: Sensor.Community +{sc} wierszy, GIOŚ +{gios} wierszy")
