/**
 * Cloudflare Pages Function: GET /api/health
 *
 * Edge-level Dead-Man's Switch endpoint. Point any free uptime monitor
 * (Healthchecks.io, UptimeRobot, Better Stack) at https://<site>/api/health.
 * Returns HTTP 200 when data is fresh (<= 36h) and unquarantined, or HTTP 503
 * if the local pipeline hasn't published recently or has critical failures.
 */
export async function onRequestGet(context) {
  const origin = new URL(context.request.url).origin;
  const maxStaleHours = Number(context.env?.MAX_STALE_HOURS || 36);

  try {
    const res = await fetch(`${origin}/data/health_status.json`, {
      cf: { cacheTtl: 60 },
    });
    if (!res.ok) {
      return new Response(
        JSON.stringify({ healthy: false, error: "health_status.json missing", status_code: res.status }),
        { status: 503, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } }
      );
    }

    const report = await res.json();
    const checkedMs = Date.parse(report.checked_at || "");
    const ageHours = Number.isFinite(checkedMs)
      ? Math.round(((Date.now() - checkedMs) / 3600000) * 100) / 100
      : null;

    const stale = ageHours === null || ageHours > maxStaleHours;
    const healthy = Boolean(report.healthy) && !stale;

    return new Response(
      JSON.stringify({
        ...report,
        edge_age_hours: ageHours,
        stale,
        healthy,
      }),
      {
        status: healthy ? 200 : 503,
        headers: {
          "Content-Type": "application/json; charset=utf-8",
          "Cache-Control": "no-store",
        },
      }
    );
  } catch (err) {
    return new Response(
      JSON.stringify({ healthy: false, error: String(err) }),
      { status: 503, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } }
    );
  }
}
