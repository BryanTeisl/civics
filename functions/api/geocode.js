/**
 * Cloudflare Pages Function: GET /api/geocode?address=...
 * Server-side proxy to the U.S. Census Bureau Geocoder (which does not send
 * Access-Control-Allow-Origin headers for browser fetch calls).
 */

function jsonResp(body, status = 200, cacheSeconds = 0) {
  const headers = {
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": cacheSeconds > 0 ? `public, max-age=${cacheSeconds}` : "no-store",
  };
  return new Response(JSON.stringify(body), { status, headers });
}

export async function onRequestGet(context) {
  const url = new URL(context.request.url);
  const rawAddress = (url.searchParams.get("address") || "").trim().slice(0, 200);
  if (!rawAddress) {
    return jsonResp({ ok: false, error: "Query parameter 'address' is required." }, 400);
  }

  const queryAddr = /\bco\b|colorado/i.test(rawAddress) ? rawAddress : `${rawAddress}, CO`;
  const censusUrl =
    "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress?" +
    new URLSearchParams({
      address: queryAddr,
      benchmark: "Public_AR_Current",
      format: "json",
    }).toString();

  try {
    const upstream = await fetch(censusUrl, {
      headers: {
        Accept: "application/json",
        "User-Agent": "CivicPulse/2.0 (+https://civics-d03.pages.dev)",
      },
    });
    if (!upstream.ok) {
      return jsonResp({ ok: false, error: `Geocoder returned HTTP ${upstream.status}` }, 502);
    }
    const data = await upstream.json();
    const match = data?.result?.addressMatches?.[0];
    if (!match?.coordinates) {
      return jsonResp({ ok: false, found: false, error: "Address not found." }, 200, 300);
    }
    return jsonResp(
      {
        ok: true,
        found: true,
        lat: Number(match.coordinates.y),
        lng: Number(match.coordinates.x),
        matchedAddress: match.matchedAddress || rawAddress,
      },
      200,
      3600
    );
  } catch (err) {
    return jsonResp(
      { ok: false, error: `Geocoder request failed: ${err?.message || String(err)}` },
      502
    );
  }
}
