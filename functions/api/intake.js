function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
    },
  });
}

async function sha256Hex(input) {
  const bytes = new TextEncoder().encode(input);
  const hash = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(hash)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function isAuthorized(request, env) {
  const token = env.ADMIN_API_TOKEN || env.DIGEST_API_SECRET;
  if (!token) return false;
  const auth = request.headers.get("Authorization") || "";
  return auth === `Bearer ${token}`;
}

export async function onRequestPost(context) {
  const { request, env } = context;
  if (!env.SUBSCRIBERS_DB) {
    return jsonResponse({ error: "D1 database binding SUBSCRIBERS_DB not configured." }, 503);
  }

  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ error: "Invalid JSON payload." }, 400);
  }

  // Silent honeypot trap for bots
  if (body.website_hp && String(body.website_hp).trim() !== "") {
    return jsonResponse({ ok: true, id: 0 }, 201);
  }

  const requestType = body.request_type === "data_fix" ? "data_fix" : "jurisdiction_request";
  const jurisdictionId = String(body.jurisdiction_id || "").trim().slice(0, 160);
  const jurisdictionName = String(body.jurisdiction_name || "").trim().slice(0, 140);
  const component = String(body.component || "general").trim().slice(0, 60);
  const details = String(body.details || "").trim().slice(0, 1500);
  const reporterEmail = String(body.reporter_email || "").trim().slice(0, 160);

  if (!jurisdictionId) {
    return jsonResponse({ error: "jurisdiction_id is required." }, 400);
  }

  // Optional Cloudflare Turnstile check when TURNSTILE_SECRET_KEY is configured
  if (env.TURNSTILE_SECRET_KEY) {
    const tsToken = String(body.turnstile_token || "");
    if (!tsToken) return jsonResponse({ error: "Verification token missing." }, 400);
    const verifyRes = await fetch("https://challenges.cloudflare.com/turnstile/v0/siteverify", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ secret: env.TURNSTILE_SECRET_KEY, response: tsToken }),
    });
    const verifyJson = await verifyRes.json();
    if (!verifyJson.success) {
      return jsonResponse({ error: "Bot verification failed." }, 403);
    }
  }

  const clientIp = request.headers.get("CF-Connecting-IP") || "unknown";
  const ipHash = await sha256Hex(`${clientIp}|${env.IP_HASH_SALT || "civicpulse"}`);

  // Rate limit: max 5 submissions per IP hash per rolling hour
  const recent = await env.SUBSCRIBERS_DB.prepare(
    "SELECT COUNT(*) AS cnt FROM intake_requests WHERE ip_hash = ? AND created_at >= strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-1 hour')"
  )
    .bind(ipHash)
    .first();

  if (recent && Number(recent.cnt) >= 5) {
    return jsonResponse({ error: "Rate limit reached. Please try again later." }, 429);
  }

  const result = await env.SUBSCRIBERS_DB.prepare(
    `INSERT INTO intake_requests
      (request_type, jurisdiction_id, jurisdiction_name, component, details, reporter_email, ip_hash, status)
     VALUES (?, ?, ?, ?, ?, ?, ?, 'open')`
  )
    .bind(requestType, jurisdictionId, jurisdictionName, component, details, reporterEmail, ipHash)
    .run();

  return jsonResponse({ ok: true, id: result.meta?.last_row_id || null }, 201);
}

export async function onRequestGet(context) {
  const { request, env } = context;
  if (!isAuthorized(request, env)) {
    return jsonResponse({ error: "Unauthorized" }, 401);
  }
  const url = new URL(request.url);
  const status = url.searchParams.get("status") || "open";
  const limit = Math.min(200, Math.max(1, Number(url.searchParams.get("limit") || 50)));

  const rows = await env.SUBSCRIBERS_DB.prepare(
    `SELECT id, request_type, jurisdiction_id, jurisdiction_name, component, details, reporter_email, status, created_at
     FROM intake_requests WHERE status = ? ORDER BY created_at ASC LIMIT ?`
  )
    .bind(status, limit)
    .all();

  return jsonResponse({ requests: rows.results || [] }, 200);
}

export async function onRequestPatch(context) {
  const { request, env } = context;
  if (!isAuthorized(request, env)) {
    return jsonResponse({ error: "Unauthorized" }, 401);
  }
  const body = await request.json().catch(() => ({}));
  const id = Number(body.id || 0);
  const status = String(body.status || "");
  if (!id || !["open", "queued", "resolved", "dismissed"].includes(status)) {
    return jsonResponse({ error: "Valid id and status required." }, 400);
  }

  await env.SUBSCRIBERS_DB.prepare(
    "UPDATE intake_requests SET status = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ?"
  )
    .bind(status, id)
    .run();

  return jsonResponse({ ok: true, id, status }, 200);
}
