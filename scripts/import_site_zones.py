"""
Import site commercial zone mapping from TSV/CSV into SQL INSERT batches or CSV for BULK INSERT.

Expected columns (header row required):
  New Site ID, SiteName, ward, district, Region, New Commercial zones

Usage:
  python import_site_zones.py data/site_commercial_zones.tsv --format insert > sql/05_LoadSiteCommercialZone.sql
  python import_site_zones.py data/site_commercial_zones.tsv --format csv  > data/site_commercial_zones_clean.csv
"""

import argparse
import csv
import sys
from pathlib import Path


def sql_escape(value: str) -> str:
    return value.replace("'", "''")


def normalize_row(row: dict) -> tuple[str, str, str, str, str, str] | None:
    keys = {k.strip().lower(): (v or "").strip() for k, v in row.items()}
    site_id = keys.get("new site id") or keys.get("siteid") or keys.get("site id")
    zone = keys.get("new commercial zones") or keys.get("commercialzone") or keys.get("commercial zone")
    if not site_id or not zone:
        return None
    return (
        site_id,
        keys.get("sitename", ""),
        keys.get("ward", ""),
        keys.get("district", ""),
        keys.get("region", ""),
        zone,
    )


def read_rows(path: Path) -> list[tuple[str, str, str, str, str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as f:
        sample = f.read(4096)
        f.seek(0)
        dialect = csv.Sniffer().sniff(sample, delimiters="\t,;")
        reader = csv.DictReader(f, dialect=dialect)
        rows = []
        for row in reader:
            normalized = normalize_row(row)
            if normalized:
                rows.append(normalized)
        return rows


def emit_inserts(rows: list[tuple[str, str, str, str, str, str]]) -> None:
    print("USE [ENM KPIS];")
    print("GO")
    print("TRUNCATE TABLE dbo.SiteCommercialZone;")
    print("GO")
    batch_size = 500
    for i in range(0, len(rows), batch_size):
        batch = rows[i : i + batch_size]
        print("INSERT INTO dbo.SiteCommercialZone (SiteId, SiteName, Ward, District, Region, CommercialZone)")
        print("VALUES")
        values = []
        for site_id, name, ward, district, region, zone in batch:
            values.append(
                f"  ('{sql_escape(site_id)}', N'{sql_escape(name)}', N'{sql_escape(ward)}', "
                f"N'{sql_escape(district)}', N'{sql_escape(region)}', N'{sql_escape(zone)}')"
            )
        print(",\n".join(values) + ";")
        print("GO")


def emit_csv(rows: list[tuple[str, str, str, str, str, str]]) -> None:
    writer = csv.writer(sys.stdout)
    writer.writerow(["SiteId", "SiteName", "Ward", "District", "Region", "CommercialZone"])
    writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("input_file", type=Path)
    parser.add_argument("--format", choices=["insert", "csv"], default="insert")
    args = parser.parse_args()

    rows = read_rows(args.input_file)
    if not rows:
        sys.exit("No rows parsed. Check file format and column headers.")

    if args.format == "insert":
        emit_inserts(rows)
    else:
        emit_csv(rows)


if __name__ == "__main__":
    main()
