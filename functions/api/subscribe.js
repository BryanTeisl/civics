/**
 * Cloudflare Pages Function: POST /api/subscribe
 * Stores per-jurisdiction email alert preferences in Cloudflare D1 (`SUBSCRIBERS_DB`)
 * and optionally sends an immediate confirmation email via Resend (`RESEND_API_KEY`).
 */

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;

async function sha256Hex(input) {
  const bytes = new TextEncoder().encode(input);
  const hash = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(hash)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function jsonResp(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
    },
  });
}

async function ensureSchema(db) {
  await db.exec(
    "CREATE TABLE IF NOT EXISTS subscribers (" +
      "id INTEGER PRIMARY KEY AUTOINCREMENT," +
      "email TEXT NOT NULL UNIQUE," +
      "jurisdictions_json TEXT NOT NULL DEFAULT '[]'," +
      "frequency TEXT NOT NULL DEFAULT 'weekly'," +
      "unsubscribe_token TEXT NOT NULL UNIQUE," +
      "active INTEGER NOT NULL DEFAULT 1," +
      "created_at TEXT NOT NULL DEFAULT (datetime('now'))," +
      "updated_at TEXT NOT NULL DEFAULT (datetime('now'))" +
    ");" +
    "CREATE TABLE IF NOT EXISTS subscribe_rate_log (" +
      "id INTEGER PRIMARY KEY AUTOINCREMENT," +
      "ip_hash TEXT NOT NULL," +
      "created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))" +
    ");"
  );
}

export async function onRequestPost(context) {
  const { request, env } = context;

  if (!env.SUBSCRIBERS_DB) {
    return jsonResp(
      {
        ok: false,
        error:
          "Email alert storage (SUBSCRIBERS_DB) is not bound on Cloudflare Pages yet. Attach your free D1 database in Pages Settings -> Bindings.",
      },
      503
    );
  }

  let payload;
  try {
    payload = await request.json();
  } catch {
    return jsonResp({ ok: false, error: "Invalid JSON payload." }, 400);
  }

  // Silent honeypot trap for bots
  if (payload?.website_hp && String(payload.website_hp).trim() !== "") {
    return jsonResp({ ok: true, subscribed_count: 1, message: "Subscribed!" }, 200);
  }

  if (env.TURNSTILE_SECRET_KEY) {
    const tsToken = String(payload?.turnstile_token || "");
    if (!tsToken) return jsonResp({ ok: false, error: "Verification token missing." }, 400);
    const verifyRes = await fetch("https://challenges.cloudflare.com/turnstile/v0/siteverify", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ secret: env.TURNSTILE_SECRET_KEY, response: tsToken }),
    });
    const verifyJson = await verifyRes.json();
    if (!verifyJson.success) {
      return jsonResp({ ok: false, error: "Bot verification failed." }, 403);
    }
  }

  const email = String(payload?.email || "").trim().toLowerCase();
  if (!EMAIL_RE.test(email) || email.length > 254) {
    return jsonResp({ ok: false, error: "Please enter a valid email address." }, 400);
  }

  const rawJurs = Array.isArray(payload?.jurisdiction_ids) ? payload.jurisdiction_ids : [];
  const jurisdictionIds = Array.from(
    new Set(
      rawJurs
        .map((x) => String(x || "").trim())
        .filter((x) => x.startsWith("ocd-division/") && x.length < 160)
    )
  ).slice(0, 25);

  if (jurisdictionIds.length === 0) {
    return jsonResp(
      { ok: false, error: "Select at least one Colorado jurisdiction to follow." },
      400
    );
  }

  const frequency = payload?.frequency === "before_vote" ? "before_vote" : "weekly";
  const jurNames = Array.isArray(payload?.jurisdiction_names)
    ? payload.jurisdiction_names.map((n) => String(n || "").slice(0, 80)).filter(Boolean)
    : [];

  try {
    await ensureSchema(env.SUBSCRIBERS_DB);

    const clientIp = request.headers.get("CF-Connecting-IP") || "unknown";
    const ipHash = await sha256Hex(`${clientIp}|${env.IP_HASH_SALT || "civicpulse"}`);
    const recent = await env.SUBSCRIBERS_DB.prepare(
      "SELECT COUNT(*) AS cnt FROM subscribe_rate_log WHERE ip_hash = ? AND created_at >= strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-1 hour')"
    )
      .bind(ipHash)
      .first();
    if (recent && Number(recent.cnt) >= 10) {
      return jsonResp({ ok: false, error: "Too many subscription requests. Please try again later." }, 429);
    }
    await env.SUBSCRIBERS_DB.prepare("INSERT INTO subscribe_rate_log (ip_hash) VALUES (?)")
      .bind(ipHash)
      .run();

    const existing = await env.SUBSCRIBERS_DB.prepare(
      "SELECT unsubscribe_token FROM subscribers WHERE email = ?"
    )
      .bind(email)
      .first();

    const token = existing?.unsubscribe_token || crypto.randomUUID();

    await env.SUBSCRIBERS_DB.prepare(
      `INSERT INTO subscribers (email, jurisdictions_json, frequency, unsubscribe_token, active, created_at, updated_at)
       VALUES (?, ?, ?, ?, 1, datetime('now'), datetime('now'))
       ON CONFLICT(email) DO UPDATE SET
         jurisdictions_json = excluded.jurisdictions_json,
         frequency = excluded.frequency,
         active = 1,
         updated_at = datetime('now')`
    )
      .bind(email, JSON.stringify(jurisdictionIds), frequency, token)
      .run();

    let confirmationSent = false;
    if (env.RESEND_API_KEY) {
      const origin = new URL(request.url).origin;
      const unsubUrl = `${origin}/api/unsubscribe?token=${encodeURIComponent(token)}`;
      const fromAddr = env.FROM_EMAIL || "CivicPulse Alerts <onboarding@resend.dev>";
      const listHtml = (jurNames.length ? jurNames : jurisdictionIds)
        .map((n) => `<li>${n.replace(/</g, "&lt;")}</li>`)
        .join("");

      try {
        const res = await fetch("https://api.resend.com/emails", {
          method: "POST",
          headers: {
            Authorization: `Bearer ${env.RESEND_API_KEY}`,
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            from: fromAddr,
            to: [email],
            subject: "You're subscribed to CivicPulse Colorado Alerts",
            headers: {
              "List-Unsubscribe": `<${unsubUrl}>`,
              "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
            },
            html: `
              <div style="font-family:system-ui,-apple-system,sans-serif;max-width:600px;margin:0 auto;color:#142834;background:#faf5eb;padding:24px;border-radius:12px;">
                <h2 style="margin:0 0 8px;color:#1b3b4e;">CivicPulse Email Alerts Active</h2>
                <p style="font-size:14px;line-height:1.5;">You will receive ${
                  frequency === "before_vote"
                    ? "upcoming agenda briefings before votes"
                    : "a weekly digest of upcoming agendas &amp; key roll-call votes"
                } for:</p>
                <ul style="font-size:14px;line-height:1.6;">${listHtml}</ul>
                <p style="font-size:13px;color:#366a8a;">
                  <a href="${origin}" style="color:#1b3b4e;font-weight:bold;">Open CivicPulse Explorer &rarr;</a>
                </p>
                <hr style="border:none;border-top:1px solid #d6c7ac;margin:20px 0;" />
                <p style="font-size:12px;color:#64748b;">
                  Free, nonpartisan Colorado public-record alerts.
                  <a href="${unsubUrl}" style="color:#c67749;">Unsubscribe in 1 click</a>.
                </p>
              </div>
            `,
          }),
        });
        confirmationSent = res.ok;
      } catch {
        // Subscription is already saved in D1 even if confirmation email is skipped
      }
    }

    return jsonResp({
      ok: true,
      updated: Boolean(existing),
      subscribed_count: jurisdictionIds.length,
      frequency,
      confirmation_sent: confirmationSent,
      message: existing
        ? `Updated your alert preferences for ${jurisdictionIds.length} jurisdiction${jurisdictionIds.length === 1 ? "" : "s"}.`
        : `Subscribed! You'll receive alerts for ${jurisdictionIds.length} jurisdiction${jurisdictionIds.length === 1 ? "" : "s"}.`,
    });
  } catch (err) {
    return jsonResp({ ok: false, error: `Could not save subscription: ${err.message}` }, 500);
  }
}
