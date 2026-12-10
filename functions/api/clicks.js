function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body, null, 2), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
    },
  });
}

export async function onRequestGet(context) {
  const { request, env } = context;
  const token = env.ADMIN_API_TOKEN || env.DIGEST_API_SECRET;
  if (!token || !env.SUBSCRIBERS_DB) {
    return jsonResponse({ ok: false, error: "Not configured" }, 500);
  }

  const auth = request.headers.get("authorization") || "";
  if (auth !== `Bearer ${token}`) {
    return jsonResponse({ ok: false, error: "Unauthorized" }, 401);
  }

  try {
    const summary = await env.SUBSCRIBERS_DB.prepare(
      `SELECT
         slug,
         community,
         channel,
         SUM(CASE WHEN is_bot = 0 THEN 1 ELSE 0 END) AS human_clicks,
         SUM(CASE WHEN is_bot = 1 THEN 1 ELSE 0 END) AS bot_clicks,
         COUNT(*) AS total_hits,
         MIN(clicked_at) AS first_click,
         MAX(clicked_at) AS last_click
       FROM link_clicks
       GROUP BY slug, community, channel
       ORDER BY human_clicks DESC, last_click DESC`
    ).all();

    const recent = await env.SUBSCRIBERS_DB.prepare(
      `SELECT slug, community, channel, is_bot, cf_city, cf_region, referer, clicked_at
       FROM link_clicks
       ORDER BY id DESC
       LIMIT 50`
    ).all();

    return jsonResponse({
      ok: true,
      by_slug: summary.results || [],
      recent: recent.results || [],
    });
  } catch (err) {
    if (String(err).includes("no such table")) {
      return jsonResponse({ ok: true, by_slug: [], recent: [] });
    }
    return jsonResponse({ ok: false, error: String(err) }, 500);
  }
}