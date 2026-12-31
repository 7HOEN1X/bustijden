"""Maakt de website Bustijden in de map site/. GitHub draait dit automatisch.

Bron: open OV-data van OVapi (alle vervoerders in Nederland, CC0).
"""
import csv
import difflib
import io
import json
import os
import shutil
import sys
import time
import unicodedata
import urllib.request
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta

# ---------- Pas dit aan ----------
# Alleen haltes in deze plaatsen komen op de website.
PLAATSEN = ["Rotterdam", "Schiedam", "Vlaardingen", "Capelle aan den IJssel",
            "Barendrecht", "Ridderkerk", "Spijkenisse"]
OOK_TRAM_EN_METRO = False
# ---------------------------------

URL = "https://gtfs.ovapi.nl/nl/gtfs-nl.zip"
ZIP = "gtfs-nl.zip"
SITE = "site"
WEEKDAGEN = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def plat(tekst):
    """Kleine letters zonder accenten en leestekens."""
    tekst = unicodedata.normalize("NFKD", tekst.lower())
    return " ".join("".join(c if c.isalnum() else " " for c in tekst
                            if not unicodedata.combining(c)).split())


def download():
    if os.path.exists(ZIP):
        print("gtfs-nl.zip staat er al, dat gebruik ik.")
        return
    for poging in range(1, 5):
        try:
            print(f"Dienstregeling downloaden (poging {poging})...", flush=True)
            vraag = urllib.request.Request(URL, headers={"User-Agent": "Bustijden/1.0 (hobbyproject)"})
            with urllib.request.urlopen(vraag, timeout=120) as bron, open(ZIP + ".deel", "wb") as doel:
                shutil.copyfileobj(bron, doel, 1 << 20)
            if not zipfile.is_zipfile(ZIP + ".deel"):
                raise OSError("het bestand is niet compleet")
            os.replace(ZIP + ".deel", ZIP)
            print(f"  Klaar: {os.path.getsize(ZIP) / 1e6:.0f} MB", flush=True)
            return
        except OSError as fout:
            print("  Mislukt:", fout, flush=True)
            time.sleep(30 * poging)
    sys.exit("FOUT: de dienstregeling kon niet worden gedownload. De oude website blijft staan.")


def lees(z, naam, velden):
    """Geeft per regel alleen de gevraagde kolommen; een kolom die ontbreekt is leeg."""
    with z.open(naam) as ruw:
        regels = csv.reader(io.TextIOWrapper(ruw, "utf-8-sig", newline=""))
        kop = [k.strip() for k in next(regels)]
        plek = [kop.index(v) if v in kop else -1 for v in velden]
        for r in regels:
            if r:
                yield [r[p] if 0 <= p < len(r) else "" for p in plek]


def is_gewenst(soort):
    soort = int(soort or -1)
    bus = soort == 3 or 700 <= soort < 800
    return bus or (OOK_TRAM_EN_METRO and (soort in (0, 1) or 400 <= soort < 700 or 900 <= soort < 1000))


def lees_haltes(z):
    gewenst = {plat(p): p for p in PLAATSEN}
    haltes, alle_plaatsen, gevonden = {}, set(), defaultdict(set)
    for sid, naam, soort, perron in lees(z, "stops.txt", ["stop_id", "stop_name", "location_type", "platform_code"]):
        plaats = plat(naam.split(",")[0]) if "," in naam else ""
        if plaats:
            alle_plaatsen.add(plaats)
        if soort in ("", "0") and plaats in gewenst:
            haltes[sid] = (naam, perron)
            gevonden[plaats].add(naam)
    for p, origineel in gewenst.items():
        print(f"  {origineel}: {len(gevonden[p])} haltes")
        if not gevonden[p]:
            lijkt = difflib.get_close_matches(p, alle_plaatsen, 5, .5)
            print("    LET OP, niet gevonden. Bedoel je misschien:", ", ".join(lijkt) or "geen idee")
    if not haltes:
        sys.exit("FOUT: geen haltes gevonden. Controleer PLAATSEN bovenaan maak_site.py.")
    return haltes


def lees_datums(z, diensten):
    """Per dienst de datums waarop die rijdt."""
    datums = defaultdict(set)
    bestanden = set(z.namelist())
    if "calendar.txt" in bestanden:
        for r in lees(z, "calendar.txt", ["service_id", "start_date", "end_date"] + WEEKDAGEN):
            if r[0] in diensten:
                dag, eind = (datetime.strptime(x, "%Y%m%d").date() for x in r[1:3])
                while dag <= eind:
                    if r[3 + dag.weekday()] == "1":
                        datums[r[0]].add(dag)
                    dag += timedelta(days=1)
    if "calendar_dates.txt" in bestanden:
        for dienst, d, wat in lees(z, "calendar_dates.txt", ["service_id", "date", "exception_type"]):
            if dienst in diensten:
                dag = datetime.strptime(d, "%Y%m%d").date()
                (datums[dienst].add if wat == "1" else datums[dienst].discard)(dag)
    return datums


def schrijf(pad, inhoud):
    with open(os.path.join(SITE, pad), "w", encoding="utf-8") as f:
        json.dump(inhoud, f, ensure_ascii=False, separators=(",", ":"))


def maak():
    z = zipfile.ZipFile(ZIP)
    print("Haltes zoeken...", flush=True)
    haltes = lees_haltes(z)

    print("Lijnen en ritten lezen...", flush=True)
    lijnen = {rid: kort or lang for rid, kort, lang, soort in
              lees(z, "routes.txt", ["route_id", "route_short_name", "route_long_name", "route_type"])
              if is_gewenst(soort)}
    ritten = {tid: (lijnen[rid], richting, dienst) for rid, dienst, tid, richting in
              lees(z, "trips.txt", ["route_id", "service_id", "trip_id", "trip_headsign"]) if rid in lijnen}

    print("Vertrektijden lezen. Dit duurt een paar minuten...", flush=True)
    laatste, kandidaten = {}, []
    velden = ["trip_id", "stop_sequence", "stop_id", "stop_headsign", "departure_time", "pickup_type"]
    for tid, volg, sid, bord, tijd, instap in lees(z, "stop_times.txt", velden):
        if tid not in ritten:
            continue
        volg = int(volg)
        if volg > laatste.get(tid, -1):
            laatste[tid] = volg
        if sid in haltes and instap != "1" and tijd:      # 1 = hier kun je niet instappen
            u, m, _ = tijd.split(":")
            kandidaten.append((tid, volg, sid, int(u) * 60 + int(m), bord))

    # per halte en dienst: de vertrekken (minuut, lijn, richting, perron)
    per_halte = defaultdict(lambda: defaultdict(set))
    for tid, volg, sid, minuut, bord in kandidaten:
        if volg != laatste[tid]:                          # eindhalte: de bus rijdt niet verder
            lijn, richting, dienst = ritten[tid]
            naam, perron = haltes[sid]
            per_halte[naam][dienst].add((minuut, lijn, bord or richting, perron))
    datums = lees_datums(z, {d for diensten in per_halte.values() for d in diensten})
    z.close()

    vandaag = date.today()
    rijdagen = {d for ds in datums.values() for d in ds if d >= vandaag}
    if not rijdagen:
        sys.exit("FOUT: geen vertrektijden gevonden. De oude website blijft staan.")
    tot = max(rijdagen)

    print("Website schrijven...", flush=True)
    shutil.rmtree(SITE, ignore_errors=True)
    os.makedirs(os.path.join(SITE, "data"))
    shutil.copy("index.html", SITE)
    index, gebruikt = [], set()
    for naam in sorted(per_halte):
        # Een gewone dag loopt van 0:00 tot 24:00. Ritten na middernacht staan in de
        # bron nog bij de dag ervoor (bijvoorbeeld 24:10), dus die schuiven we door.
        per_dag = defaultdict(set)
        for dienst, vertrekken in per_halte[naam].items():
            for dag in datums.get(dienst, ()):
                for minuut, *rest in vertrekken:
                    echte_dag = dag + timedelta(days=minuut // 1440)
                    if vandaag - timedelta(days=1) <= echte_dag <= tot:
                        per_dag[echte_dag].add((minuut % 1440, *rest))
        if not per_dag:
            continue
        basis = code = plat(naam).replace(" ", "-")
        n = 2
        while code in gebruikt:
            code, n = f"{basis}-{n}", n + 1
        gebruikt.add(code)

        soorten, roosters, dagen = {}, {}, {}
        for dag in sorted(per_dag):
            rooster = tuple(x for minuut, *soort in sorted(per_dag[dag])
                            for x in (minuut, soorten.setdefault(tuple(soort), len(soorten))))
            dagen[dag.isoformat()] = roosters.setdefault(rooster, len(roosters))
        schrijf(f"data/{code}.json", {"naam": naam, "soorten": list(soorten),
                                      "dagen": dagen, "roosters": list(roosters)})
        index.append([code, naam, plat(naam)])
    schrijf("data/haltes.json", {"gemaakt": vandaag.isoformat(), "tot": tot.isoformat(), "haltes": index})
    grootte = sum(os.path.getsize(os.path.join(m, f)) for m, _, fs in os.walk(SITE) for f in fs) / 1e6
    print(f"Klaar! {len(index)} haltes, tijden tot en met {tot}, website is {grootte:.1f} MB.")
    if grootte > 900:
        sys.exit("FOUT: de website is te groot voor GitHub Pages. Kies minder PLAATSEN.")


if __name__ == "__main__":
    download()
    maak()
