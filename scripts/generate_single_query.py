"""Generate one self-contained commercial zone availability pivot SQL."""

import json
import re
from pathlib import Path

TRANSCRIPT = Path(
    r"C:\Users\dwx1408918\.cursor\projects\d-Projects-Commercial-zonal-Avail"
    r"\agent-transcripts\f963bbd7-df5d-4161-ba3e-0edd7bddc4ca"
    r"\f963bbd7-df5d-4161-ba3e-0edd7bddc4ca.jsonl"
)
OUT_SQL = Path(r"d:\Projects\Commercial zonal Avail\sql\CommercialZoneAvailabilityPivot.sql")
OUT_TSV = Path(r"d:\Projects\Commercial zonal Avail\data\site_commercial_zones.tsv")
OUT_REGIONS = Path(r"d:\Projects\Commercial zonal Avail\data\site_regions.tsv")


def sql_escape(value: str) -> str:
    return value.replace("'", "''")


def load_site_rows() -> list[tuple[str, str]]:
    for path in (OUT_TSV, OUT_REGIONS):
        if not path.exists():
            continue
        rows: list[tuple[str, str]] = []
        with path.open(encoding="utf-8") as f:
            header = next(f, None)
            if not header:
                continue
            cols = [c.strip().lower() for c in header.rstrip("\n").split("\t")]
            site_idx = next(
                (i for i, c in enumerate(cols) if c in {"siteid", "new site id", "site id"}),
                0,
            )
            zone_idx = next(
                (
                    i
                    for i, c in enumerate(cols)
                    if c in {"commercialzone", "new commercial zones", "commercial zone"}
                ),
                2 if "region" in cols else 1,
            )
            for line in f:
                parts = line.rstrip("\n").split("\t")
                if len(parts) <= max(site_idx, zone_idx):
                    continue
                site = parts[site_idx].strip()
                zone = parts[zone_idx].strip()
                if site and zone:
                    rows.append((site, zone))
        if rows:
            return rows

    raise SystemExit(
        "No site rows found. Run scripts/update_regional_zones.py first."
    )


def build_zone_inserts(rows: list[tuple[str, str]], batch_size: int = 1000) -> str:
    values = [
        f"('{sql_escape(site)}', N'{sql_escape(zone)}')" for site, zone in rows
    ]
    statements: list[str] = []
    for i in range(0, len(values), batch_size):
        batch = values[i : i + batch_size]
        statements.append(
            "INSERT INTO #SiteZoneMap (SiteId, CommercialZone) VALUES\n    "
            + ",\n    ".join(batch)
            + ";"
        )
    return "\n\n".join(statements)


def main() -> None:
    rows = load_site_rows()
    if not rows:
        raise SystemExit("No site rows parsed.")

    OUT_TSV.parent.mkdir(parents=True, exist_ok=True)
    with OUT_TSV.open("w", encoding="utf-8") as f:
        f.write("SiteId\tCommercialZone\n")
        for site, zone in rows:
            f.write(f"{site}\t{zone}\n")

    zone_inserts = build_zone_inserts(rows)

    sql = f"""-- Commercial zone availability (weighted), dynamic pivot by date
-- Database: [ENM KPIS].[dbo].[AVAIL_PER_SITE]
-- Edit @whereDates only.

DECLARE @cols       NVARCHAR(MAX);
DECLARE @query      NVARCHAR(MAX);
DECLARE @whereDates NVARCHAR(MAX) = '''2026-06-08'',''2026-06-09'',''2026-06-10''';

SELECT @cols = STRING_AGG(QUOTENAME(CONVERT(VARCHAR(10), d.DATE_ID, 120)), ',')
               WITHIN GROUP (ORDER BY CONVERT(VARCHAR(10), d.DATE_ID, 120))
FROM (
    SELECT DISTINCT CONVERT(VARCHAR(10), LEFT(a.[DATE_ID], 10), 120) AS DATE_ID
    FROM [ENM KPIS].[dbo].[AVAIL_PER_SITE] AS a
    WHERE LEFT(a.[DATE_ID], 10) IN (
        SELECT LTRIM(RTRIM(value))
        FROM STRING_SPLIT(REPLACE(@whereDates, '''', ''), ',')
    )
) AS d;

IF @cols IS NULL OR LEN(@cols) = 0
BEGIN
    RAISERROR('No data found for the selected dates in AVAIL_PER_SITE.', 16, 1);
    RETURN;
END;

IF OBJECT_ID('tempdb..#SiteZoneMap') IS NOT NULL
    DROP TABLE #SiteZoneMap;

CREATE TABLE #SiteZoneMap (
    SiteId          VARCHAR(20)  NOT NULL PRIMARY KEY,
    CommercialZone  NVARCHAR(50) NOT NULL
);

{zone_inserts}

SET @query = N'
WITH SiteDaily AS (
    SELECT
        CONVERT(VARCHAR(10), LEFT(a.[DATE_ID], 10), 120) AS [Date],
        z.CommercialZone,
        CAST(
            ISNULL(a.TDWNACC, 0)
            + ISNULL(a.pmCellDowntimeAuto, 0)
            + ISNULL(a.pmcelldowntimeAuto_4G, 0)
            + ISNULL(a.pmcelldowntimeAuto_5G, 0)
        AS FLOAT) AS DowntimeSec,
        CAST(
            ISNULL(a.TDWNSCAN, 0)
            + 86400.0 * (
                  ISNULL(a.Eucells, 0)
                + ISNULL(a.NOOFUTRANCELL, 0)
                + ISNULL(a.NOOFNRCELLDU, 0)
              )
        AS FLOAT) AS ScanSec
    FROM [ENM KPIS].[dbo].[AVAIL_PER_SITE] AS a
    INNER JOIN #SiteZoneMap AS z ON z.SiteId = a.rbs
    WHERE LEFT(a.[DATE_ID], 10) IN (' + @whereDates + N')
),
ZoneDaily AS (
    SELECT
        [Date],
        CommercialZone,
        CASE
            WHEN SUM(ScanSec) = 0 THEN NULL
            ELSE 100.0 * (1.0 - SUM(DowntimeSec) / NULLIF(SUM(ScanSec), 0))
        END AS Availability
    FROM SiteDaily
    GROUP BY [Date], CommercialZone
)
SELECT CommercialZone, ' + @cols + N'
FROM ZoneDaily
PIVOT (
    MAX(Availability)
    FOR [Date] IN (' + @cols + N')
) AS p
ORDER BY CommercialZone;
';

EXEC sp_executesql @query;

DROP TABLE #SiteZoneMap;
"""

    OUT_SQL.parent.mkdir(parents=True, exist_ok=True)
    OUT_SQL.write_text(sql, encoding="utf-8")
    print(f"Sites: {len(rows)}")
    print(f"Zones: {sorted({z for _, z in rows})}")
    print(f"Wrote: {OUT_SQL} ({OUT_SQL.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
