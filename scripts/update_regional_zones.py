"""Rebuild site_commercial_zones.tsv from transcript site list (Region -> CommercialZone)."""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TRANSCRIPT = Path(
    r"C:\Users\dwx1408918\.cursor\projects\d-Projects-Commercial-zonal-Avail"
    r"\agent-transcripts\f963bbd7-df5d-4161-ba3e-0edd7bddc4ca"
    r"\f963bbd7-df5d-4161-ba3e-0edd7bddc4ca.jsonl"
)
OUT_TSV = ROOT / "data" / "site_commercial_zones.tsv"
OUT_REGIONS = ROOT / "data" / "site_regions.tsv"

# Tanzania admin Region -> single commercial regional (3 zones only).
COASTAL_REGIONAL = "Coastal regional"
SOUTH_REGIONAL = "South Regional"
NORTH_REGIONAL = "North regional"

REGION_TO_ZONE: dict[str, str] = {
    # Regional A [Coastal] — Unguja, Pemba, Dar
    "Dar es Salaam": COASTAL_REGIONAL,
    "Kusini Pemba": COASTAL_REGIONAL,
    "Kaskazini Pemba": COASTAL_REGIONAL,
    "Kaskazini Unguja": COASTAL_REGIONAL,
    "Kusini Unguja": COASTAL_REGIONAL,
    "Mjini Magharibi": COASTAL_REGIONAL,
    # Regional B [South]
    "Kigoma": SOUTH_REGIONAL,
    "Katavi": SOUTH_REGIONAL,
    "Rukwa": SOUTH_REGIONAL,
    "Songwe": SOUTH_REGIONAL,
    "Mbeya": SOUTH_REGIONAL,
    "Morogoro": SOUTH_REGIONAL,
    "Tabora": SOUTH_REGIONAL,
    "Njombe": SOUTH_REGIONAL,
    "Ruvuma": SOUTH_REGIONAL,
    "Mtwara": SOUTH_REGIONAL,
    "Lindi": SOUTH_REGIONAL,
    "Pwani": SOUTH_REGIONAL,
    # Regional C [North] — Bukoba/Kagera, Mwanza, Geita, ...
    "Kagera": NORTH_REGIONAL,
    "Mwanza": NORTH_REGIONAL,
    "Geita": NORTH_REGIONAL,
    "Shinyanga": NORTH_REGIONAL,
    "Simiyu": NORTH_REGIONAL,
    "Singida": NORTH_REGIONAL,
    "Dodoma": NORTH_REGIONAL,
    "Iringa": NORTH_REGIONAL,
    "Manyara": NORTH_REGIONAL,
    "Arusha": NORTH_REGIONAL,
    "Tanga": NORTH_REGIONAL,
    "Kilimanjaro": NORTH_REGIONAL,
    "Mara": NORTH_REGIONAL,
}

# KPI sites not in the master list (admin Region, commercial regional).
EXTRA_SITES: list[tuple[str, str, str]] = [
    ("LND371", "Lindi", SOUTH_REGIONAL),
    ("LND373", "Lindi", SOUTH_REGIONAL),
    ("SNG938", "Ruvuma", SOUTH_REGIONAL),
    ("TNG484", "Tanga", NORTH_REGIONAL),
]

ZONE_ORDER = [COASTAL_REGIONAL, SOUTH_REGIONAL, NORTH_REGIONAL]


def _message_text(obj: dict) -> str:
    msg = obj["message"]["content"]
    if isinstance(msg, list):
        return msg[0].get("text", "")
    return msg


def load_transcript_rows() -> list[tuple[str, str, str]]:
    if not TRANSCRIPT.exists():
        raise FileNotFoundError(f"Transcript not found: {TRANSCRIPT}")

    content = None
    for line in TRANSCRIPT.read_text(encoding="utf-8").splitlines():
        obj = json.loads(line)
        if obj.get("role") != "user":
            continue
        text = _message_text(obj)
        if "please update the CommercialZone" in text and "sites list with region" in text:
            content = text
            break

    if content is None:
        # Fallback: first message with full site list (has 6 columns incl. old zones)
        for line in TRANSCRIPT.read_text(encoding="utf-8").splitlines():
            obj = json.loads(line)
            if obj.get("role") != "user":
                continue
            text = _message_text(obj)
            if "New Site ID" in text and "ARU001" in text:
                content = text
                break

    if content is None:
        raise RuntimeError("Could not find site list in transcript.")

    rows: list[tuple[str, str, str]] = []
    unknown_regions: set[str] = set()

    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("New Site"):
            continue
        parts = line.split("\t")
        if len(parts) < 5 or not re.match(r"^[A-Z]{3}\d+", parts[0]):
            continue

        site_id = parts[0].strip().upper()
        region = parts[4].strip() if len(parts) == 5 else parts[5].strip()
        zone = REGION_TO_ZONE.get(region)
        if not zone:
            unknown_regions.add(region)
            continue
        rows.append((site_id, region, zone))

    if unknown_regions:
        raise RuntimeError(f"Unmapped regions: {sorted(unknown_regions)}")

    return rows


def write_outputs(rows: list[tuple[str, str, str]]) -> None:
    OUT_TSV.parent.mkdir(parents=True, exist_ok=True)

    with OUT_REGIONS.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write("SiteId\tRegion\tCommercialZone\n")
        for site_id, region, zone in rows:
            handle.write(f"{site_id}\t{region}\t{zone}\n")

    with OUT_TSV.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write("SiteId\tCommercialZone\n")
        for site_id, _, zone in rows:
            handle.write(f"{site_id}\t{zone}\n")


def main() -> None:
    rows = load_transcript_rows()
    known = {site_id for site_id, _, _ in rows}
    for site_id, region, zone in EXTRA_SITES:
        if site_id not in known:
            rows.append((site_id, region, zone))
    rows.sort(key=lambda item: item[0])
    write_outputs(rows)

    counts = Counter(zone for _, _, zone in rows)
    print(f"Wrote {len(rows)} sites to {OUT_TSV}")
    print(f"Wrote region map to {OUT_REGIONS}")
    print(f"Commercial zones ({len(counts)}):")
    for zone in ZONE_ORDER:
        if zone in counts:
            print(f"  {zone}: {counts[zone]}")
    missing = [z for z in counts if z not in ZONE_ORDER]
    if missing:
        print(f"WARNING: zones not in ZONE_ORDER: {missing}")
        sys.exit(1)


if __name__ == "__main__":
    main()
