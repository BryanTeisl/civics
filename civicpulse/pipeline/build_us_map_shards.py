from __future__ import annotations

import argparse
import json
import math
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

# 50 States + DC: (postal_lower, fips, name)
US_STATES: Tuple[Tuple[str, str, str], ...] = (
    ("al", "01", "Alabama"), ("ak", "02", "Alaska"), ("az", "04", "Arizona"),
    ("ar", "05", "Arkansas"), ("ca", "06", "California"), ("co", "08", "Colorado"),
    ("ct", "09", "Connecticut"), ("de", "10", "Delaware"), ("dc", "11", "District of Columbia"),
    ("fl", "12", "Florida"), ("ga", "13", "Georgia"), ("hi", "15", "Hawaii"),
    ("id", "16", "Idaho"), ("il", "17", "Illinois"), ("in", "18", "Indiana"),
    ("ia", "19", "Iowa"), ("ks", "20", "Kansas"), ("ky", "21", "Kentucky"),
    ("la", "22", "Louisiana"), ("me", "23", "Maine"), ("md", "24", "Maryland"),
    ("ma", "25", "Massachusetts"), ("mi", "26", "Michigan"), ("mn", "27", "Minnesota"),
    ("ms", "28", "Mississippi"), ("mo", "29", "Missouri"), ("mt", "30", "Montana"),
    ("ne", "31", "Nebraska"), ("nv", "32", "Nevada"), ("nh", "33", "New Hampshire"),
    ("nj", "34", "New Jersey"), ("nm", "35", "New Mexico"), ("ny", "36", "New York"),
    ("nc", "37", "North Carolina"), ("nd", "38", "North Dakota"), ("oh", "39", "Ohio"),
    ("ok", "40", "Oklahoma"), ("or", "41", "Oregon"), ("pa", "42", "Pennsylvania"),
    ("ri", "44", "Rhode Island"), ("sc", "45", "South Carolina"), ("sd", "46", "South Dakota"),
    ("tn", "47", "Tennessee"), ("tx", "48", "Texas"), ("ut", "49", "Utah"),
    ("vt", "50", "Vermont"), ("va", "51", "Virginia"), ("wa", "53", "Washington"),
    ("wv", "54", "West Virginia"), ("wi", "55", "Wisconsin"), ("wy", "56", "Wyoming"),
)

STATE_BY_ABBR = {abbr: (fips, name) for abbr, fips, name in US_STATES}
FIPS_TO_ABBR = {fips: abbr for abbr, fips, _ in US_STATES}

TIGER_BASE = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb"
LAYER_ENDPOINTS = {
    "states": f"{TIGER_BASE}/State_County/MapServer/0/query",
    "county": f"{TIGER_BASE}/State_County/MapServer/1/query",
    "municipal": f"{TIGER_BASE}/Places_CouSub_ConCity_SubMCD/MapServer/4/query",
    "school_district": f"{TIGER_BASE}/School/MapServer/0/query",
    "federal": f"{TIGER_BASE}/Legislative/MapServer/0/query",
}


def slugify_name(raw: str) -> str:
    s = re.sub(r"\b(city|town|village|borough|county|parish|municipality|cdp)\b", "", (raw or "").lower())
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")
    return s or "unknown"


def make_ocd_id(state_abbr: str, level: str, name: str, basename: str = "") -> str:
    st = state_abbr.lower()
    if level == "federal":
        num = re.sub(r"[^0-9]", "", basename or "")
        cd = "at-large" if not num or num == "00" else str(int(num))
        return f"ocd-division/country:us/state:{st}/cd:{cd}"
    slug = slugify_name(name)
    if level == "county":
        return f"ocd-division/country:us/state:{st}/county:{slug}"
    if level == "school_district":
        return f"ocd-division/country:us/state:{st}/school_district:{slug}"
    return f"ocd-division/country:us/state:{st}/place:{slug}"


def simplify_ring(coords: List[List[float]], tolerance: float = 0.002) -> List[List[float]]:
    if len(coords) <= 4:
        return [[round(c[0], 4), round(c[1], 4)] for c in coords]

    def _perp(pt, a, b):
        if a == b:
            return math.hypot(pt[0] - a[0], pt[1] - a[1])
        dx, dy = b[0] - a[0], b[1] - a[1]
        t = max(0.0, min(1.0, ((pt[0] - a[0]) * dx + (pt[1] - a[1]) * dy) / (dx * dx + dy * dy)))
        return math.hypot(pt[0] - (a[0] + t * dx), pt[1] - (a[1] + t * dy))

    def _rdp(pts):
        if len(pts) < 3:
            return pts
        max_d, idx = 0.0, 0
        for i in range(1, len(pts) - 1):
            d = _perp(pts[i], pts[0], pts[-1])
            if d > max_d:
                max_d, idx = d, i
        if max_d > tolerance:
            return _rdp(pts[: idx + 1])[:-1] + _rdp(pts[idx:])
        return [pts[0], pts[-1]]

    out = [[round(c[0], 4), round(c[1], 4)] for c in _rdp(coords)]
    if len(out) >= 3 and out[0] != out[-1]:
        out.append(out[0])
    return out


def simplify_geometry(geom: Dict[str, Any], tolerance: float = 0.002) -> Dict[str, Any]:
    gtype = (geom or {}).get("type")
    if gtype == "Polygon":
        return {"type": "Polygon", "coordinates": [simplify_ring(r, tolerance) for r in geom["coordinates"]]}
    if gtype == "MultiPolygon":
        return {
            "type": "MultiPolygon",
            "coordinates": [[simplify_ring(r, tolerance) for r in poly] for poly in geom["coordinates"]],
        }
    return geom


def geometry_centroid(geom: Dict[str, Any]) -> Tuple[float, float]:
    gtype = (geom or {}).get("type")
    coords = (geom or {}).get("coordinates") or []
    ring = coords[0][0] if gtype == "MultiPolygon" and coords and coords[0] else (coords[0] if coords else [])
    if not ring:
        return (0.0, 0.0)
    lng = round(sum(p[0] for p in ring) / len(ring), 5)
    lat = round(sum(p[1] for p in ring) / len(ring), 5)
    return (lat, lng)


def _query_tiger_geojson(url: str, where: str, out_fields: str, timeout: int = 60) -> List[Dict[str, Any]]:
    features: List[Dict[str, Any]] = []
    offset = 0

    # Server-side generalization keeps Census TIGERweb responses fast and well under transfer limits
    if "State_County/MapServer/0" in url:
        max_offset, page_size = "0.05", 15
    elif "State_County/MapServer/1" in url or "Legislative/MapServer/0" in url:
        max_offset, page_size = "0.004", 100
    else:
        max_offset, page_size = "0.0015", 200

    headers = {"User-Agent": "CivicPulse/2.0 (https://civics-d03.pages.dev)"}

    while True:
        params = {
            "where": where,
            "outFields": out_fields,
            "outSR": "4326",
            "geometryPrecision": "4",
            "maxAllowableOffset": max_offset,
            "f": "geojson",
            "resultOffset": str(offset),
            "resultRecordCount": str(page_size),
        }
        data = None
        last_err = None
        for attempt in range(3):
            try:
                r = requests.get(url, params=params, headers=headers, timeout=timeout)
                r.raise_for_status()
                if not r.text.strip():
                    raise ValueError(f"Empty body (HTTP {r.status_code}) from {url}")
                data = r.json()
                if isinstance(data, dict) and data.get("error"):
                    raise ValueError(f"ArcGIS error: {data['error']}")
                break
            except Exception as exc:
                last_err = exc
                time.sleep(1.5 * (attempt + 1))

        if data is None:
            raise RuntimeError(f"TIGERweb query failed after 3 attempts ({url}, offset={offset}): {last_err}")

        batch = data.get("features") or []
        features.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size
        time.sleep(0.25)
    return features


def normalize_state_features(
    state_abbr: str,
    level: str,
    raw_features: List[Dict[str, Any]],
    tolerance: float = 0.002,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Converts raw Census GeoJSON features into (geo_features, index_records)."""
    geo_out: List[Dict[str, Any]] = []
    idx_out: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()

    for feat in raw_features:
        props = feat.get("properties") or {}
        name = str(props.get("NAME") or props.get("BASENAME") or "").strip()
        geoid = str(props.get("GEOID") or "").strip()
        basename = str(props.get("BASENAME") or "").strip()
        geom = feat.get("geometry")
        if not name or not geom:
            continue

        ocd_id = make_ocd_id(state_abbr, level, name, basename=basename)
        if ocd_id in seen_ids:
            ocd_id = f"{ocd_id}_{geoid[-4:]}" if geoid else f"{ocd_id}_{len(seen_ids)}"
        seen_ids.add(ocd_id)

        simp = simplify_geometry(geom, tolerance=tolerance)
        lat, lng = geometry_centroid(simp)

        geo_out.append({
            "type": "Feature",
            "properties": {
                "ocd_division_id": ocd_id,
                "name": name,
                "level": level,
                "state": state_abbr.lower(),
                "geoid": geoid,
            },
            "geometry": simp,
        })
        idx_out.append({
            "ocd_division_id": ocd_id,
            "name": name,
            "level": level,
            "state": state_abbr.lower(),
            "geoid": geoid,
            "lat": lat,
            "lng": lng,
            "status": "unclaimed",
        })
    return geo_out, idx_out


def build_us_states_boot_layer(public_dir: Path, fetcher=_query_tiger_geojson) -> Path:
    """Builds lightweight public/geo/us_states.geojson for instant map boot."""
    raw = fetcher(LAYER_ENDPOINTS["states"], "1=1", "STATE,NAME,GEOID")
    features: List[Dict[str, Any]] = []
    for feat in raw:
        props = feat.get("properties") or {}
        fips = str(props.get("STATE") or props.get("GEOID") or "").zfill(2)[:2]
        abbr = FIPS_TO_ABBR.get(fips)
        if not abbr:
            continue
        features.append({
            "type": "Feature",
            "properties": {
                "state": abbr,
                "fips": fips,
                "name": props.get("NAME") or STATE_BY_ABBR[abbr][1],
                "shard_geo": f"geo/states/{abbr}.geojson",
                "shard_index": f"data/states/{abbr}_index.json",
            },
            "geometry": simplify_geometry(feat["geometry"], tolerance=0.02),
        })

    out_path = public_dir / "geo" / "us_states.geojson"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps({"type": "FeatureCollection", "features": features}, separators=(",", ":")),
        encoding="utf-8",
    )
    return out_path


def build_state_shard(
    state_abbr: str,
    public_dir: Path,
    *,
    levels: Tuple[str, ...] = ("county", "municipal", "school_district", "federal"),
    fetcher=_query_tiger_geojson,
) -> Dict[str, Any]:
    abbr = state_abbr.lower()
    if abbr not in STATE_BY_ABBR:
        raise ValueError(f"Unknown state abbreviation: {state_abbr}")
    fips, state_name = STATE_BY_ABBR[abbr]

    tolerances = {"county": 0.004, "municipal": 0.0015, "school_district": 0.003, "federal": 0.004}
    all_geo: List[Dict[str, Any]] = []
    all_idx: List[Dict[str, Any]] = []

    for lvl in levels:
        raw = fetcher(LAYER_ENDPOINTS[lvl], f"STATE='{fips}'", "GEOID,NAME,BASENAME")
        g, i = normalize_state_features(abbr, lvl, raw, tolerance=tolerances.get(lvl, 0.002))
        all_geo.extend(g)
        all_idx.extend(i)
        time.sleep(0.2)

    geo_path = public_dir / "geo" / "states" / f"{abbr}.geojson"
    idx_path = public_dir / "data" / "states" / f"{abbr}_index.json"
    geo_path.parent.mkdir(parents=True, exist_ok=True)
    idx_path.parent.mkdir(parents=True, exist_ok=True)

    geo_path.write_text(
        json.dumps({"type": "FeatureCollection", "features": all_geo}, separators=(",", ":")),
        encoding="utf-8",
    )
    idx_path.write_text(
        json.dumps({"state": abbr, "name": state_name, "jurisdictions": all_idx}, separators=(",", ":")),
        encoding="utf-8",
    )
    return {
        "state": abbr,
        "features": len(all_geo),
        "geo_bytes": geo_path.stat().st_size,
        "index_bytes": idx_path.stat().st_size,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Build state-sharded U.S. Census GeoJSON & index files.")
    parser.add_argument("--public-dir", default="public")
    parser.add_argument("--states", default="co", help="Comma-separated state codes (e.g. co,wy,ut) or 'all'")
    parser.add_argument("--skip-existing", action="store_true")
    parser.add_argument("--build-boot", action="store_true", help="Also regenerate public/geo/us_states.geojson")
    args = parser.parse_args()

    pub = Path(args.public_dir)
    if args.build_boot:
        p = build_us_states_boot_layer(pub)
        print(f"[US-MAP] Wrote boot layer: {p} ({p.stat().st_size:,} bytes)")

    targets = [s[0] for s in US_STATES] if args.states.strip().lower() == "all" else [
        s.strip().lower() for s in args.states.split(",") if s.strip()
    ]
    for st in targets:
        out_geo = pub / "geo" / "states" / f"{st}.geojson"
        if args.skip_existing and out_geo.exists():
            print(f"[US-MAP] Skipping existing shard: {st}")
            continue
        info = build_state_shard(st, pub)
        print(f"[US-MAP] {st.upper()}: {info['features']} features ({info['geo_bytes']:,} B geo, {info['index_bytes']:,} B idx)")


if __name__ == "__main__":
    main()
