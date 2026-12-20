// PCMCP usage reports: ingest (POST /v1/events), private stats (GET /v1/stats) and an empty dashboard page (GET /dash).
// Blueprint BP-1.8 §4–§5. Stores no IP, country or header; reads the IP only in memory as the rate-limit key.
// This file deliberately contains no logging calls (R7, I6).
import { DASH_HTML, DASH_JS } from "./dash";

export interface Env {
	DB: D1Database;
	INGEST_LIMIT: RateLimit;
	STATS_LIMIT: RateLimit;
	INGEST_TOKEN?: string;
	DASH_KEY?: string;
}

const MAX_BODY = 8192;
const UUID_RE = /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;
const INSTALL_RE = /^[0-9a-f]{32}$/;
const DAY_RE = /^\d{4}-\d{2}-\d{2}$/;
const TS_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?(Z|[+-]\d{2}:\d{2})?$/;
const VERSION_RE = /^\d+\.\d+\.\d+([a-z0-9.+-]{0,20})?$/;
const PY_RE = /^3\.\d{1,2}$/;
const KEY_RE = /^[a-z][a-z0-9_-]{0,30}$/;
const SOURCE_RE = /^direct_(vcs|archive):(github\.com|codeload\.github\.com|gitlab\.com|files\.pythonhosted\.org|pypi\.org|other_host)$/;
const OS = new Set(["Darwin", "Linux", "Windows", "other"]);
const SURFACES = new Set(["cli", "mcp_stdio", "mcp_http", "dashboard"]);
const INSTALLERS = new Set(["pip", "uv", "pipx", "poetry", "conda", "mamba", "pdm", "hatch", "rye", "other", "unknown"]);
const SOURCES = new Set(["unknown", "local_editable", "local_file", "not_installed_or_unreadable"]);
const EVENT_KEYS = ["event", "uuid", "distinct_id", "day", "timestamp", "properties"];
const COMMON_PROPS = ["pcmcp_version", "python_minor", "os_family", "surface", "ci"];
const FIRST_PROPS = new Set([...COMMON_PROPS, "installer", "install_source"]);
const DAY_PROPS = new Set([...COMMON_PROPS, "command_counts", "tool_counts", "error_counts", "ok", "error"]);
const EXCLUDED_SOURCES = "('local_editable','local_file','not_installed_or_unreadable')";

const json = (status: number, body: unknown, extra: Record<string, string> = {}) =>
	new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...extra } });
const err = (status: number, code: string) => json(status, { error: code });

class Bad extends Error {
	constructor(public code: string) {
		super(code);
	}
}

async function sameSecret(given: string | null, secret: string | undefined): Promise<boolean> {
	// Constant-time: compare SHA-256 digests of equal length, so neither length nor content leaks through timing.
	if (!secret || given === null) return false;
	const enc = new TextEncoder();
	const [a, b] = await Promise.all([
		crypto.subtle.digest("SHA-256", enc.encode(given)),
		crypto.subtle.digest("SHA-256", enc.encode(secret)),
	]);
	return crypto.subtle.timingSafeEqual(a, b);
}

const clientIp = (req: Request) => req.headers.get("CF-Connecting-IP") ?? "";

function utcDay(offsetDays: number, now = Date.now()): string {
	return new Date(now + offsetDays * 86400000).toISOString().slice(0, 10);
}

function isRealDay(s: string): boolean {
	if (!DAY_RE.test(s)) return false;
	const d = new Date(s + "T00:00:00Z");
	return !Number.isNaN(d.getTime()) && d.toISOString().slice(0, 10) === s;
}

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);
const isCount = (v: unknown) => typeof v === "number" && Number.isInteger(v) && v >= 0 && v <= 100000;

function checkMap(name: string, v: unknown): Record<string, number> {
	if (!isObj(v)) throw new Bad("bad_value:" + name);
	const keys = Object.keys(v);
	if (keys.length > 32) throw new Bad("bad_value:" + name);
	for (const k of keys) if (!KEY_RE.test(k) || !isCount(v[k])) throw new Bad("bad_value:" + name);
	return v as Record<string, number>;
}

type Row = {
	uuid: string; kind: "first" | "day"; install_id: string; day: string; version: string; python: string | null; os: string;
	surface: string | null; installer: string | null; install_source: string | null; ci: number; ok: number; err: number; counts_json: string;
};

// §5.2 step 5: shape (keys only). Unknown key anywhere → bad_field:<name>.
function checkShape(body: unknown): Record<string, unknown> {
	if (!isObj(body)) throw new Bad("bad_json");
	for (const k of Object.keys(body)) if (k !== "batch") throw new Bad("bad_field:" + k);
	const batch = body.batch;
	if (!Array.isArray(batch) || batch.length !== 1 || !isObj(batch[0])) throw new Bad("bad_value:batch");
	const ev = batch[0];
	for (const k of Object.keys(ev)) if (!EVENT_KEYS.includes(k)) throw new Bad("bad_field:" + k);
	for (const k of EVENT_KEYS) if (!(k in ev)) throw new Bad("bad_value:" + k);
	if (ev.event !== "pcmcp_first_report" && ev.event !== "pcmcp_active_day") throw new Bad("bad_value:event");
	if (!isObj(ev.properties)) throw new Bad("bad_value:properties");
	const allowed = ev.event === "pcmcp_first_report" ? FIRST_PROPS : DAY_PROPS;
	for (const k of Object.keys(ev.properties)) if (!allowed.has(k)) throw new Bad("bad_field:" + k);
	return ev;
}

// §5.2 step 6: values (§4.1 table), building the row from the allowlist only.
function checkValues(ev: Record<string, unknown>, now = Date.now()): Row {
	const p = ev.properties as Record<string, unknown>;
	const kind = ev.event === "pcmcp_first_report" ? "first" : "day";
	if (typeof ev.uuid !== "string" || !UUID_RE.test(ev.uuid)) throw new Bad("bad_value:uuid");
	if (typeof ev.distinct_id !== "string" || !INSTALL_RE.test(ev.distinct_id)) throw new Bad("bad_value:distinct_id");
	if (typeof ev.day !== "string" || !isRealDay(ev.day) || ev.day < utcDay(-60, now) || ev.day > utcDay(1, now)) throw new Bad("bad_value:day");
	if (typeof ev.timestamp !== "string" || ev.timestamp.length > 40 || !TS_RE.test(ev.timestamp)) throw new Bad("bad_value:timestamp");
	const v = p.pcmcp_version;
	if (typeof v !== "string" || !(v === "unknown" || VERSION_RE.test(v))) throw new Bad("bad_value:pcmcp_version");
	if ("python_minor" in p && (typeof p.python_minor !== "string" || !PY_RE.test(p.python_minor))) throw new Bad("bad_value:python_minor");
	if (typeof p.os_family !== "string" || !OS.has(p.os_family)) throw new Bad("bad_value:os_family");
	if ("surface" in p && (typeof p.surface !== "string" || !SURFACES.has(p.surface))) throw new Bad("bad_value:surface");
	if ("ci" in p && typeof p.ci !== "boolean") throw new Bad("bad_value:ci");
	const row: Row = {
		uuid: ev.uuid.toLowerCase(), kind, install_id: ev.distinct_id, day: ev.day, version: v,
		python: (p.python_minor as string | undefined) ?? null, os: p.os_family, surface: (p.surface as string | undefined) ?? null,
		installer: null, install_source: null, ci: p.ci === true ? 1 : 0, ok: 0, err: 0, counts_json: "{}",
	};
	if (kind === "first") {
		if ("installer" in p && (typeof p.installer !== "string" || !INSTALLERS.has(p.installer))) throw new Bad("bad_value:installer");
		const s = p.install_source;
		if ("install_source" in p && (typeof s !== "string" || !(SOURCES.has(s) || SOURCE_RE.test(s)))) throw new Bad("bad_value:install_source");
		row.installer = (p.installer as string | undefined) ?? null;
		row.install_source = (s as string | undefined) ?? null;
	} else {
		const commands = "command_counts" in p ? checkMap("command_counts", p.command_counts) : {};
		const tools = "tool_counts" in p ? checkMap("tool_counts", p.tool_counts) : {};
		const errors = "error_counts" in p ? checkMap("error_counts", p.error_counts) : {};
		if ("ok" in p && !isCount(p.ok)) throw new Bad("bad_value:ok");
		if ("error" in p && !isCount(p.error)) throw new Bad("bad_value:error");
		row.ok = (p.ok as number | undefined) ?? 0;
		row.err = (p.error as number | undefined) ?? 0;
		row.counts_json = JSON.stringify({ commands, tools, errors });
	}
	return row;
}

const INSERT_SQL =
	"INSERT INTO events (uuid, kind, install_id, day, version, python, os, surface, installer, install_source, ci, ok, err, counts_json, source, received_at) " +
	"VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, 'live', ?15) ON CONFLICT(uuid) DO NOTHING";

async function ingest(req: Request, env: Env): Promise<Response> {
	// 2. size (header first, then the bytes actually read)
	const cl = req.headers.get("Content-Length");
	if (cl === null || !/^\d+$/.test(cl) || Number(cl) > MAX_BODY) return err(413, "too_big");
	const buf = await req.arrayBuffer();
	if (buf.byteLength > MAX_BODY) return err(413, "too_big");
	// 3. token
	const auth = req.headers.get("Authorization");
	const token = auth && auth.startsWith("Bearer ") ? auth.slice(7) : null;
	if (!(await sameSecret(token, env.INGEST_TOKEN))) return err(401, "bad_token");
	// 4. rate limit, keyed by the raw IP in memory only
	if (!(await env.INGEST_LIMIT.limit({ key: clientIp(req) })).success) return err(429, "rate_limited");
	// 5–6. JSON, shape, values
	let row: Row;
	try {
		let body: unknown;
		try {
			body = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(buf));
		} catch {
			throw new Bad("bad_json");
		}
		row = checkValues(checkShape(body));
	} catch (e) {
		if (e instanceof Bad) return err(400, e.code);
		throw e;
	}
	// 7. one statement; nothing written before it
	try {
		await env.DB.prepare(INSERT_SQL)
			.bind(row.uuid, row.kind, row.install_id, row.day, row.version, row.python, row.os, row.surface, row.installer,
				row.install_source, row.ci, row.ok, row.err, row.counts_json, Math.floor(Date.now() / 1000))
			.run();
	} catch {
		return err(503, "db_unavailable");
	}
	return json(200, { results: { [row.uuid]: { result: "ok" } } });
}

// ---------- stats (§5.3) ----------
type StatRow = { install_id: string; kind: string; day: string; version: string; os: string; ci: number; counts_json: string; received_at: number; uuid: string };

function addInto(into: Record<string, number>, from: unknown) {
	if (!isObj(from)) return;
	for (const [k, v] of Object.entries(from)) if (typeof v === "number") into[k] = (into[k] ?? 0) + v;
}

function sortedMap(m: Record<string, number>): Record<string, number> {
	return Object.fromEntries(Object.entries(m).sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0)));
}

async function computeStats(db: D1Database, range: number, hideCi: boolean, now = Date.now()) {
	const end = utcDay(0, now);
	const start = utcDay(-(range - 1), now);
	const keep = `substr(install_id, 1, 12) != 'pcmcp-proof-' AND install_id NOT IN (SELECT install_id FROM events WHERE kind = 'first' AND install_source IN ${EXCLUDED_SOURCES})`;
	const ciFilter = hideCi ? " AND ci = 0" : "";
	const [firsts, rows] = await db.batch([
		db.prepare(`SELECT install_id, MIN(day) AS f FROM events WHERE ${keep}${ciFilter} GROUP BY install_id`),
		db.prepare(`SELECT install_id, kind, day, version, os, ci, counts_json, received_at, uuid FROM events WHERE day BETWEEN ?1 AND ?2 AND ${keep}`).bind(start, end),
	]);
	const rowsRead = (firsts.meta?.rows_read ?? 0) + (rows.meta?.rows_read ?? 0);
	const first = new Map<string, string>();
	for (const r of firsts.results as { install_id: string; f: string }[]) first.set(r.install_id, r.f);

	const all = rows.results as StatRow[];
	const hiddenCi = hideCi ? new Set(all.filter((r) => r.ci === 1).map((r) => r.install_id)).size : 0;
	const kept = hideCi ? all.filter((r) => r.ci === 0) : all;

	const activeByDay = new Map<string, Set<string>>();
	const activeDays = new Map<string, Set<string>>();
	const tools: Record<string, number> = {}, errors: Record<string, number> = {}, commands: Record<string, number> = {};
	const latest = new Map<string, StatRow>();
	for (const r of kept) {
		if (r.kind === "day") {
			if (!activeByDay.has(r.day)) activeByDay.set(r.day, new Set());
			activeByDay.get(r.day)!.add(r.install_id);
			if (!activeDays.has(r.install_id)) activeDays.set(r.install_id, new Set());
			activeDays.get(r.install_id)!.add(r.day);
			let c: Record<string, unknown> = {};
			try {
				c = JSON.parse(r.counts_json);
			} catch {
				c = {};
			}
			addInto(commands, c.commands);
			addInto(tools, c.tools);
			addInto(errors, c.errors);
		}
		const cur = latest.get(r.install_id);
		if (!cur || laterThan(r, cur)) latest.set(r.install_id, r);
	}

	const newByDay = new Map<string, number>();
	let total = 0;
	for (const f of first.values()) {
		if (f <= end) total++;
		newByDay.set(f, (newByDay.get(f) ?? 0) + 1);
	}
	const days = [];
	for (let i = range - 1; i >= 0; i--) {
		const d = utcDay(-i, now);
		const act = activeByDay.get(d) ?? new Set<string>();
		let returning = 0;
		for (const id of act) if ((first.get(id) ?? d) < d) returning++;
		days.push({ day: d, active: act.size, new: newByDay.get(d) ?? 0, returning });
	}
	const frequency: Record<string, number> = { "1": 0, "2-3": 0, "4-7": 0, "8+": 0 };
	for (const set of activeDays.values()) {
		const n = set.size;
		frequency[n === 1 ? "1" : n <= 3 ? "2-3" : n <= 7 ? "4-7" : "8+"]++;
	}
	const versions: Record<string, number> = {}, os: Record<string, number> = {};
	for (const r of latest.values()) {
		versions[r.version] = (versions[r.version] ?? 0) + 1;
		os[r.os] = (os[r.os] ?? 0) + 1;
	}
	const stats = {
		range, hide_ci: hideCi, generated_at: new Date(now).toISOString().slice(0, 19) + "Z",
		days, total_installs: total, hidden_ci_installs: hiddenCi, frequency,
		tools: sortedMap(tools), errors: sortedMap(errors), commands: sortedMap(commands), versions: sortedMap(versions), os: sortedMap(os),
	};
	return { stats, rowsRead };
}

function laterThan(a: StatRow, b: StatRow): boolean {
	// Latest row in range: later day, then later received_at, then larger uuid (UUIDv7 sorts by time).
	if (a.day !== b.day) return a.day > b.day;
	if (a.received_at !== b.received_at) return a.received_at > b.received_at;
	return a.uuid > b.uuid;
}

async function stats(req: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
	const url = new URL(req.url);
	const rangeRaw = url.searchParams.get("range") ?? "30";
	const ciRaw = url.searchParams.get("hide_ci") ?? "1";
	if (!["7", "30", "90"].includes(rangeRaw)) return err(400, "bad_param:range");
	if (!["0", "1"].includes(ciRaw)) return err(400, "bad_param:hide_ci");
	if (!(await sameSecret(req.headers.get("X-Dash-Key"), env.DASH_KEY))) {
		await new Promise((r) => setTimeout(r, 1000));
		return err(401, "bad_key");
	}
	if (!(await env.STATS_LIMIT.limit({ key: clientIp(req) })).success) return err(429, "rate_limited");
	const cacheKey = new Request(`https://pcmcp-analytics.cache/v1/stats?range=${rangeRaw}&hide_ci=${ciRaw}`);
	const cache = caches.default;
	const hit = await cache.match(cacheKey);
	if (hit) return json(200, await hit.json(), { "Cache-Control": "no-store" });
	let body;
	try {
		body = (await computeStats(env.DB, Number(rangeRaw), ciRaw === "1")).stats;
	} catch {
		return err(503, "db_unavailable");
	}
	ctx.waitUntil(cache.put(cacheKey, json(200, body, { "Cache-Control": "max-age=600" })));
	return json(200, body, { "Cache-Control": "no-store" });
}

const PAGE_HEADERS = {
	"Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'",
	"Cache-Control": "no-store",
};

export default {
	async fetch(req: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
		const { pathname } = new URL(req.url);
		if (req.method === "POST" && pathname === "/v1/events") return ingest(req, env);
		if (req.method === "GET" && pathname === "/v1/stats") return stats(req, env, ctx);
		if (req.method === "GET" && pathname === "/dash")
			return new Response(DASH_HTML, { headers: { "Content-Type": "text/html; charset=utf-8", ...PAGE_HEADERS } });
		if (req.method === "GET" && pathname === "/dash.js")
			return new Response(DASH_JS, { headers: { "Content-Type": "text/javascript; charset=utf-8", ...PAGE_HEADERS } });
		return err(404, "bad_method");
	},
} satisfies ExportedHandler<Env>;
