/**
 * Cloudflare Pages Function: GET & POST /api/unsubscribe?token=...
 * Supports both browser 1-click links and Gmail/Yahoo RFC 8058 One-Click POST.
 */

function renderHtml(title, message, origin) {
  return new Response(
    `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>${title} — CivicPulse</title>
</head>
<body style="font-family:system-ui,-apple-system,sans-serif;background:#faf5eb;color:#142834;margin:0;padding:40px 16px;">
  <div style="max-width:480px;margin:0 auto;background:#ffffff;border:1px solid #d6c7ac;border-radius:16px;padding:28px;">
    <div style="font-weight:700;font-size:12px;letter-spacing:0.08em;text-transform:uppercase;color:#366a8a;">CivicPulse Alerts</div>
    <h1 style="margin:8px 0 12px;font-size:22px;color:#1b3b4e;">${title}</h1>
    <p style="font-size:14px;line-height:1.6;color:#334155;">${message}</p>
    <p style="margin-top:20px;">
      <a href="${origin}" style="display:inline-block;padding:10px 16px;border-radius:10px;background:#1b3b4e;color:#faf5eb;text-decoration:none;font-size:13px;font-weight:600;">Return to CivicPulse</a>
    </p>
  </div>
</body>
</html>`,
    { status: 200, headers: { "Content-Type": "text/html; charset=utf-8" } }
  );
}

async function deactivateToken(env, token) {
  if (!env.SUBSCRIBERS_DB || !token) return false;
  const res = await env.SUBSCRIBERS_DB.prepare(
    "UPDATE subscribers SET active = 0, updated_at = datetime('now') WHERE unsubscribe_token = ?"
  )
    .bind(token)
    .run();
  return Boolean(res?.meta?.changes > 0);
}

export async function onRequestGet(context) {
  const url = new URL(context.request.url);
  const token = (url.searchParams.get("token") || "").trim();
  if (!token) {
    return renderHtml("Invalid Unsubscribe Link", "No unsubscribe token was provided.", url.origin);
  }
  await deactivateToken(context.env, token);
  return renderHtml(
    "You Are Unsubscribed",
    "You have been removed from CivicPulse email alerts. You can re-subscribe anytime from the CivicPulse Explorer.",
    url.origin
  );
}

export async function onRequestPost(context) {
  const url = new URL(context.request.url);
  const token = (url.searchParams.get("token") || "").trim();
  await deactivateToken(context.env, token);
  return new Response(JSON.stringify({ ok: true, unsubscribed: true }), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}
