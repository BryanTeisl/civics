from __future__ import annotations
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
"""Resilient Council District / Ward GeoJSON Sync (civicpulse/pipeline/sync_council_districts.py).

Eliminates breakable hardcoded MapServer layer numbers (`/MapServer/22`, etc.):
  - Reads declarative GIS service roots & permanent ArcGIS Item IDs from `config/jurisdictions.json`
  - Dynamically inspects service metadata (`?f=json`) and selects polygon layers by keyword
    (e.g., `council`, `district`, `ward`), ignoring line/label layers automatically
  - Supports both native GeoJSON and legacy Esri JSON (`rings` -> GeoJSON)
  - Rejects out-of-state matches via strict Colorado bounding-box validation
  - Writes both `public/geo/boundaries.geojson` AND per-city shards (`public/geo/districts/{slug}.geojson`)
"""

import argparse
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

HDRS = {"User-Agent": "CivicPulseBot/1.0 (https://civics-d03.pages.dev)"}
CO_BBOX = (-109.1, 36.9, -102.0, 41.1)


def load_gis_sources_from_config(cfg_path: Path = Path("config/jurisdictions.json")) -> Dict[str, Dict[str, Any]]:
    doc = json.loads(cfg_path.read_text(encoding="utf-8"))
    sources: Dict[str, Dict[str, Any]] = {}
    for entry in doc.get("jurisdictions") or []:
        gis = entry.get("gis")
        if not gis:
            continue
        sources[entry["ocd_division_id"]] = {
            "name": entry["name"],
            "label_prefix": gis.get("label_prefix", "District"),
            "service_roots": gis.get("service_roots") or [],
            "layer_keywords": gis.get("layer_keywords") or ["district", "ward", "council"],
            "arcgis_item_ids": gis.get("arcgis_item_ids") or [],
            "arcgis_search_queries": gis.get("search_queries") or [],
            "field_candidates": gis.get("field_candidates") or ["DISTRICT", "WARD", "DIST", "NAME"],
        }
    return sources



_DEFAULT_CFG = Path(__file__).resolve().parents[2] / "config" / "jurisdictions.json"
CITY_DISTRICT_SOURCES: Dict[str, Dict[str, Any]] = (
    load_gis_sources_from_config(_DEFAULT_CFG) if _DEFAULT_CFG.exists() else {}
)



def _gis_get(url: str, **kwargs: Any) -> requests.Response:
    kwargs.setdefault("headers", HDRS)
    if "c3gov.com" in url.lower():
        kwargs["verify"] = False
    return requests.get(url, **kwargs)

def select_best_layer_ids(service_meta: Dict[str, Any], keywords: List[str]) -> List[int]:
    """Dynamically chooses candidate layer IDs from an ArcGIS service root `?f=json` response by name."""
    layers = service_meta.get("layers") or []
    scored: List[Tuple[int, int]] = []
    kw_lower = [k.lower() for k in keywords]

    for lyr in layers:
        if not isinstance(lyr, dict) or "id" not in lyr:
            continue
        name = str(lyr.get("name") or "").lower()
        geom_type = str(lyr.get("geometryType") or "").lower()
        if geom_type and "polygon" not in geom_type:
            continue
        if any(bad in name for bad in ("label", "point", "line", "street", "hydrant", "parcel", "precinct")):
            continue

        hits = sum(1 for kw in kw_lower if kw in name)
        if hits == 0 and not re.search(r"\b(district|ward|council)\b", name):
            continue
        bonus = 2 if ("council" in name and ("district" in name or "ward" in name)) else 0
        scored.append((-(hits + bonus), int(lyr["id"])))

    scored.sort()
    return [lid for _, lid in scored[:3]]


def _simplify_ring(ring: List[List[float]], max_points: int = 80) -> List[List[float]]:
    if len(ring) <= max_points:
        out = [[round(float(pt[0]), 4), round(float(pt[1]), 4)] for pt in ring if len(pt) >= 2]
    else:
        step = max(1, len(ring) // max_points)
        out = [[round(float(ring[i][0]), 4), round(float(ring[i][1]), 4)] for i in range(0, len(ring) - 1, step)]
    if out and out[0] != out[-1]:
        out.append(out[0])
    return out


def simplify_geometry(geom: Dict[str, Any], max_points: int = 80) -> Dict[str, Any]:
    gtype = geom.get("type")
    coords = geom.get("coordinates") or []
    if gtype == "Polygon":
        return {"type": "Polygon", "coordinates": [_simplify_ring(r, max_points) for r in coords if len(r) >= 3]}
    if gtype == "MultiPolygon":
        return {
            "type": "MultiPolygon",
            "coordinates": [
                [_simplify_ring(r, max_points) for r in poly if len(r) >= 3]
                for poly in coords
            ],
        }
    return geom


def esri_json_to_geojson(esri_doc: Dict[str, Any]) -> Dict[str, Any]:
    if esri_doc.get("type") == "FeatureCollection":
        return esri_doc
    feats_out = []
    for f in esri_doc.get("features") or []:
        geom = f.get("geometry") or {}
        rings = geom.get("rings")
        if not rings:
            continue
        feats_out.append(
            {
                "type": "Feature",
                "properties": f.get("attributes") or {},
                "geometry": {"type": "Polygon", "coordinates": rings},
            }
        )
    return {"type": "FeatureCollection", "features": feats_out}


def _geom_inside_colorado(geom: Dict[str, Any]) -> bool:
    def _first_pt(obj: Any) -> Optional[Tuple[float, float]]:
        if isinstance(obj, list) and len(obj) >= 2 and isinstance(obj[0], (int, float)) and isinstance(obj[1], (int, float)):
            return float(obj[0]), float(obj[1])
        if isinstance(obj, list):
            for item in obj:
                pt = _first_pt(item)
                if pt:
                    return pt
        return None

    pt = _first_pt(geom.get("coordinates"))
    if not pt:
        return False
    lon, lat = pt
    return CO_BBOX[0] <= lon <= CO_BBOX[2] and CO_BBOX[1] <= lat <= CO_BBOX[3]


def extract_district_label(props: Dict[str, Any], candidates: List[str], prefix: str) -> Optional[str]:
    ordered_keys = list(candidates) + [
        k for k in props.keys()
        if any(tok in k.lower() for tok in ("dist", "ward", "zone", "name"))
        and k not in candidates
    ]
    for key in ordered_keys:
        for pk, pv in props.items():
            if pk.lower() != key.lower() or pv is None:
                continue
            raw = str(pv).strip()
            if not raw or raw.lower() in ("null", "none", "at large", "at-large"):
                continue
            m = re.search(r"\b([0-9]{1,2}|[A-E]|I{1,3}|IV|V|VI)\b", raw, re.I)
            if m:
                return f"{prefix} {m.group(1).upper()}"
    return None


def normalize_district_features(
    parent_ocd_id: str,
    raw_doc: Dict[str, Any],
    cfg: Dict[str, Any],
    min_districts: int = 1,
) -> List[Dict[str, Any]]:
    geojson = esri_json_to_geojson(raw_doc)
    features_out: List[Dict[str, Any]] = []
    seen_labels = set()

    for feat in geojson.get("features") or []:
        geom = feat.get("geometry")
        if not geom or geom.get("type") not in ("Polygon", "MultiPolygon"):
            continue
        if not _geom_inside_colorado(geom):
            continue
        props = feat.get("properties") or {}
        d_label = extract_district_label(props, cfg["field_candidates"], cfg["label_prefix"])
        if not d_label:
            continue
        slug_tok = re.sub(r"[^a-z0-9]+", "_", d_label.lower()).strip("_")
        features_out.append(
            {
                "type": "Feature",
                "properties": {
                    "ocd_division_id": f"{parent_ocd_id}/council_district:{slug_tok}",
                    "parent_division_id": parent_ocd_id,
                    "level": "district",
                    "name": f"{cfg['name']} — {d_label}",
                    "district": d_label,
                },
                "geometry": simplify_geometry(geom),
            }
        )
        seen_labels.add(d_label)

    if not (min_districts <= len(seen_labels) <= 15):
        return []
    return features_out


def query_arcgis_layer_or_service(
    url: str,
    keywords: List[str],
    timeout: int = 14,
) -> Optional[Dict[str, Any]]:
    u = url.rstrip("/")
    if u.lower().endswith(".geojson") or "f=geojson" in u.lower():
        r = _gis_get(u, timeout=timeout)
        return r.json() if r.status_code == 200 else None

    if re.search(r"/(FeatureServer|MapServer)$", u, re.I):
        meta_r = _gis_get(f"{u}?f=json", timeout=timeout)
        if meta_r.status_code != 200:
            return None
        meta = meta_r.json()
        layer_ids = select_best_layer_ids(meta, keywords)
        if not layer_ids and len(meta.get("layers") or []) == 1:
            layer_ids = [int(meta["layers"][0]["id"])]
        for lid in layer_ids:
            doc = query_arcgis_layer_or_service(f"{u}/{lid}", keywords, timeout=timeout)
            if doc and (doc.get("features") or []):
                return doc
        return None

    for fmt in ("geojson", "json"):
        q_url = f"{u}/query?where=1%3D1&outFields=*&outSR=4326&f={fmt}"
        try:
            r = _gis_get(q_url, timeout=timeout)
            if r.status_code == 200:
                doc = r.json()
                if not doc.get("error") and (doc.get("features") or []):
                    return doc
        except Exception:
            continue
    return None


def resolve_arcgis_item_urls(item_id: str, timeout: int = 12) -> List[str]:
    urls: List[str] = []
    try:
        r = _gis_get(
            f"https://www.arcgis.com/sharing/rest/content/items/{item_id}?f=json",
            headers=HDRS,
            timeout=timeout,
        )
        if r.status_code == 200:
            meta = r.json()
            if meta.get("url"):
                urls.append(meta["url"])
            if str(meta.get("type") or "").lower() == "web map":
                dr = _gis_get(
                    f"https://www.arcgis.com/sharing/rest/content/items/{item_id}/data?f=json",
                    headers=HDRS,
                    timeout=timeout,
                )
                if dr.status_code == 200:
                    for op in (dr.json().get("operationalLayers") or []):
                        if op.get("url"):
                            urls.append(op["url"])
    except Exception:
        pass
    return urls


def search_arcgis_online_services(query: str, timeout: int = 12) -> List[str]:
    urls: List[str] = []
    try:
        r = _gis_get(
            "https://www.arcgis.com/sharing/rest/search",
            params={"q": query, "f": "json", "num": 6},
            headers=HDRS,
            timeout=timeout,
        )
        if r.status_code == 200:
            for item in (r.json().get("results") or []):
                u = item.get("url")
                if u and re.search(r"/(FeatureServer|MapServer)(/\d+)?$", u, re.I):
                    urls.append(u)
    except Exception:
        pass
    return urls


def merge_district_features_into_geojson(
    geojson_path: Path,
    new_features_by_parent: Dict[str, List[Dict[str, Any]]],
    shard_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    if geojson_path.exists():
        doc = json.loads(geojson_path.read_text(encoding="utf-8"))
    else:
        doc = {"type": "FeatureCollection", "features": []}

    existing = doc.get("features") or []
    replaced_parents = {pid for pid, feats in new_features_by_parent.items() if feats}

    kept = []
    for feat in existing:
        p = feat.get("properties") or {}
        div_id = str(p.get("ocd_division_id") or "")
        is_dist = str(p.get("level") or "").lower() == "district" or "/council_district:" in div_id
        parent_id = p.get("parent_division_id") or re.sub(r"/(council_district|ward):[^/]+$", "", div_id)
        if is_dist and parent_id in replaced_parents:
            continue
        kept.append(feat)

    added_count = 0
    shards_written = 0
    if shard_dir:
        shard_dir.mkdir(parents=True, exist_ok=True)

    for pid, feats in new_features_by_parent.items():
        if not feats:
            continue
        kept.extend(feats)
        added_count += len(feats)
        if shard_dir:
            slug = pid.split(":")[-1]
            (shard_dir / f"{slug}.geojson").write_text(
                json.dumps({"type": "FeatureCollection", "features": feats}),
                encoding="utf-8",
            )
            shards_written += 1

    doc["features"] = kept
    geojson_path.parent.mkdir(parents=True, exist_ok=True)
    geojson_path.write_text(json.dumps(doc), encoding="utf-8")
    return {
        "cities_updated": len(replaced_parents),
        "district_polygons_added": added_count,
        "shards_written": shards_written,
        "total_features": len(kept),
        "file_kb": round(geojson_path.stat().st_size / 1024, 1),
    }


def sync_all_council_districts(
    geojson_path: Path = Path("public/geo/boundaries.geojson"),
    cfg_path: Path = Path("config/jurisdictions.json"),
    timeout: int = 14,
) -> Dict[str, Any]:
    sources = load_gis_sources_from_config(cfg_path)
    fetched: Dict[str, List[Dict[str, Any]]] = {}
    status_by_city: Dict[str, str] = {}

    for parent_id, cfg in sources.items():
        city_slug = parent_id.split(":")[-1]
        candidates: List[str] = list(cfg.get("service_roots") or [])
        for item_id in cfg.get("arcgis_item_ids") or []:
            candidates.extend(resolve_arcgis_item_urls(item_id, timeout=timeout))

        def _try(urls: List[str]) -> Tuple[List[Dict[str, Any]], str]:
            err = "no_endpoint_returned_valid_co_districts"
            for u in urls:
                try:
                    raw = query_arcgis_layer_or_service(u, cfg["layer_keywords"], timeout=timeout)
                    if not raw:
                        err = f"empty:{u[:55]}"
                        continue
                    norm = normalize_district_features(parent_id, raw, cfg, min_districts=2)
                    if norm:
                        return norm, ""
                    err = f"invalid_co_districts:{u[:55]}"
                except Exception as exc:
                    err = str(exc)[:80]
            return [], err

        feats, last_err = _try(candidates)
        if not feats:
            discovered: List[str] = []
            for sq in cfg.get("arcgis_search_queries") or []:
                discovered.extend(search_arcgis_online_services(sq, timeout=timeout))
            if discovered:
                feats, last_err = _try(discovered)

        if feats:
            distinct_cnt = len({f["properties"]["district"] for f in feats})
            fetched[parent_id] = feats
            status_by_city[city_slug] = f"OK ({distinct_cnt} districts, {len(feats)} polys)"
        else:
            status_by_city[city_slug] = f"SKIP ({last_err})"

    shard_dir = geojson_path.parent / "districts"
    summary = merge_district_features_into_geojson(geojson_path, fetched, shard_dir=shard_dir)
    summary["cities"] = status_by_city
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync municipal council district polygons via dynamic layer discovery")
    parser.add_argument("--geojson", default="public/geo/boundaries.geojson")
    parser.add_argument("--config", default="config/jurisdictions.json")
    args = parser.parse_args()
    res = sync_all_council_districts(Path(args.geojson), Path(args.config))
    print("[COUNCIL-DISTRICTS]", json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
