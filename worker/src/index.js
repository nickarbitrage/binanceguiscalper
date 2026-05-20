/**
 * rascor license server — Cloudflare Worker.
 *
 * Public endpoints (clients):
 *   POST /api/v1/activate   { code, fingerprint, is_vm }
 *   POST /api/v1/heartbeat  { code, fingerprint }
 *   POST /api/v1/unban      { unban_code, current_code, fingerprint }
 *
 * Admin endpoints (require `Authorization: Bearer <ADMIN_TOKEN>`):
 *   POST /admin/codes/generate { type, count, note?, ttl_seconds? }
 *   GET  /admin/codes/list?type=...&status=...
 *   POST /admin/codes/ban      { code, reason? }
 *   POST /admin/codes/revoke   { code }
 *   POST /admin/codes/allow_vm { code, allow_vm }
 *   POST /admin/bans/clear     { code }     (clears bans for a given code)
 *   GET  /admin/stats
 *
 * Threat model: HTTPS pinned via Cloudflare, no master signing key on
 * client side, all state in D1.  A pirate cannot forge a code without the
 * D1 row.  Hardware fingerprint binding prevents code sharing.
 */

// -------- helpers ----------------------------------------------------------

function now() { return Math.floor(Date.now() / 1000); }

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "access-control-allow-origin": "*",
    },
  });
}

function bad(msg, status = 400, extra = {}) {
  return json({ ok: false, error: msg, ...extra }, status);
}

async function readJson(req) {
  try {
    return await req.json();
  } catch {
    return null;
  }
}

function requireAdmin(req, env) {
  const auth = req.headers.get("authorization") || "";
  const expected = `Bearer ${env.ADMIN_TOKEN || ""}`;
  if (!env.ADMIN_TOKEN || auth !== expected) return false;
  return true;
}

// Cryptographically random 4-char base32 group (using A-Z, 2-9, no 0/1/I/O
// to avoid visual confusion when users type a code).
const ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";

function randomGroup() {
  const buf = new Uint8Array(4);
  crypto.getRandomValues(buf);
  let s = "";
  for (let i = 0; i < 4; i++) s += ALPHABET[buf[i] % ALPHABET.length];
  return s;
}

function generateCode(prefix) {
  // Format:  D-AAAA-BBBB-CCCC-DDDD-EEEE
  // Total entropy: 20 chars * 5 bits = 100 bits.
  const groups = [randomGroup(), randomGroup(), randomGroup(), randomGroup(), randomGroup()];
  return `${prefix}-${groups.join("-")}`;
}

function typePrefix(t) {
  if (t === "daily")    return "D";
  if (t === "lifetime") return "L";
  if (t === "unban")    return "U";
  return null;
}

function validFp(fp) {
  // hardware_fp is 64 hex chars from SHA256
  return typeof fp === "string" && /^[a-f0-9]{64}$/.test(fp);
}

function validCode(code) {
  return typeof code === "string" && /^[DLU]-[A-Z2-9]{4}(-[A-Z2-9]{4}){4}$/.test(code);
}

// -------- public: activate ------------------------------------------------

async function handleActivate(req, env) {
  const body = await readJson(req);
  if (!body) return bad("invalid_json");
  const { code, fingerprint, is_vm } = body;
  if (!validCode(code))    return bad("bad_code_format");
  if (!validFp(fingerprint)) return bad("bad_fingerprint");

  const row = await env.DB.prepare(
    "SELECT code, type, status, hardware_fp, activated_at, expires_at, allow_vm FROM codes WHERE code = ?"
  ).bind(code).first();
  if (!row) return bad("code_not_found", 404);
  if (row.status === "revoked") return bad("code_revoked", 403);
  if (row.type === "unban")     return bad("unban_code_not_for_activation", 400,
                                            { hint: "use /api/v1/unban" });

  // Already activated on this fingerprint?
  if (row.hardware_fp && row.hardware_fp === fingerprint) {
    if (row.status === "active") {
      return await refreshExpiry(env, row, fingerprint, !!is_vm);
    }
    if (row.status === "expired") {
      return bad("code_expired", 403, { expires_at: row.expires_at });
    }
  }

  // Already activated on a DIFFERENT fingerprint — this is the piracy case.
  if (row.hardware_fp && row.hardware_fp !== fingerprint) {
    // Record the offending fingerprint as banned-against-this-code.
    await env.DB.prepare(
      "INSERT OR IGNORE INTO bans (hardware_fp, code, banned_at, reason) VALUES (?, ?, ?, ?)"
    ).bind(fingerprint, code, now(), "fingerprint_mismatch_on_activate").run();
    return bad("code_bound_to_other_hardware", 403);
  }

  // First activation.
  if (row.allow_vm !== 1 && is_vm) {
    // Per the policy: VM detection blocks activation unless allow_vm is set.
    return bad("vm_detected", 403,
               { hint: "ask the bot vendor to enable VM mode for this code" });
  }

  const ttl = row.type === "daily" ? Number(env.DAILY_TTL_SECONDS || 86400) : null;
  const activated = now();
  const expires = ttl ? activated + ttl : null;

  await env.DB.prepare(
    "UPDATE codes SET status='active', hardware_fp=?, activated_at=?, expires_at=? WHERE code=?"
  ).bind(fingerprint, activated, expires, code).run();

  await env.DB.prepare(
    "INSERT OR REPLACE INTO heartbeats (code, last_seen, ip, user_agent, is_vm) VALUES (?,?,?,?,?)"
  ).bind(code, activated, req.headers.get("cf-connecting-ip") || "",
         req.headers.get("user-agent") || "", is_vm ? 1 : 0).run();

  return json({
    ok: true,
    code,
    type: row.type,
    activated_at: activated,
    expires_at: expires,
    allow_vm: row.allow_vm === 1,
  });
}

async function refreshExpiry(env, row, fingerprint, isVm) {
  // For active codes hitting /activate again (e.g. re-install on same HW)
  // we just return current state.
  await env.DB.prepare(
    "INSERT OR REPLACE INTO heartbeats (code, last_seen, ip, user_agent, is_vm) VALUES (?,?,?,?,?)"
  ).bind(row.code, now(), "", "", isVm ? 1 : 0).run();

  // Auto-expire daily codes silently if past expiry.
  if (row.type === "daily" && row.expires_at && row.expires_at < now()) {
    await env.DB.prepare("UPDATE codes SET status='expired' WHERE code=?").bind(row.code).run();
    return bad("code_expired", 403, { expires_at: row.expires_at });
  }

  return json({
    ok: true,
    code: row.code,
    type: row.type,
    activated_at: row.activated_at,
    expires_at: row.expires_at,
    allow_vm: row.allow_vm === 1,
  });
}

// -------- public: heartbeat -----------------------------------------------

async function handleHeartbeat(req, env) {
  const body = await readJson(req);
  if (!body) return bad("invalid_json");
  const { code, fingerprint } = body;
  if (!validCode(code))    return bad("bad_code_format");
  if (!validFp(fingerprint)) return bad("bad_fingerprint");

  const row = await env.DB.prepare(
    "SELECT code, type, status, hardware_fp, expires_at FROM codes WHERE code = ?"
  ).bind(code).first();
  if (!row) return bad("code_not_found", 404);

  // Check banlist first.
  const banned = await env.DB.prepare(
    "SELECT banned_at, reason FROM bans WHERE hardware_fp=? AND code=?"
  ).bind(fingerprint, code).first();
  if (banned) return bad("banned", 403, { reason: banned.reason });

  if (row.status === "revoked") return bad("code_revoked", 403);
  if (row.status !== "active")  return bad("code_not_active", 403,
                                            { status: row.status });
  if (row.hardware_fp !== fingerprint) {
    // Record offending fingerprint.
    await env.DB.prepare(
      "INSERT OR IGNORE INTO bans (hardware_fp, code, banned_at, reason) VALUES (?, ?, ?, ?)"
    ).bind(fingerprint, code, now(), "fingerprint_mismatch_on_heartbeat").run();
    return bad("hardware_mismatch", 403);
  }
  if (row.type === "daily" && row.expires_at && row.expires_at < now()) {
    await env.DB.prepare("UPDATE codes SET status='expired' WHERE code=?").bind(code).run();
    return bad("code_expired", 403, { expires_at: row.expires_at });
  }

  await env.DB.prepare(
    "UPDATE heartbeats SET last_seen=?, ip=? WHERE code=?"
  ).bind(now(), req.headers.get("cf-connecting-ip") || "", code).run();

  return json({ ok: true, code, expires_at: row.expires_at, type: row.type });
}

// -------- public: unban ----------------------------------------------------

async function handleUnban(req, env) {
  const body = await readJson(req);
  if (!body) return bad("invalid_json");
  const { unban_code, current_code, fingerprint } = body;
  if (!validCode(unban_code))   return bad("bad_unban_code");
  if (!validCode(current_code)) return bad("bad_current_code");
  if (!validFp(fingerprint))    return bad("bad_fingerprint");

  const u = await env.DB.prepare(
    "SELECT code, type, status FROM codes WHERE code = ?"
  ).bind(unban_code).first();
  if (!u)                       return bad("unban_code_not_found", 404);
  if (u.type !== "unban")       return bad("not_an_unban_code", 400);
  if (u.status !== "unused")    return bad("unban_code_already_used", 400);

  // Confirm there's an actual ban to clear for (current_code, fingerprint).
  const ban = await env.DB.prepare(
    "SELECT 1 FROM bans WHERE hardware_fp=? AND code=?"
  ).bind(fingerprint, current_code).first();
  if (!ban) return bad("no_ban_for_this_hardware_and_code", 400);

  // Consume the unban code and clear the ban.
  await env.DB.batch([
    env.DB.prepare("UPDATE codes SET status='used', activated_at=?, hardware_fp=? WHERE code=?")
      .bind(now(), fingerprint, unban_code),
    env.DB.prepare("DELETE FROM bans WHERE hardware_fp=? AND code=?")
      .bind(fingerprint, current_code),
  ]);
  return json({ ok: true, unban_code, cleared_for_code: current_code });
}

// -------- admin -----------------------------------------------------------

async function handleAdminGenerate(req, env) {
  const body = await readJson(req);
  if (!body) return bad("invalid_json");
  const type = body.type;
  const count = Number(body.count || 0);
  const note = body.note || null;
  const ttl  = body.ttl_seconds != null ? Number(body.ttl_seconds) : null;
  const prefix = typePrefix(type);
  if (!prefix)                  return bad("bad_type", 400,
                                            { allowed: ["daily","lifetime","unban"] });
  if (count < 1 || count > 50000) return bad("count_out_of_range");

  const created = now();
  const codes = [];
  // D1 batch limit: be safe with chunks of ~200.
  const CHUNK = 200;
  for (let i = 0; i < count; i += CHUNK) {
    const stmts = [];
    for (let j = i; j < Math.min(i + CHUNK, count); j++) {
      const c = generateCode(prefix);
      codes.push(c);
      stmts.push(env.DB.prepare(
        "INSERT INTO codes (code, type, status, expires_at, note, created_at) " +
        "VALUES (?, ?, 'unused', NULL, ?, ?)"
      ).bind(c, type, note, created));
    }
    await env.DB.batch(stmts);
  }
  return json({ ok: true, type, count: codes.length, codes });
}

async function handleAdminList(req, env) {
  const url = new URL(req.url);
  const type = url.searchParams.get("type");
  const status = url.searchParams.get("status");
  const limit = Math.min(5000, Number(url.searchParams.get("limit") || 1000));
  const offset = Math.max(0, Number(url.searchParams.get("offset") || 0));
  let sql = "SELECT code, type, status, hardware_fp, activated_at, expires_at, allow_vm, note FROM codes";
  const filters = [];
  const params = [];
  if (type)   { filters.push("type=?");   params.push(type); }
  if (status) { filters.push("status=?"); params.push(status); }
  if (filters.length) sql += " WHERE " + filters.join(" AND ");
  sql += " ORDER BY created_at DESC LIMIT ? OFFSET ?";
  params.push(limit, offset);
  const result = await env.DB.prepare(sql).bind(...params).all();
  return json({ ok: true, rows: result.results || [] });
}

async function handleAdminBan(req, env) {
  const body = await readJson(req);
  if (!body) return bad("invalid_json");
  const code = body.code;
  if (!validCode(code)) return bad("bad_code_format");
  await env.DB.prepare("UPDATE codes SET status='revoked' WHERE code=?").bind(code).run();
  return json({ ok: true, code, new_status: "revoked" });
}

async function handleAdminRevoke(req, env) {
  return handleAdminBan(req, env);  // alias
}

async function handleAdminAllowVm(req, env) {
  const body = await readJson(req);
  if (!body) return bad("invalid_json");
  const { code, allow_vm } = body;
  if (!validCode(code)) return bad("bad_code_format");
  await env.DB.prepare("UPDATE codes SET allow_vm=? WHERE code=?")
    .bind(allow_vm ? 1 : 0, code).run();
  return json({ ok: true, code, allow_vm: !!allow_vm });
}

async function handleAdminBansClear(req, env) {
  const body = await readJson(req);
  if (!body) return bad("invalid_json");
  const code = body.code;
  if (!validCode(code)) return bad("bad_code_format");
  const r = await env.DB.prepare("DELETE FROM bans WHERE code=?").bind(code).run();
  return json({ ok: true, code, deleted: r.meta?.changes ?? 0 });
}

async function handleAdminStats(_req, env) {
  const stats = await env.DB.prepare(`
    SELECT type, status, COUNT(*) AS n FROM codes GROUP BY type, status
  `).all();
  const bans = await env.DB.prepare("SELECT COUNT(*) AS n FROM bans").first();
  const hb = await env.DB.prepare(
    "SELECT COUNT(*) AS n FROM heartbeats WHERE last_seen > ?"
  ).bind(now() - 600).first();  // active in last 10 min
  return json({
    ok: true,
    by_type_status: stats.results || [],
    bans_total: bans?.n ?? 0,
    active_now: hb?.n ?? 0,
  });
}

// -------- router -----------------------------------------------------------

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    const path = url.pathname;
    const method = req.method.toUpperCase();

    // CORS preflight
    if (method === "OPTIONS") {
      return new Response(null, {
        status: 204,
        headers: {
          "access-control-allow-origin": "*",
          "access-control-allow-methods": "POST, GET, OPTIONS",
          "access-control-allow-headers": "content-type, authorization",
          "access-control-max-age": "86400",
        },
      });
    }

    // Public endpoints
    if (method === "POST" && path === "/api/v1/activate")  return handleActivate(req, env);
    if (method === "POST" && path === "/api/v1/heartbeat") return handleHeartbeat(req, env);
    if (method === "POST" && path === "/api/v1/unban")     return handleUnban(req, env);

    // Admin endpoints
    const isAdmin = path.startsWith("/admin/");
    if (isAdmin) {
      if (!requireAdmin(req, env)) return bad("unauthorized", 401);
      if (method === "POST" && path === "/admin/codes/generate")  return handleAdminGenerate(req, env);
      if (method === "GET"  && path === "/admin/codes/list")      return handleAdminList(req, env);
      if (method === "POST" && path === "/admin/codes/ban")       return handleAdminBan(req, env);
      if (method === "POST" && path === "/admin/codes/revoke")    return handleAdminRevoke(req, env);
      if (method === "POST" && path === "/admin/codes/allow_vm")  return handleAdminAllowVm(req, env);
      if (method === "POST" && path === "/admin/bans/clear")      return handleAdminBansClear(req, env);
      if (method === "GET"  && path === "/admin/stats")           return handleAdminStats(req, env);
    }

    if (path === "/" || path === "/healthz") {
      return json({ ok: true, service: env.SERVICE_NAME || "rascor-license" });
    }
    return bad("not_found", 404);
  },
};
