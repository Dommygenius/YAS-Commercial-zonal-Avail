"""
Commercial Zone Availability Report

Joins site KPIs (AVAIL_PER_SITE) with the commercial zone site map, calculates
weighted availability per zone, and writes rows into the template sheet RAW DATA.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pyodbc
from openpyxl import load_workbook

E_PROJECT_DIR = Path(r"E:\Projects Running\Commercial zonal Avail")
BASE_DIR = E_PROJECT_DIR if E_PROJECT_DIR.exists() else Path(__file__).resolve().parent

DEFAULT_TEMPLATE = BASE_DIR / "New Commercial zones availability.xlsx"
DEFAULT_OUTPUT_DIR = BASE_DIR / "Reports"
DEFAULT_ZONE_MAP = BASE_DIR / "data" / "site_commercial_zones.tsv"
FALLBACK_ZONE_MAP = Path(__file__).resolve().parent / "data" / "site_commercial_zones.tsv"
TEMPLATE_SHEET = "RAW DATA"

# RAW DATA sheet columns (row 1)
RAW_DATA_COLUMNS = [
    "Date",
    "CommercialZone",
    "Availability",
]

# Three commercial regionals (admin regions roll up into these).
ZONE_ORDER = [
    "Coastal regional",  # Regional A: Unguja, Pemba, Dar
    "South Regional",    # Regional B
    "North regional",    # Regional C
]

SQL_CONN = os.environ.get(
    "SQL_CONN",
    (
        "DRIVER={ODBC Driver 17 for SQL Server};"
        f"SERVER={os.environ.get('SQL_SERVER', 'TIGO')};"
        "DATABASE=ENM KPIS;"
        f"UID={os.environ.get('SQL_UID', 'pmuser')};"
        f"PWD={os.environ.get('SQL_PWD', 'Pmuser@123')};"
    ),
)


def get_connection() -> pyodbc.Connection:
    return pyodbc.connect(SQL_CONN)


def read_sql_df(
    conn: pyodbc.Connection,
    query: str,
    params: list | tuple | None = None,
) -> pd.DataFrame:
    cursor = conn.cursor()
    cursor.execute(query, params or [])
    columns = [col[0] for col in cursor.description]
    rows = cursor.fetchall()
    return pd.DataFrame.from_records(rows, columns=columns)


def resolve_zone_map_path(zone_map_path: Path | None = None) -> Path:
    if zone_map_path is not None:
        if not zone_map_path.exists():
            raise FileNotFoundError(f"Zone map not found: {zone_map_path}")
        return zone_map_path

    for candidate in (DEFAULT_ZONE_MAP, FALLBACK_ZONE_MAP):
        if candidate.exists():
            return candidate

    raise FileNotFoundError(
        "Zone map not found. Expected data/site_commercial_zones.tsv under the project folder."
    )


def _zone_map_source_paths(zone_map_path: Path | None = None) -> list[Path]:
    if zone_map_path is not None:
        return [zone_map_path]

    seen: set[Path] = set()
    paths: list[Path] = []
    for candidate in (DEFAULT_ZONE_MAP, FALLBACK_ZONE_MAP):
        resolved = candidate.resolve()
        if candidate.exists() and resolved not in seen:
            paths.append(candidate)
            seen.add(resolved)
    return paths


def _read_zone_map_file(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, sep="\t", dtype=str)
    df.columns = [col.strip() for col in df.columns]

    site_col = next(
        (c for c in df.columns if c.lower() in {"siteid", "new site id", "site id"}),
        df.columns[0],
    )
    zone_col = next(
        (
            c
            for c in df.columns
            if c.lower() in {"commercialzone", "new commercial zones", "commercial zone"}
        ),
        df.columns[-1],
    )

    mapping = df[[site_col, zone_col]].copy()
    mapping.columns = ["SiteId", "CommercialZone"]
    mapping["SiteId"] = mapping["SiteId"].astype(str).str.strip().str.upper()
    mapping["CommercialZone"] = mapping["CommercialZone"].astype(str).str.strip()
    mapping = mapping.dropna(subset=["SiteId", "CommercialZone"])
    mapping = mapping[mapping["SiteId"].ne("") & mapping["CommercialZone"].ne("")]
    return mapping.drop_duplicates(subset=["SiteId"])


def load_zone_map(zone_map_path: Path | None = None) -> pd.DataFrame:
    paths = _zone_map_source_paths(zone_map_path)
    if not paths:
        raise FileNotFoundError(
            "Zone map not found. Expected data/site_commercial_zones.tsv under the project folder."
        )

    frames = [_read_zone_map_file(path) for path in paths]
    return (
        pd.concat(frames, ignore_index=True)
        .drop_duplicates(subset=["SiteId"], keep="first")
        .reset_index(drop=True)
    )


def fetch_site_kpis(conn: pyodbc.Connection, report_dates: list[str]) -> pd.DataFrame:
    placeholders = ",".join("?" for _ in report_dates)
    query = f"""
    SELECT
        CONVERT(VARCHAR(10), LEFT([DATE_ID], 10), 120) AS [Date],
        [rbs],
        CAST(
            ISNULL(TDWNACC, 0)
            + ISNULL(pmCellDowntimeAuto, 0)
            + ISNULL(pmcelldowntimeAuto_4G, 0)
            + ISNULL(pmcelldowntimeAuto_5G, 0)
        AS FLOAT) AS DowntimeSec,
        CAST(
            ISNULL(TDWNSCAN, 0)
            + 86400.0 * (
                  ISNULL(Eucells, 0)
                + ISNULL(NOOFUTRANCELL, 0)
                + ISNULL(NOOFNRCELLDU, 0)
              )
        AS FLOAT) AS ScanSec
    FROM [ENM KPIS].[dbo].[AVAIL_PER_SITE]
    WHERE LEFT([DATE_ID], 10) IN ({placeholders})
    """
    return read_sql_df(conn, query, report_dates)


def _site_alpha_numeric(site_id: str) -> tuple[str, int | None]:
    match = re.fullmatch(r"([A-Z]+)(\d+)", site_id)
    if match:
        return match.group(1), int(match.group(2))
    return site_id, None


def _zone_majority(zones: pd.Series) -> str | None:
    if zones.empty:
        return None
    return zones.mode().iloc[0]


def _infer_zone_by_numeric_neighbor(site_id: str, zone_map: pd.DataFrame) -> str | None:
    """Match new sites to the zone of the closest existing site with the same alpha prefix."""
    alpha, target_num = _site_alpha_numeric(site_id)
    if target_num is None:
        return None

    pattern = re.compile(rf"^{re.escape(alpha)}(\d+)$")
    neighbors: list[tuple[int, str]] = []
    for mapped_site, zone in zip(zone_map["SiteId"], zone_map["CommercialZone"]):
        match = pattern.fullmatch(mapped_site)
        if match:
            neighbors.append((abs(int(match.group(1)) - target_num), zone))

    if not neighbors:
        return None

    min_distance = min(distance for distance, _ in neighbors)
    closest_zones = [zone for distance, zone in neighbors if distance == min_distance]
    return _zone_majority(pd.Series(closest_zones))


def _infer_zone_by_alpha_prefix(site_id: str, zone_map: pd.DataFrame) -> str | None:
    alpha, _ = _site_alpha_numeric(site_id)
    zones = zone_map[zone_map["SiteId"].str.startswith(alpha)]["CommercialZone"]
    if not zones.empty:
        return _zone_majority(zones)

    # Last resort: dominant zone for the first three characters.
    zones = zone_map[zone_map["SiteId"].str[:3] == site_id[:3]]["CommercialZone"]
    return _zone_majority(zones)


def infer_zone_for_site(site_id: str, zone_map: pd.DataFrame) -> str | None:
    site_id = site_id.strip().upper()
    if not site_id or site_id == "NAN":
        return None

    return _infer_zone_by_numeric_neighbor(site_id, zone_map) or _infer_zone_by_alpha_prefix(
        site_id, zone_map
    )


def extend_zone_map(
    site_kpis: pd.DataFrame,
    zone_map: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Infer zones for KPI sites missing from the map; return full map and new rows."""
    extended = zone_map.copy()
    known = set(extended["SiteId"])
    extra_rows: list[dict[str, str]] = []

    for site in site_kpis["rbs"].astype(str).str.strip().str.upper().unique():
        if not site or site == "NAN" or site in known:
            continue
        zone = infer_zone_for_site(site, extended)
        if zone:
            extra_rows.append({"SiteId": site, "CommercialZone": zone})
            known.add(site)

    new_mappings = pd.DataFrame(extra_rows)
    if new_mappings.empty:
        return extended, new_mappings

    extended = (
        pd.concat([extended, new_mappings], ignore_index=True)
        .drop_duplicates(subset=["SiteId"], keep="first")
        .reset_index(drop=True)
    )
    return extended, new_mappings


def persist_new_zone_mappings(path: Path, new_mappings: pd.DataFrame) -> int:
    if new_mappings.empty:
        return 0

    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        existing = set(_read_zone_map_file(path)["SiteId"])
    else:
        existing = set()
        path.write_text("SiteId\tCommercialZone\n", encoding="utf-8")

    to_add = new_mappings[~new_mappings["SiteId"].isin(existing)]
    if to_add.empty:
        return 0

    with path.open("a", encoding="utf-8") as handle:
        for _, row in to_add.iterrows():
            handle.write(f"{row['SiteId']}\t{row['CommercialZone']}\n")
    return len(to_add)


def _zone_availability(downtime_sec: float, scan_sec: float) -> float | None:
    if scan_sec == 0:
        return None
    return round(100.0 * (1.0 - downtime_sec / scan_sec), 3)


def build_zone_report(
    site_kpis: pd.DataFrame,
    zone_map: pd.DataFrame,
) -> pd.DataFrame:
    kpis = site_kpis.copy()
    kpis["rbs"] = kpis["rbs"].astype(str).str.strip().str.upper()

    merged = kpis.merge(zone_map, how="inner", left_on="rbs", right_on="SiteId")
    grouped = (
        merged.groupby(["Date", "CommercialZone"], as_index=False)
        .agg(DowntimeSec=("DowntimeSec", "sum"), ScanSec=("ScanSec", "sum"))
    )
    grouped["Availability"] = grouped.apply(
        lambda row: _zone_availability(row["DowntimeSec"], row["ScanSec"]),
        axis=1,
    )

    zone_rank = {zone: idx for idx, zone in enumerate(ZONE_ORDER)}
    grouped["_zone_rank"] = grouped["CommercialZone"].map(zone_rank).fillna(999)

    return (
        grouped.sort_values(["Date", "_zone_rank", "CommercialZone"])[
            ["Date", "CommercialZone", "Availability"]
        ]
        .reset_index(drop=True)
    )


def _cell_value(field: str, value: object) -> object:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if field == "Availability":
        return round(float(value), 3)
    return value


def write_raw_data_to_template(
    raw_report: pd.DataFrame,
    template_path: Path,
    sheet_name: str = TEMPLATE_SHEET,
) -> Path:
    if not template_path.exists():
        raise FileNotFoundError(f"Template not found: {template_path}")

    wb = load_workbook(template_path)
    if sheet_name not in wb.sheetnames:
        raise ValueError(
            f"Sheet '{sheet_name}' not found in template. Available: {', '.join(wb.sheetnames)}"
        )

    ws = wb[sheet_name]

    # Keep row 1 (template headers); paste values only from A2 downward.
    if ws.max_row > 1:
        ws.delete_rows(2, ws.max_row - 1)

    avail_col = RAW_DATA_COLUMNS.index("Availability") + 1
    for row_idx, row in enumerate(raw_report.itertuples(index=False, name=None), start=2):
        for col_idx, field in enumerate(RAW_DATA_COLUMNS, start=1):
            cell = ws.cell(row_idx, col_idx, _cell_value(field, row[col_idx - 1]))
            if col_idx == avail_col:
                cell.number_format = "0.000"

    wb.save(template_path)
    return template_path


def run_report(
    report_dates: list[date] | None = None,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    template_path: Path = DEFAULT_TEMPLATE,
    template_sheet: str = TEMPLATE_SHEET,
    zone_map_path: Path | None = None,
) -> Path:
    if report_dates is None:
        report_dates = [date.today() - timedelta(days=1)]

    date_strings = [d.isoformat() for d in report_dates]
    timestamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"{template_path.stem}_{timestamp}.xlsx"

    zone_map_file = resolve_zone_map_path(zone_map_path)
    zone_map = load_zone_map(zone_map_path)

    with get_connection() as conn:
        site_kpis = fetch_site_kpis(conn, date_strings)

    if site_kpis.empty:
        raise RuntimeError(
            f"No availability data returned for date(s): {', '.join(date_strings)}"
        )

    zone_map, new_mappings = extend_zone_map(site_kpis, zone_map)
    persist_new_zone_mappings(zone_map_file, new_mappings)
    raw_report = build_zone_report(site_kpis, zone_map)

    shutil.copy2(template_path, output_path)
    report_path = write_raw_data_to_template(
        raw_report,
        output_path,
        sheet_name=template_sheet,
    )

    print(f"Report date(s): {', '.join(date_strings)}")
    print(f"Rows written to RAW DATA: {len(raw_report)}")
    print(f"Commercial zones: {raw_report['CommercialZone'].nunique()}")
    print(f"Saved: {report_path}")

    return report_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate commercial zone availability report (default: yesterday)."
    )
    parser.add_argument(
        "--date",
        help="Single report date (YYYY-MM-DD). Default: yesterday.",
    )
    parser.add_argument(
        "--dates",
        help="Comma-separated report dates (YYYY-MM-DD). Overrides --date.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"Directory for generated reports (default: {DEFAULT_OUTPUT_DIR}).",
    )
    parser.add_argument(
        "--template",
        type=Path,
        default=DEFAULT_TEMPLATE,
        help=f"Excel template workbook to update (default: {DEFAULT_TEMPLATE}).",
    )
    parser.add_argument(
        "--template-sheet",
        default=TEMPLATE_SHEET,
        help="Sheet name in the template to paste zone data (default: RAW DATA).",
    )
    parser.add_argument(
        "--zone-map",
        type=Path,
        default=None,
        help="Optional path to site_commercial_zones.tsv.",
    )
    return parser.parse_args()


def _parse_report_dates(args: argparse.Namespace) -> list[date]:
    if args.dates:
        return [date.fromisoformat(part.strip()) for part in args.dates.split(",") if part.strip()]
    if args.date:
        return [date.fromisoformat(args.date)]
    return [date.today() - timedelta(days=1)]


if __name__ == "__main__":
    cli_args = parse_args()
    run_report(
        report_dates=_parse_report_dates(cli_args),
        output_dir=cli_args.output_dir,
        template_path=cli_args.template,
        template_sheet=cli_args.template_sheet,
        zone_map_path=cli_args.zone_map,
    )
