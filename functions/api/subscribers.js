/**
 * Cloudflare Pages Function: GET /api/subscribers
 * Protected by `Authorization: Bearer <DIGEST_API_SECRET>` so the local
 * CivicPulse Python pipeline can fetch active subscribers and send personalized
 * weekly digests directly from core_civic.db.
 */

export async function onRequestGet(context) {
  const { request, env } = context;

  if (!env.DIGEST_API_SECRET || !env.SUBSCRIBERS_DB) {
    return new Response(JSON.stringify({ ok: false, error: "Not configured" }), {
      status: 503,
      headers: { "Content-Type": "application/json" },
    });
  }

  const auth = request.headers.get("Authorization") || "";
  if (auth !== `Bearer ${env.DIGEST_API_SECRET}`) {
    return new Response(JSON.stringify({ ok: false, error: "Unauthorized" }), {
      status: 401,
      headers: { "Content-Type": "application/json" },
    });
  }

  const { results } = await env.SUBSCRIBERS_DB.prepare(
    "SELECT id, email, jurisdictions_json, frequency, unsubscribe_token FROM subscribers WHERE active = 1"
  ).all();

  const subscribers = (results || []).map((r) => {
    let jurs = [];
    try {
      jurs = JSON.parse(r.jurisdictions_json || "[]");
    } catch {
      jurs = [];
    }
    return {
      id: r.id,
      email: r.email,
      jurisdiction_ids: jurs,
      frequency: r.frequency || "weekly",
      unsubscribe_token: r.unsubscribe_token,
    };
  });

  return new Response(JSON.stringify({ ok: true, count: subscribers.length, subscribers }), {
    status: 200,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
  });
}
