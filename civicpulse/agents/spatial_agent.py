from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import requests
from pydantic import BaseModel, Field

from civicpulse.agents.local_runner import LLMCallable, RunnerConfig, run_structured_agent

COLORADO_BBOX = (-109.1, 36.9, -102.0, 41.1)  # min_lon, min_lat, max_lon, max_lat
ARCGIS_SEARCH_URL = "https://www.arcgis.com/sharing/rest/search"
TIGERWEB_PLACES_URL = (
    "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/"
    "Places_CouSub_ConCity_SubMCD/MapServer/4/query"
)
HEADERS = {"User-Agent": "CivicPulse/2.0 (https://civics-d03.pages.dev)"}


class SpatialLayerChoice(BaseModel):
    selected_url: str = Field(..., min_length=8)
    district_field: str = Field(..., min_length=1)
    label_prefix: str = "District"
    source_url: str = Field(..., min_length=8)
    rationale: str = ""


@dataclass
class SpatialAgentResult:
    status: str  # "ok" | "dry_run" | "no_candidates" | "needs_review"
    jurisdiction_id: str
    selected_url: str = ""
    district_field: str = ""
    feature_count: int = 0
    district_labels: List[str] = field(default_factory=list)
    output_path: str = ""
    model_used: str = ""
    error: str = ""
    fallback_mode: str = ""
    needs_ward_map: bool = False


def _slug_from_jur_id(jurisdiction_id: str) -> str:
    return jurisdiction_id.split(":")[-1].strip().lower()


def _in_bbox(coords_iter, bbox: Tuple[float, float, float, float] = COLORADO_BBOX) -> bool:
    min_lon, min_lat, max_lon, max_lat = bbox
    saw = False
    for pt in coords_iter:
        if not isinstance(pt, (list, tuple)) or len(pt) < 2:
            return False
        lon, lat = float(pt[0]), float(pt[1])
        saw = True
        if not (min_lon <= lon <= max_lon and min_lat <= lat <= max_lat):
            return False
    return saw


def _iter_geom_pts(geom: Dict[str, Any]):
    gtype = (geom or {}).get("type")
    coords = (geom or {}).get("coordinates") or []
    if gtype == "Polygon":
        for ring in coords:
            for pt in ring:
                yield pt
    elif gtype == "MultiPolygon":
        for poly in coords:
            for ring in poly:
                for pt in ring:
                    yield pt


def esri_rings_to_geojson_geom(esri_geom: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Converts legacy Esri JSON {rings: [...]} into a GeoJSON Polygon."""
    rings = (esri_geom or {}).get("rings")
    if not rings or not isinstance(rings, list):
        return None
    cleaned = []
    for ring in rings:
        if not isinstance(ring, list) or len(ring) < 3:
            continue
        pts = [[round(float(p[0]), 5), round(float(p[1]), 5)] for p in ring if len(p) >= 2]
        if len(pts) >= 3 and pts[0] != pts[-1]:
            pts.append(pts[0])
        if len(pts) >= 4:
            cleaned.append(pts)
    return {"type": "Polygon", "coordinates": cleaned} if cleaned else None


def search_arcgis_candidates(city_name: str, state_name: str = "Colorado", max_results: int = 6) -> List[Dict[str, Any]]:
    """Searches ArcGIS Online for public municipal council district / ward layers."""
    clean_city = re.sub(r"\b(city|town|council|board)\b", "", city_name, flags=re.I).strip()
    q = f'("{clean_city}" AND ("Council District" OR "Council Districts" OR "Ward" OR "Wards")) AND "{state_name}"'
    resp = requests.get(
        ARCGIS_SEARCH_URL,
        params={"q": q, "f": "json", "num": str(max_results)},
        headers=HEADERS,
        timeout=20,
    )
    resp.raise_for_status()
    out: List[Dict[str, Any]] = []
    for item in (resp.json() or {}).get("results") or []:
        url = (item.get("url") or "").strip()
        if not url or ("FeatureServer" not in url and "MapServer" not in url):
            continue
        layer_url = url if re.search(r"/\d+$", url) else f"{url.rstrip('/')}/0"
        fields = _fetch_layer_fields(layer_url)
        out.append({
            "title": item.get("title", ""),
            "url": layer_url,
            "owner": item.get("owner", ""),
            "fields": fields[:20],
        })
    return out



import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


def _safe_get(url: str, *, params: Optional[Dict[str, Any]] = None, timeout: int = 15) -> requests.Response:
    """GET with automatic TLS-verify fallback for municipal .gov GIS servers missing intermediate CAs."""
    try:
        return requests.get(url, params=params, headers=HEADERS, timeout=timeout)
    except requests.exceptions.SSLError:
        return requests.get(url, params=params, headers=HEADERS, timeout=timeout, verify=False)


def _configured_service_roots(jurisdiction_id: str, config_path: Path = Path("config/jurisdictions.json")) -> List[str]:
    if not config_path.exists():
        return []
    try:
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
        for j in cfg.get("jurisdictions", []):
            if j.get("ocd_division_id") == jurisdiction_id:
                return list((j.get("gis") or {}).get("service_roots") or [])
    except Exception:
        pass
    return []


def _expand_service_root_candidates(root_url: str) -> List[Dict[str, Any]]:
    """Turns a configured layer URL or MapServer/FeatureServer root into candidate dicts for the agent."""
    u = root_url.rstrip("/")
    if re.search(r"/\d+$", u):
        fields = _fetch_layer_fields(u)
        return [{"title": u.split("/")[-3], "url": u, "owner": "municipal_gis", "fields": fields[:25]}]
    out: List[Dict[str, Any]] = []
    try:
        meta = _safe_get(u, params={"f": "json"}, timeout=15).json() or {}
        for lyr in meta.get("layers") or []:
            lid = lyr.get("id")
            lname = str(lyr.get("name") or "")
            if lid is None:
                continue
            if any(k in lname.lower() for k in ("ward", "council", "district", "home rule", "voting")):
                lyr_url = f"{u}/{lid}"
                out.append({
                    "title": lname,
                    "url": lyr_url,
                    "owner": "municipal_gis",
                    "fields": _fetch_layer_fields(lyr_url)[:25],
                })
    except Exception:
        pass
    return out


def merge_shard_into_boundaries(
    jurisdiction_id: str,
    shard_features: Sequence[Dict[str, Any]],
    boundaries_path: Path = Path("public/geo/boundaries.geojson"),
) -> int:
    """Replaces any prior district polygons for jurisdiction_id inside boundaries.geojson with shard_features."""
    if not boundaries_path.exists():
        return 0
    doc = json.loads(boundaries_path.read_text(encoding="utf-8"))
    kept = [
        f for f in (doc.get("features") or [])
        if not (
            (f.get("properties") or {}).get("level") == "district"
            and (
                (f.get("properties") or {}).get("parent_ocd_id") == jurisdiction_id
                or (f.get("properties") or {}).get("jurisdiction_id") == jurisdiction_id
            )
        )
    ]
    kept.extend(shard_features)
    doc["features"] = kept
    boundaries_path.write_text(json.dumps(doc, separators=(",", ":")), encoding="utf-8")
    return len(shard_features)


def _fetch_layer_fields(layer_url: str) -> List[str]:
    try:
        r = _safe_get(layer_url, params={"f": "json"}, timeout=15)
        r.raise_for_status()
        data = r.json() or {}
        return [f["name"] for f in (data.get("fields") or []) if isinstance(f, dict) and f.get("name")]
    except Exception:
        return []


def fetch_arcgis_layer_features(layer_url: str) -> List[Dict[str, Any]]:
    """Fetches GeoJSON features from an ArcGIS REST layer with Esri JSON rings fallback."""
    query_url = f"{layer_url.rstrip('/')}/query"
    base_params = {"where": "1=1", "outFields": "*", "outSR": "4326"}
    r = _safe_get(query_url, params={**base_params, "f": "geojson"}, timeout=25)
    if r.ok:
        data = r.json()
        if isinstance(data, dict) and data.get("features"):
            return data["features"]

    r2 = _safe_get(query_url, params={**base_params, "f": "json"}, timeout=25)
    r2.raise_for_status()
    raw = r2.json() or {}
    converted: List[Dict[str, Any]] = []
    for feat in raw.get("features") or []:
        geom = esri_rings_to_geojson_geom(feat.get("geometry") or {})
        if geom:
            converted.append({
                "type": "Feature",
                "properties": feat.get("attributes") or {},
                "geometry": geom,
            })
    return converted


def _normalize_district_features(
    jurisdiction_id: str,
    raw_features: Sequence[Dict[str, Any]],
    district_field: str,
    label_prefix: str = "District",
    bbox: Tuple[float, float, float, float] = COLORADO_BBOX,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    normalized: List[Dict[str, Any]] = []
    labels: List[str] = []
    seen: set[str] = set()

    for feat in raw_features:
        props = feat.get("properties") or {}
        raw_val = props.get(district_field)
        if raw_val is None or str(raw_val).strip() == "":
            continue
        geom = feat.get("geometry") or {}
        if "rings" in geom:
            geom = esri_rings_to_geojson_geom(geom) or {}
        if not geom or not _in_bbox(_iter_geom_pts(geom), bbox=bbox):
            continue

        val_str = str(raw_val).strip()
        label = val_str if re.match(r"^(ward|district)\b", val_str, re.I) else f"{label_prefix} {val_str}"
        normalized.append({
            "type": "Feature",
            "properties": {
                "parent_ocd_id": jurisdiction_id,
                "jurisdiction_id": jurisdiction_id,
                "district": label,
                "level": "district",
            },
            "geometry": geom,
        })
        if label not in seen:
            seen.add(label)
            labels.append(label)
    return normalized, labels



def _state_abbr_from_jur_id(jurisdiction_id: str) -> str:
    m = re.search(r"/state:([a-z]{2})(?:/|$)", (jurisdiction_id or "").lower())
    return m.group(1) if m else "co"


def fetch_municipal_boundary_fallback(
    jurisdiction_id: str,
    jurisdiction_name: str,
    public_dir: Path = Path("public"),
    *,
    allow_network: bool = True,
) -> Optional[Tuple[Dict[str, Any], str]]:
    """
    Returns (GeoJSON Feature, source_url) for a municipality's official city-limit boundary.
    1. Checks local state shard public/geo/states/{st}.geojson (0 ms, offline).
    2. Falls back to US Census TIGERweb Places ArcGIS REST API when allow_network=True.
    """
    st = _state_abbr_from_jur_id(jurisdiction_id)
    shard_path = Path(public_dir) / "geo" / "states" / f"{st}.geojson"
    if shard_path.exists():
        try:
            doc = json.loads(shard_path.read_text(encoding="utf-8"))
            for feat in doc.get("features") or []:
                props = feat.get("properties") or {}
                if props.get("ocd_division_id") == jurisdiction_id and feat.get("geometry"):
                    return (
                        {
                            "type": "Feature",
                            "properties": {
                                "parent_ocd_id": jurisdiction_id,
                                "jurisdiction_id": jurisdiction_id,
                                "district": "Citywide (Needs Ward Map)",
                                "level": "municipal_fallback",
                                "boundary_fallback": "municipal_boundary",
                                "needs_ward_map": True,
                                "source": "state_shard",
                            },
                            "geometry": feat["geometry"],
                        },
                        f"local://{shard_path.as_posix()}",
                    )
        except Exception:
            pass

    if not allow_network:
        return None

    # Query Census TIGERweb Places REST API
    try:
        from civicpulse.pipeline.build_us_map_shards import STATE_BY_ABBR
        fips = STATE_BY_ABBR.get(st, ("08", "Colorado"))[0]
    except Exception:
        fips = "08"

    clean_city = re.sub(
        r"\b(city|town|village|borough|council|board|trustees|of|the|municipality)\b",
        "",
        jurisdiction_name,
        flags=re.I,
    )
    clean_city = re.sub(r"\s+", " ", clean_city).strip() or jurisdiction_id.split(":")[-1].replace("_", " ")
    safe_city = clean_city.replace("'", "''").upper()

    try:
        r = requests.get(
            TIGERWEB_PLACES_URL,
            params={
                "where": f"STATE='{fips}' AND UPPER(BASENAME)='{safe_city}'",
                "outFields": "GEOID,NAME,BASENAME",
                "outSR": "4326",
                "maxAllowableOffset": "0.0008",
                "geometryPrecision": "4",
                "f": "geojson",
            },
            headers=HEADERS,
            timeout=20,
        )
        if r.ok:
            feats = (r.json() or {}).get("features") or []
            if feats and feats[0].get("geometry"):
                return (
                    {
                        "type": "Feature",
                        "properties": {
                            "parent_ocd_id": jurisdiction_id,
                            "jurisdiction_id": jurisdiction_id,
                            "district": "Citywide (Needs Ward Map)",
                            "level": "municipal_fallback",
                            "boundary_fallback": "municipal_boundary",
                            "needs_ward_map": True,
                            "source": "census_tigerweb",
                        },
                        "geometry": feats[0]["geometry"],
                    },
                    r.url,
                )
    except Exception:
        pass
    return None


def _emit_municipal_fallback(
    *,
    jurisdiction_id: str,
    jurisdiction_name: str,
    public_dir: Path,
    dry_run: bool,
    fallback_fetch_fn: Optional[Callable[[str, str, Path], Optional[Tuple[Dict[str, Any], str]]]],
    allow_network: bool,
) -> Optional[SpatialAgentResult]:
    hit = (
        fallback_fetch_fn(jurisdiction_id, jurisdiction_name, public_dir)
        if fallback_fetch_fn is not None
        else fetch_municipal_boundary_fallback(
            jurisdiction_id, jurisdiction_name, public_dir, allow_network=allow_network
        )
    )
    if not hit:
        return None
    feat, src_url = hit
    slug = _slug_from_jur_id(jurisdiction_id)
    out_shard = Path(public_dir) / "geo" / "districts" / f"{slug}.geojson"
    if not dry_run:
        out_shard.parent.mkdir(parents=True, exist_ok=True)
        out_shard.write_text(
            json.dumps(
                {
                    "type": "FeatureCollection",
                    "fallback": "municipal_boundary",
                    "needs_ward_map": True,
                    "features": [feat],
                },
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
    return SpatialAgentResult(
        status="dry_run" if dry_run else "ok",
        jurisdiction_id=jurisdiction_id,
        selected_url=src_url,
        district_field="MUNICIPAL_BOUNDARY",
        feature_count=1,
        district_labels=["Citywide (Needs Ward Map)"],
        output_path=str(out_shard),
        model_used="deterministic_fallback",
        fallback_mode="municipal_boundary",
        needs_ward_map=True,
    )


def run_spatial_agent(
    *,
    jurisdiction_id: str,
    jurisdiction_name: str,
    sqlite_districts: Sequence[str],
    public_dir: Path = Path("public"),
    dry_run: bool = True,
    min_districts: int = 2,
    config: Optional[RunnerConfig] = None,
    llm_fn: Optional[LLMCallable] = None,
    search_fn: Callable[[str], List[Dict[str, Any]]] = search_arcgis_candidates,
    layer_fetch_fn: Callable[[str], List[Dict[str, Any]]] = fetch_arcgis_layer_features,
    allow_municipal_fallback: bool = True,
    fallback_fetch_fn: Optional[Callable[[str, str, Path], Optional[Tuple[Dict[str, Any], str]]]] = None,
) -> SpatialAgentResult:
    """Discovers, selects, validates, and optionally writes municipal district GeoJSON."""
    candidates: List[Dict[str, Any]] = []
    for root in _configured_service_roots(jurisdiction_id):
        candidates.extend(_expand_service_root_candidates(root))
    if not candidates:
        is_mocked = (search_fn is not search_arcgis_candidates) or (layer_fetch_fn is not fetch_arcgis_layer_features)
    candidates = search_fn(jurisdiction_name)
    if not candidates:
        if allow_municipal_fallback:
            fb = _emit_municipal_fallback(
                jurisdiction_id=jurisdiction_id,
                jurisdiction_name=jurisdiction_name,
                public_dir=public_dir,
                dry_run=dry_run,
                fallback_fetch_fn=fallback_fetch_fn,
                allow_network=not is_mocked,
            )
            if fb is not None:
                return fb
        return SpatialAgentResult(
            status="no_candidates",
            jurisdiction_id=jurisdiction_id,
            error=f"No ArcGIS FeatureServer/MapServer candidates found for {jurisdiction_name}",
        )

    prompt = (
        "You are a GIS data engineer selecting an official municipal council district or ward polygon layer.\n"
        f"TARGET CITY: {jurisdiction_name} ({jurisdiction_id})\n"
        f"EXPECTED SQLITE DISTRICT LABELS: {', '.join(sqlite_districts) or 'Unknown'}\n"
        f"CANDIDATES JSON:\n{json.dumps(candidates, indent=2)}\n\n"
        "Select the best official council district/ward layer from CANDIDATES.\n"
        "Return ONLY valid JSON with keys: selected_url, district_field, label_prefix ('Ward' or 'District'), "
        "source_url (exact URL copied from CANDIDATES), rationale."
    )
    cfg = config or RunnerConfig.from_env()
    res = run_structured_agent(
        prompt,
        SpatialLayerChoice,
        config=cfg,
        max_retries=2,
        require_evidence=True,
        llm_fn=llm_fn,
    )
    if not res.ok or res.data is None:
        return SpatialAgentResult(
            status="needs_review",
            jurisdiction_id=jurisdiction_id,
            model_used=res.model,
            error="; ".join(res.errors[-2:]),
        )

    choice = res.data
    raw_feats = layer_fetch_fn(choice.selected_url)
    norm_feats, labels = _normalize_district_features(
        jurisdiction_id, raw_feats, choice.district_field, choice.label_prefix
    )
    if len(labels) < min_districts:
        if allow_municipal_fallback:
            fb = _emit_municipal_fallback(
                jurisdiction_id=jurisdiction_id,
                jurisdiction_name=jurisdiction_name,
                public_dir=public_dir,
                dry_run=dry_run,
                fallback_fetch_fn=fallback_fetch_fn,
                allow_network=not is_mocked,
            )
            if fb is not None:
                return fb
        return SpatialAgentResult(
            status="needs_review",
            jurisdiction_id=jurisdiction_id,
            selected_url=choice.selected_url,
            district_field=choice.district_field,
            feature_count=len(norm_feats),
            district_labels=labels,
            model_used=res.model,
            error=f"Found {len(labels)} valid Colorado district(s), need >= {min_districts}",
        )

    slug = _slug_from_jur_id(jurisdiction_id)
    out_shard = public_dir / "geo" / "districts" / f"{slug}.geojson"
    if dry_run:
        return SpatialAgentResult(
            status="dry_run",
            jurisdiction_id=jurisdiction_id,
            selected_url=choice.selected_url,
            district_field=choice.district_field,
            feature_count=len(norm_feats),
            district_labels=sorted(labels),
            output_path=str(out_shard),
            model_used=res.model,
        )

    out_shard.parent.mkdir(parents=True, exist_ok=True)
    out_shard.write_text(
        json.dumps({"type": "FeatureCollection", "features": norm_feats}, separators=(",", ":")),
        encoding="utf-8",
    )
    merge_shard_into_boundaries(jurisdiction_id, norm_feats, public_dir / "geo" / "boundaries.geojson")
    return SpatialAgentResult(
        status="ok",
        jurisdiction_id=jurisdiction_id,
        selected_url=choice.selected_url,
        district_field=choice.district_field,
        feature_count=len(norm_feats),
        district_labels=sorted(labels),
        output_path=str(out_shard),
        model_used=res.model,
    )


def make_spatial_job_handler(
    *,
    public_dir: Path = Path("public"),
    dry_run: bool = True,
    config: Optional[RunnerConfig] = None,
    llm_fn: Optional[LLMCallable] = None,
    search_fn: Callable[[str], List[Dict[str, Any]]] = search_arcgis_candidates,
    layer_fetch_fn: Callable[[str], List[Dict[str, Any]]] = fetch_arcgis_layer_features,
):
    def _handler(job: Dict[str, Any]) -> Tuple[bool, Dict[str, Any], str]:
        payload = json.loads(job.get("payload_json") or "{}")
        r = run_spatial_agent(
            jurisdiction_id=job["jurisdiction_id"],
            jurisdiction_name=payload.get("jurisdiction_name") or job["jurisdiction_id"],
            sqlite_districts=payload.get("sqlite_districts") or [],
            public_dir=public_dir,
            dry_run=dry_run,
            config=config,
            llm_fn=llm_fn,
            search_fn=search_fn,
            layer_fetch_fn=layer_fetch_fn,
        )
        ok = r.status in ("ok", "dry_run")
        return ok, r.__dict__, r.model_used

    return _handler
