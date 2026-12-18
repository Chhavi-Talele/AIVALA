"""Compile manually reviewed public Indian car-parts price observations.

The script does not access the network. Source values below were manually
transcribed from the linked public pages/catalogues; it combines them with the
existing local guide-range snapshot and keeps source, date, fitment, and price
basis attached to each observation.
"""

from __future__ import annotations

import csv
import re
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE_CSV = ROOT / ".tools" / "india_parts_catalog.csv"
OUTPUT_CSV = ROOT / ".tools" / "india_parts_research_dataset.csv"
OBSERVED = datetime.now(timezone.utc).isoformat(timespec="seconds")

FIELDS = [
    "make", "model", "year_from", "year_to", "variant", "part_name",
    "part_number", "brand", "gst_rate", "price_min_inr", "price_max_inr", "price_basis",
    "price_type", "source", "source_url", "source_date", "observed_at",
    "source_quality", "notes",
]


def record(make, model, part, low, high=None, *, year_from="", year_to="", variant="",
           part_number="", brand="", gst_rate="", basis="part MRP; tax basis not stated",
           kind="parts_only", source="", url="", source_date="", quality="medium", notes=""):
    return {
        "make": make, "model": model, "year_from": year_from, "year_to": year_to,
        "variant": variant, "part_name": part, "part_number": part_number, "brand": brand,
        "price_min_inr": int(low), "price_max_inr": int(high if high is not None else low),
        "gst_rate": gst_rate, "price_basis": basis, "price_type": kind, "source": source, "source_url": url,
        "source_date": source_date, "observed_at": OBSERVED, "source_quality": quality,
        "notes": notes,
    }


def curated_rows():
    rows = []

    # Hyundai genuine Creta parts: values explicitly dated 13 Dec 2026, tax included.
    creta = "https://cretaprice.in/creta-spare-parts-price-list-horn-battery-price/"
    source = "CretaPrice.in (Hyundai genuine MRP table)"
    date = "2026-12-13"
    basis = "genuine Hyundai part MRP; GST included; parts only"
    def c(part, low, high=None, **kw):
        custom_notes = kw.pop("notes", "")
        rows.append(record("Hyundai", "Creta", part, low, high, year_from="2024",
                           gst_rate="18", basis=basis, source=source, url=creta, source_date=date,
                           quality="medium-high",
                           notes="Model year 2024+; exact trim/side noted where available. " + custom_notes,
                           **kw))
    c("headlamp assembly left", 7592, variant="E, EX, EX(O)")
    c("headlamp assembly right", 7631, variant="E, EX, EX(O)")
    c("headlamp assembly each side", 21729, part_number="92101BV650", variant="S(O), SX, SX Premium, King, S(O) Knight, King Knight")
    c("headlamp assembly earlier part each side", 16959, variant="S(O), SX, SX Premium, King, S(O) Knight, King Knight", notes="Earlier part revision; confirm supersession and side before ordering.")
    c("front bumper cover upper", 2686, part_number="86511BV700")
    c("front bumper cover lower", 2686, 2716, part_number="86512BV700CA", variant="₹2,686 most trims; ₹2,716 King/King Knight")
    c("rear bumper cover", 2508, part_number="86610BV710CA")
    c("bonnet panel", 8581)
    c("front fender panel each side", 2059, 2414, variant="₹2,414 E/EX/EX(O); ₹2,059 other listed trims", part_number="66311BV000 on listed higher trims")
    c("windscreen front glass", 5546, 6741, variant="₹5,546 most listed trims; ₹6,741 King/King Knight")
    c("tail lamp outer left", 5377, 8914, variant="₹5,377 E/EX/EX(O); ₹8,914 other listed trims")
    c("tail lamp outer right", 5321, 9009, variant="₹5,321 E/EX/EX(O); ₹9,009 other listed trims")
    c("front brake pad kit", 2617, variant="E, EX, EX(O), S(O), SX, SX Premium, S(O) Knight")
    c("air filter", 352, 386, variant="₹352 petrol/turbo petrol; ₹386 diesel")
    c("cabin air filter", 477, 492, variant="₹492 petrol/turbo petrol; ₹477 diesel")

    # CarDekho XL6 model page. Third-party listing claims genuine prices; basis/date unspecified.
    xl6 = "https://www.cardekho.com/maruti/xl6/spare-parts-price"
    for part, price in [("front bumper", 3148), ("rear bumper", 3148),
                        ("headlight left or right", 23014), ("tail light left or right", 5728),
                        ("side view mirror", 6078), ("radiator", 8716),
                        ("disc brake front", 2063), ("front brake pads", 4192),
                        ("shock absorber set", 9286), ("air filter", 371),
                        ("fog lamp assembly", 3206), ("front door handle outer", 2240)]:
        rows.append(record("Maruti Suzuki", "XL6", part, price, basis="listed spare-part price; page calls parts genuine; tax/date basis not specified",
                           source="CarDekho XL6 parts price page", url=xl6, source_date="page observed 2026-12-17",
                           quality="medium", notes="Third-party listing; confirm VIN, trim, side, and current dealer MRP."))

    # CarDekho OEM-sourced accidental-repair survey; historical values from 2020.
    survey = "https://www.cardekho.com/news/general/kwid-vs-alto-vs-spresso-accidental-repair-cost-comparison-cardekho-spare-part-price-analysis-25870.htm"
    historical = "CarDekho OEM-sourced survey; tax included, excludes labour and paint"
    # Keep unique make/model keys (two Maruti rows are emitted explicitly).
    survey_entries = [
        ("Renault", "Kwid", {"front bumper": 1501, "front fender each": 1692, "bonnet": 4542, "headlamp each": 2493, "front windscreen": 3286}),
        ("Maruti Suzuki", "Alto", {"front bumper": 1195, "front fender each": 950, "bonnet": 1065, "headlamp each": 2170, "front windscreen": 2700}),
        ("Maruti Suzuki", "S-Presso", {"front bumper": 1500, "front fender each": 1580, "bonnet": 3300, "headlamp each": 2080, "front windscreen": 3610}),
    ]
    for make, model, prices in survey_entries:
        for part, price in prices.items():
            rows.append(record(make, model, part, price, basis=historical,
                               source="CarDekho Spare Parts Price Analysis", url=survey,
                               source_date="2020-07", quality="medium historical",
                               notes="Historical OEM survey; use for relative-cost cross-check only, not current quote."))

    # Uno Minda live catalog prices: aftermarket MRP, product-level model association.
    minda = "https://unomindakart.com/search?make=Skoda&page=28&segment=car"
    for model, part, mrp, pno in [
        ("Honda City", "headlight", 5597, "HL-57006M"),
        ("Hyundai i10", "headlight", 3090, "HL-5685M"),
        ("Mahindra Bolero", "headlight", 3670, "HL-57004M"),
        ("Maruti Suzuki Wagon R", "tail light", 881, "TL-6528MB"),
        ("Tata Indigo", "headlight", 3622, "HL-55007AW"),
        ("Volkswagen Polo", "headlight", 3699, "HL-5593"),
    ]:
        make, model_name = model.split(" ", 1)
        if make == "Maruti":
            make = "Maruti Suzuki"
            model_name = "Wagon R"
        rows.append(record(make, model_name, part, mrp, part_number=pno, brand="Uno Minda",
                           gst_rate="18", basis="aftermarket Uno Minda MRP; inclusive of GST; app pre-tax anchor uses 18%",
                           source="Uno Minda Kart live product listing", url=minda,
                           source_date="page observed 2026-12-17", quality="medium",
                           notes="Aftermarket, not OEM; verify generation, side, and exact fitment."))

    # Lumax's official current 4W aftermarket lighting list, effective 1 Nov 2025.
    # MRP includes taxes; HSN 85122010/85122020 lighting is listed at 18% GST.
    lumax = "https://www.lumaxworld.in/aftermarket/downloads/4W-price-list-as-on-date-nov-25.pdf"
    def l(make, model, part, price, pno, fitment="", hsn="85122010"):
        year_match = re.search(r"\b(20\d{2})\b", fitment)
        listed_year = year_match.group(1) if year_match else ""
        is_year_range = bool(re.search(r"20\d{2}\s*\+", fitment))
        rows.append(record(make, model, part, price, part_number=pno, brand="Lumax",
                           gst_rate="18", year_from=listed_year,
                           year_to="" if is_year_range else listed_year, variant=fitment,
                           basis=f"aftermarket Lumax MRP; inclusive of GST; HSN {hsn}; app pre-tax anchor uses 18%",
                           source="Lumax official 4W Price List (effective 2025-11-01)", url=lumax,
                           source_date="2025-11-01", quality="high for listed MRP",
                           notes="Aftermarket substitute, not OEM. Match generation, side, motor, and assembly/unit carefully."))
    for part, price, pno in [("headlamp assembly left", 1657, "028-HLA-L"),
                             ("headlamp assembly right", 1657, "028-HLA-R")]:
        l("Maruti Suzuki", "Alto", part, price, pno, "Older model")
    for part, price, pno in [
        ("headlamp assembly left", 1688, "128-HLA-NWML"),
        ("headlamp assembly right", 1688, "128-HLA-NWMR"),
        ("headlamp assembly left with motor", 2293, "128-HLA-NML"),
        ("headlamp assembly right with motor", 2293, "128-HLA-NMR"),
    ]:
        l("Maruti Suzuki", "Alto 800", part, price, pno, "Alto 800 T1")
    for part, price, pno, fitment in [
        ("headlamp unit left", 2190, "028-HLA-K-DWML", "Alto K10; without motor"),
        ("headlamp unit right", 2190, "028-HLA-K-DWMR", "Alto K10; without motor"),
        ("headlamp assembly left with motor", 2221, "028-HLA-K-DML", "Alto K10; with motor"),
        ("headlamp assembly right with motor", 2221, "028-HLA-K-DMR", "Alto K10; with motor"),
        ("headlamp assembly left with motor", 2159, "028-HLA-K10-NM-ML", "Alto K10 N/M"),
        ("headlamp assembly right with motor", 2159, "028-HLA-K10-NM-MR", "Alto K10 N/M"),
    ]:
        l("Maruti Suzuki", "Alto K10", part, price, pno, fitment)
    for part, price, pno in [
        ("headlamp assembly left with motor", 3465, "133-HLA-BLN-ML"),
        ("headlamp assembly right with motor", 3465, "133-HLA-BLN-MR"),
        ("headlamp unit left without motor", 3059, "133-HLU-BLN-WML"),
        ("headlamp unit right without motor", 3059, "133-HLU-BLN-WMR"),
        ("tail lamp LED half left", 2699, "133-RCA-LED-B-H-L"),
        ("tail lamp LED half right", 2699, "133-RCA-LED-B-H-R"),
        ("tail lamp LED full left", 2952, "133-RCA-LED-B-F-L"),
        ("tail lamp LED full right", 2952, "133-RCA-LED-B-F-R"),
    ]:
        l("Maruti Suzuki", "Baleno", part, price, pno, "Multiple generations; assembly style varies")
    for part, price, pno, fitment in [
        ("headlamp assembly left with motor", 2707, "039-HLA-ML", "Swift T1"),
        ("headlamp assembly right with motor", 2707, "039-HLA-MR", "Swift T1"),
        ("headlamp assembly left with motor", 2686, "131-HLA-ML", "Swift T2"),
        ("headlamp assembly right with motor", 2686, "131-HLA-MR", "Swift T2"),
        ("headlamp assembly left without motor", 2557, "039-HLA-D-WML", "Swift T1"),
        ("headlamp assembly right without motor", 2557, "039-HLA-D-WMR", "Swift T1"),
        ("headlamp unit left without motor", 2496, "131-HLA-WML-D", "Swift T2"),
        ("headlamp unit right without motor", 2496, "131-HLA-WMR-D", "Swift T2"),
        ("projector DRL headlamp assembly left with motor", 15199, "131-HLA-PJ-SWT24-L", "Swift 2024"),
        ("projector DRL headlamp assembly right with motor", 15199, "131-HLA-PJ-SWT24-R", "Swift 2024"),
    ]:
        l("Maruti Suzuki", "Swift", part, price, pno, fitment)
    for part, price, pno, fitment in [
        ("headlamp assembly left with motor", 2680, "132-HLA-ERTG-ML", "Ertiga, generation not stated"),
        ("headlamp assembly right with motor", 2680, "132-HLA-ERTG-MR", "Ertiga, generation not stated"),
        ("headlamp unit left without motor", 2652, "132-HLA-ERTG-WOML", "Ertiga, generation not stated"),
        ("headlamp unit right without motor", 2652, "132-HLA-ERTG-WOMR", "Ertiga, generation not stated"),
        ("projector headlamp unit left without motor", 5599, "132-HLU-PJ-ETG-WML", "Ertiga T2"),
        ("projector headlamp unit right without motor", 5599, "132-HLU-PJ-ETG-WMR", "Ertiga T2"),
        ("projector headlamp unit left with motor", 6349, "132-HLU-PJ-ERTG-ML", "Ertiga T2"),
        ("projector headlamp unit right with motor", 6349, "132-HLU-PJ-ERTG-MR", "Ertiga T2"),
    ]:
        l("Maruti Suzuki", "Ertiga", part, price, pno, fitment)
    for part, price, pno, fitment in [
        ("headlamp assembly left", 1609, "013-HLA-IL", "Indica V2"),
        ("headlamp assembly right", 1609, "013-HLA-IR", "Indica V2"),
        ("headlamp assembly left without motor", 1862, "013-HLA-NWML", "Indica XTA facelift"),
        ("headlamp assembly right without motor", 1862, "013-HLA-NWMR", "Indica XTA facelift"),
        ("headlamp unit left", 2954, "013-HLU-CSL", "Indigo CS"),
        ("headlamp unit right", 2954, "013-HLU-CSR", "Indigo CS"),
        ("headlamp assembly left with wire holder", 3324, "013-HLA-CSL", "Indigo CS"),
        ("headlamp assembly right with wire holder", 3324, "013-HLA-CSR", "Indigo CS"),
        ("tail lamp assembly left", 1352, "013-RCA-CSL", "Indigo CS"),
        ("tail lamp assembly right", 1352, "013-RCA-CSR", "Indigo CS"),
        ("tail lamp body-side left", 2788, "115-RCA-ALTZ-BSL", "Altroz"),
        ("tail lamp body-side right", 2788, "115-RCA-ALTZ-BSR", "Altroz"),
        ("tail lamp trunk-side left", 1403, "115-RCA-ALTZ-TSL", "Altroz"),
        ("tail lamp trunk-side right", 1403, "115-RCA-ALTZ-TSR", "Altroz"),
    ]:
        l("Tata", "Indigo CS" if "Indigo" in fitment else ("Altroz" if fitment == "Altroz" else "Indica"), part, price, pno, fitment)
    for part, price, pno, fitment in [
        ("headlamp assembly left with motor and bulbs", 6328, "048-HLA-ML", "Honda BR-V"),
        ("headlamp assembly right with motor and bulbs", 6328, "048-HLA-MR", "Honda BR-V"),
        ("headlamp assembly left with motor", 6378, "148-HLA-NML", "Honda City new model; generation not stated"),
        ("headlamp assembly right with motor", 6378, "148-HLA-NMR", "Honda City new model; generation not stated"),
        ("headlamp assembly left", 10499, "148-HLA-CT17-L", "Honda City 2017"),
        ("headlamp assembly right", 10499, "148-HLA-CT17-R", "Honda City 2017"),
        ("headlamp unit left", 3556, "148-HLU-AMZ-L", "Honda Amaze"),
        ("headlamp unit right", 3556, "148-HLU-AMZ-R", "Honda Amaze"),
        ("tail lamp unit left", 2297, "148-RCU-AMZ-T3-L", "Honda Amaze T3"),
        ("tail lamp unit right", 2297, "148-RCU-AMZ-T3-R", "Honda Amaze T3"),
        ("LED tail lamp assembly left", 4999, "148-TLA-LED-AMZ-L", "Honda Amaze T3"),
        ("LED tail lamp assembly right", 4999, "148-TLA-LED-AMZ-R", "Honda Amaze T3"),
    ]:
        model = "BR-V" if "BR-V" in fitment else ("City" if "City" in fitment else "Amaze")
        l("Honda", model, part, price, pno, fitment)
    for part, price, pno, fitment in [
        ("headlamp unit left without motor", 3794, "072-HLU-IN-T3-L", "Toyota Innova T3"),
        ("headlamp unit right without motor", 3794, "072-HLU-IN-T3-R", "Toyota Innova T3"),
        ("headlamp unit left with motor", 4568, "072-HLU-IN-T3-ML", "Toyota Innova T3"),
        ("headlamp unit right with motor", 4568, "072-HLU-IN-T3-MR", "Toyota Innova T3"),
        ("headlamp unit left without motor", 7074, "072-HLU-CRST-LH", "Toyota Innova Crysta"),
        ("headlamp unit right without motor", 7074, "072-HLU-CRST-RH", "Toyota Innova Crysta"),
        ("headlamp assembly left with motor", 7802, "072-HLA-CRST-M-LH", "Toyota Innova Crysta"),
        ("headlamp assembly right with motor", 7802, "072-HLA-CRST-M-RH", "Toyota Innova Crysta"),
    ]:
        l("Toyota", "Innova", part, price, pno, fitment)
    for part, price, pno, fitment, hsn in [
        ("fog lamp left", 1399, "081-FFL-CRTA-T1-L", "Creta Type 1", "85122020"),
        ("fog lamp right", 1399, "081-FFL-CRTA-T1-R", "Creta Type 1", "85122020"),
        ("LED DRL fog lamp with indicator left", 2599, "081-FFL-DRL-CRTA-L", "Creta Type 2", "85122020"),
        ("LED DRL fog lamp with indicator right", 2599, "081-FFL-DRL-CRTA-R", "Creta Type 2", "85122020"),
        ("front fog lamp set", 1992, "015-FFL-NXON-SET", "Tata Nexon", "85122020"),
        ("LED fog lamp Nexon 2023", 3570, "115-FFL-NXN-LED-23", "Tata Nexon 2023", "85122020"),
        ("LED DRL fog lamp set", 9400, "115-FFL-NXN-LED-ST", "Tata Nexon 2023", "85122020"),
    ]:
        l("Hyundai" if "Creta" in fitment else "Tata", "Creta" if "Creta" in fitment else "Nexon", part, price, pno, fitment, hsn)

    # Public Delhi-market magazine figures: keep separately labelled as market rates, not OEM MRP.
    market = "https://cdnc.heyzine.com/files/uploaded/v2/cf5939507e8af7c91ae2371af8e3368ca2460685.pdf"
    for model, part, price in [("Bolero", "steering rack", 11375), ("Bolero", "lower ball joint", 430),
                              ("Swift", "steering rack", 5050), ("Santro", "steering rack", 12150),
                              ("Maximo", "steering rack", 2275)]:
        make = "Mahindra" if model in {"Bolero", "Maximo"} else ("Maruti Suzuki" if model == "Swift" else "Hyundai")
        rows.append(record(make, model, part, price, basis="published Delhi market net rate; tax/inclusions unclear",
                           source="Parivahan Sampada annual spare-parts market report", url=market,
                           source_date="2025-04-03", quality="low-medium",
                           notes="Market guide explicitly disclaims guarantee of sale at these rates; cross-check only."))

    # Haritash A1-group city body-paint labour schedule; not a parts price and city group is not mapped here.
    labour = "https://haritashmobility.com/groupdocs/mobility/workshopcircular/20260722161809_8-Annexure%20%23%204%20Body%20%26%20Paint%20Labour%20Rates.pdf"
    for part, metallic, pearl in [("paint labour hood bonnet A1", 8400, 10100),
                                  ("paint labour front fender A1", 5550, 6700),
                                  ("paint labour front door A1", 7400, 8750),
                                  ("paint labour front bumper A1", 6400, 7650),
                                  ("paint labour rear bumper A1", 6400, 7600)]:
        rows.append(record("All makes", "All models", part, metallic, pearl,
                           basis="provider-specific paint labour rate; A1 group cities; tax basis not stated",
                           kind="labor_only", source="Haritash Mobility Body & Paint Labour Rates",
                           url=labour, source_date="2026-07-22", quality="high for listed provider",
                           notes="A1 city-group rates only; city membership is not established as Mumbai. Metallic low, pearl high."))

    return rows


def main():
    rows = []
    if SOURCE_CSV.exists():
        with SOURCE_CSV.open("r", encoding="utf-8-sig", newline="") as stream:
            for old in csv.DictReader(stream):
                rows.append({
                    "make": old.get("make", ""), "model": old.get("model", ""),
                    "year_from": old.get("year_from", ""), "year_to": old.get("year_to", ""),
                    "variant": old.get("variant", ""), "part_name": old.get("part_name", ""),
                    "part_number": old.get("part_number", ""), "brand": old.get("brand", ""),
                    "price_min_inr": old.get("price_min_inr") or old.get("price_inr", ""),
                    "price_max_inr": old.get("price_max_inr") or old.get("price_inr", ""),
                    "price_basis": "broad repair-guide range; parts/labour/tax treatment unclear",
                    "price_type": old.get("price_type", "guide range"),
                    "source": old.get("source", "AutoSpyders public repair guide"),
                    "source_url": old.get("source_url", ""),
                    "source_date": old.get("observed_at", ""), "observed_at": old.get("observed_at", ""),
                    "source_quality": "low; unverified guide range",
                    "notes": "Use only as a rough sanity range. Site pages showed some mismatched vehicle specifications; do not treat as verified parts MRP.",
                })
    rows.extend(curated_rows())
    OUTPUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT_CSV.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    print(f"Wrote {len(rows)} observations ({len(rows) - 94} manually transcribed additions) to {OUTPUT_CSV}")


if __name__ == "__main__":
    main()
