const COMMUNITY_PRESETS = {
  denver: [
    "ocd-division/country:us/state:co/place:denver",
  ],
  cs: [
    "ocd-division/country:us/state:co/place:colorado_springs",
  ],
  cos: [
    "ocd-division/country:us/state:co/place:colorado_springs",
  ],
  springs: [
    "ocd-division/country:us/state:co/place:colorado_springs",
  ],
  foco: [
    "ocd-division/country:us/state:co/place:fort_collins",
    "ocd-division/country:us/state:co/school_district:poudre_r1",
  ],
  fortcollins: [
    "ocd-division/country:us/state:co/place:fort_collins",
    "ocd-division/country:us/state:co/school_district:poudre_r1",
  ],
  boulder: [
    "ocd-division/country:us/state:co/place:boulder",
    "ocd-division/country:us/state:co/county:boulder",
    "ocd-division/country:us/state:co/school_district:boulder_valley_re2",
  ],
};

const BOT_RE =
  /bot|crawl|spider|slurp|preview|facebookexternalhit|twitterbot|slackbot|discordbot|whatsapp|linkedinbot|applebot|telegrambot|embedly|quora|pinterest|headless|curl|wget|python-requests/i;

async function ensureClicksTable(db) {
  await db
    .prepare(
      `CREATE TABLE IF NOT EXISTS link_clicks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        slug TEXT NOT NULL,
        community TEXT NOT NULL,
        channel TEXT NOT NULL,
        is_bot INTEGER NOT NULL DEFAULT 0,
        referer TEXT DEFAULT '',
        cf_city TEXT DEFAULT '',
        cf_region TEXT DEFAULT '',
        user_agent TEXT DEFAULT '',
        clicked_at TEXT NOT NULL DEFAULT (datetime('now'))
      )`
    )
    .run();
  await db
    .prepare(
      `CREATE INDEX IF NOT EXISTS idx_link_clicks_slug_time
       ON link_clicks(slug, clicked_at DESC)`
    )
    .run();
}

export async function onRequestGet(context) {
  const { params, request, env, waitUntil } = context;
  const rawSlug = String(params.slug || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]/g, "");

  const parts = rawSlug.split("-");
  const prefix = parts[0] || "";
  const channel = parts.slice(1).join("-") || "direct";
  const jurIds = COMMUNITY_PRESETS[prefix];

  const origin = new URL(request.url).origin;
  if (!jurIds) {
    return Response.redirect(origin + "/", 302);
  }

  const ua = request.headers.get("user-agent") || "";
  const referer = request.headers.get("referer") || "";
  const cf = request.cf || {};
  const isBot = BOT_RE.test(ua) ? 1 : 0;

  if (env.SUBSCRIBERS_DB) {
    const logPromise = (async () => {
      try {
        await ensureClicksTable(env.SUBSCRIBERS_DB);
        await env.SUBSCRIBERS_DB.prepare(
          `INSERT INTO link_clicks
            (slug, community, channel, is_bot, referer, cf_city, cf_region, user_agent)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)`
        )
          .bind(
            rawSlug,
            prefix,
            channel,
            isBot,
            referer.slice(0, 300),
            String(cf.city || "").slice(0, 80),
            String(cf.region || "").slice(0, 80),
            ua.slice(0, 200)
          )
          .run();
      } catch (err) {
        console.error("link_clicks insert failed:", err);
      }
    })();

    if (typeof waitUntil === "function") {
      waitUntil(logPromise);
    } else {
      await logPromise;
    }
  }

  const dest = new URL(origin + "/");
  dest.searchParams.set("jur", jurIds.join(","));
  dest.searchParams.set("src", rawSlug);

  return new Response(null, {
    status: 302,
    headers: {
      Location: dest.toString(),
      "Cache-Control": "no-store, no-cache, must-revalidate",
    },
  });
}
