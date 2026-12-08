"""Gauges from the river-gauges DuckDB, shared by the figure and table scripts.

Reads:  <GAUGE_DUCKDB>                                     tables locations, providers
        <GAUGE_DATA_DIR>/country_shapefile/WB_GAD_ADM0.shp   (only for assign_countries)

GAUGE_DUCKDB defaults to ../geoglows-historical-eval/river-gauges-rebuilt-through-2026-10-23.duckdb.
GAUGE_DATA_DIR defaults to the repo's gauge_tables/ folder.

A gauge is one row of the locations table. Rows the database marks as duplicates
(river_status = 'duplicate') are left out: they have no series and point to the gauge that is kept.
River IDs (final_river_id) are GEOGLOWS v3 river IDs.
"""
import os
from pathlib import Path

import duckdb
import geopandas as gpd
import pandas as pd

REPO_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("GAUGE_DATA_DIR", REPO_DIR / "gauge_tables"))
DUCKDB_PATH = Path(os.environ.get(
    "GAUGE_DUCKDB",
    REPO_DIR.parent / "geoglows-historical-eval" / "river-gauges-rebuilt-through-2026-10-23.duckdb",
))
COUNTRY_SHAPEFILE = DATA_DIR / "country_shapefile" / "WB_GAD_ADM0.shp"


def _query(sql):
    with duckdb.connect(str(DUCKDB_PATH), read_only=True) as con:
        return con.execute(sql).df()


def load_gauges():
    """One row per gauge (duplicates left out), with what it measures.

    Columns: gid, gauge_id, provider, provider_country, metadata_country, latitude, longitude,
    discharge, water_level (True if the gauge has any values of that kind), river_id, river_status.
    provider_country is the provider's ISO3 code ('MULTI' for GRDC); metadata_country is the
    station's ISO2 code from its metadata, where the provider gives one.
    """
    gauges = _query("""
        select l.gid, l.gauge_id, p.provider, p.country as provider_country,
               json_extract_string(l.metadata, '$.country') as metadata_country,
               l.latitude, l.longitude,
               coalesce(l.n_discharge, 0) > 0 as discharge,
               coalesce(l.n_water_level, 0) > 0 as water_level,
               l.final_river_id as river_id, l.river_status
        from locations l join providers p using (provider_id)
        where l.river_status <> 'duplicate'
        order by l.gid
    """)
    print(f"Gauges in {DUCKDB_PATH.name}: {len(gauges):,} (duplicates left out)")
    return gauges


def load_gauged_rivers():
    """GEOGLOWS v3 river IDs with at least one gauge whose river match is final (river_status = 'assigned')."""
    rivers = _query("""
        select final_river_id as river_id, count(*) as gauges
        from locations
        where river_status = 'assigned' and final_river_id is not null
        group by 1
    """)
    print(f"Gauges assigned to a v3 river: {rivers['gauges'].sum():,} on {len(rivers):,} rivers")
    return rivers['river_id'].astype('int64').to_numpy()


def load_countries():
    """The World Bank country shapefile, as read by the scripts."""
    return gpd.read_file(COUNTRY_SHAPEFILE)


def assign_countries(gauges, countries):
    """Add an ISO_A3 column: the country polygon each gauge falls in.

    Gauges with no coordinates, or outside every polygon (e.g. on a coastline), fall back to
    the provider's country, or for GRDC (provider country 'MULTI') to the station's own
    country code from its metadata.
    """
    gauges = gauges.copy()
    located = gauges.dropna(subset=['latitude', 'longitude'])
    points = gpd.GeoDataFrame(located[[]], crs="EPSG:4326",
                              geometry=gpd.points_from_xy(located['longitude'], located['latitude']))
    joined = gpd.sjoin(points, countries[['ISO_A3', 'geometry']].to_crs("EPSG:4326"),
                       how='left', predicate='within')
    joined = joined[~joined.index.duplicated()]  # a point on a shared border: keep the first
    gauges['ISO_A3'] = joined['ISO_A3']

    iso2_to_iso3 = countries.drop_duplicates('ISO_A2').set_index('ISO_A2')['ISO_A3']
    fallback = gauges['provider_country'].where(gauges['provider_country'] != 'MULTI',
                                                gauges['metadata_country'].map(iso2_to_iso3))
    no_coords = gauges['latitude'].isna() | gauges['longitude'].isna()
    outside = ~no_coords & gauges['ISO_A3'].isna()
    gauges['ISO_A3'] = gauges['ISO_A3'].fillna(fallback)

    print(f"Country from the polygon the gauge falls in: {(~no_coords & ~outside).sum():,}")
    print(f"Country from the provider (no coordinates {no_coords.sum():,}, "
          f"outside every polygon {outside.sum():,}): {((no_coords | outside) & gauges['ISO_A3'].notna()).sum():,}")
    print(f"No country: {gauges['ISO_A3'].isna().sum():,}")
    return gauges
