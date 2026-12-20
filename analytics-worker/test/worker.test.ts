// Worker tests for BP-1.8 §6 step 3: every §5.1 reply, every §5.2 check in order, §13 E1–E5, duplicates, stats auth, /dash.
import { env, exports } from "cloudflare:workers";
import { describe, expect, it } from "vitest";
import indexSrc from "../src/index.ts?raw";
import dashSrc from "../src/dash.ts?raw";

const TOKEN = "local-dev-token";
const KEY = "local-dev-dash-key";
const worker = (exports as any).default as Fetcher;
let ipN = 0;
const freshIp = () => { ipN++; return `10.${(ipN >> 16) & 255}.${(ipN >> 8) & 255}.${ipN & 255}`; };
const day = (off: number) => new Date(Date.now() + off * 86400000).toISOString().slice(0, 10);
const hex32 = () => crypto.randomUUID().replace(/-/g, "");

function e1Body(uuid = crypto.randomUUID()) {
	return {
		batch: [{
			event: "pcmcp_active_day", uuid, distinct_id: "9f86d081884c7d659a2feaa0c55ad015", day: day(0),
			timestamp: day(0) + "T14:02:11.120000+00:00",
			properties: {
				pcmcp_version: "1.6.0", python_minor: "3.12", os_family: "Darwin", surface: "mcp_stdio", ci: false,
				command_counts: { mcp_tool: 3, status: 1 }, ok: 3, error: 1,
				tool_counts: { swarm_status: 2, swarm_scan: 1 }, error_counts: { swarm_scan: 1 },
			},
		}],
	} as any;
}

function firstBody(uuid = crypto.randomUUID()) {
	return {
		batch: [{
			event: "pcmcp_first_report", uuid, distinct_id: hex32(), day: day(0), timestamp: new Date().toISOString(),
			properties: { pcmcp_version: "1.6.0", python_minor: "3.12", os_family: "Linux", installer: "pip", install_source: "unknown", ci: false },
		}],
	} as any;
}

type PostOpts = { token?: string | null; ip?: string; raw?: BodyInit; method?: string; path?: string; headers?: Record<string, string> };
function post(body: unknown, o: PostOpts = {}) {
	const headers: Record<string, string> = { "Content-Type": "application/json", "CF-Connecting-IP": o.ip ?? freshIp(), ...(o.headers ?? {}) };
	if (o.token !== null) headers.Authorization = "Bearer " + (o.token ?? TOKEN);
	return worker.fetch("https://pcmcp-analytics.test" + (o.path ?? "/v1/events"), {
		method: o.method ?? "POST", headers, body: o.raw !== undefined ? o.raw : JSON.stringify(body),
	});
}
const rows = async () => (await env.DB.prepare("SELECT * FROM events ORDER BY uuid").all()).results as any[];
const count = async () => (await rows()).length;

async function clearStatsCache() {
	for (const r of ["7", "30", "90"]) for (const c of ["0", "1"])
		await caches.default.delete(`https://pcmcp-analytics.cache/v1/stats?range=${r}&hide_ci=${c}`);
}
async function getStats(q = "", key: string | null = KEY, ip = freshIp()) {
	const headers: Record<string, string> = { "CF-Connecting-IP": ip };
	if (key !== null) headers["X-Dash-Key"] = key;
	return worker.fetch("https://pcmcp-analytics.test/v1/stats" + q, { headers });
}
async function insertRow(r: { id: string; kind: "first" | "day"; day: string; ci?: number; src?: string | null; version?: string; os?: string; counts?: string }) {
	await env.DB.prepare(
		"INSERT INTO events (uuid, kind, install_id, day, version, os, install_source, ci, counts_json, received_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
	).bind(crypto.randomUUID(), r.kind, r.id, r.day, r.version ?? "1.6.0", r.os ?? "Linux", r.src ?? null, r.ci ?? 0, r.counts ?? "{}", 1).run();
}

describe("§5.1 replies", () => {
	it("stored → 200 ok keyed by lower-case uuid", async () => {
		const u = crypto.randomUUID();
		const r = await post(e1Body(u));
		expect(r.status).toBe(200);
		expect(await r.json()).toEqual({ results: { [u]: { result: "ok" } } });
		expect(await count()).toBe(1);
	});
	it("uuid already stored → 200 ok, still 1 row", async () => {
		const u = crypto.randomUUID();
		const a = await post(e1Body(u));
		const b = await post(e1Body(u));
		expect([a.status, b.status]).toEqual([200, 200]);
		expect(await b.json()).toEqual({ results: { [u]: { result: "ok" } } });
		expect(await count()).toBe(1);
	});
	it("wrong method or path → 404 bad_method", async () => {
		for (const [m, p] of [["GET", "/v1/events"], ["POST", "/v1/event"], ["PUT", "/v1/events"], ["POST", "/"]]) {
			const r = await post(m === "GET" ? undefined : e1Body(), { method: m, path: p, raw: m === "GET" ? null as any : undefined });
			expect(r.status).toBe(404);
			expect(await r.json()).toEqual({ error: "bad_method" });
		}
		expect(await count()).toBe(0);
	});
	it("body too big → 413 too_big", async () => {
		const r = await post(null, { raw: "x".repeat(8193) });
		expect(r.status).toBe(413);
		expect(await r.json()).toEqual({ error: "too_big" });
	});
	it("wrong or missing token → 401 bad_token", async () => {
		for (const t of ["nope", "", null]) {
			const r = await post(e1Body(), { token: t as any });
			expect(r.status).toBe(401);
			expect(await r.json()).toEqual({ error: "bad_token" });
		}
		expect(await count()).toBe(0);
	});
	it("bad JSON / field / value → 400", async () => {
		const bj = await post(null, { raw: "{not json" });
		expect(bj.status).toBe(400);
		expect(await bj.json()).toEqual({ error: "bad_json" });
		const b = e1Body(); b.batch[0].properties.extra = 1;
		expect(await (await post(b)).json()).toEqual({ error: "bad_field:extra" });
		const v = e1Body(); v.batch[0].properties.os_family = "Plan9";
		expect(await (await post(v)).json()).toEqual({ error: "bad_value:os_family" });
		expect(await count()).toBe(0);
	});
	it("rate limited → 429 rate_limited after 60 requests a minute from one IP", async () => {
		const ip = freshIp();
		const u = crypto.randomUUID();
		const codes: number[] = [];
		for (let i = 0; i < 61; i++) codes.push((await post(e1Body(u), { ip })).status);
		expect(codes.slice(0, 60).every((c) => c === 200)).toBe(true);
		expect(codes[60]).toBe(429);
		const r = await post(e1Body(u), { ip });
		expect(await r.json()).toEqual({ error: "rate_limited" });
		expect((await post(e1Body(u))).status).toBe(200); // another IP is not limited
	});
	it("D1 error → 503 db_unavailable, nothing left behind, same uuid works after", async () => {
		const u = crypto.randomUUID();
		await env.DB.prepare("ALTER TABLE events RENAME TO events_away").run();
		const r = await post(e1Body(u));
		expect(r.status).toBe(503);
		expect(await r.json()).toEqual({ error: "db_unavailable" });
		await env.DB.prepare("ALTER TABLE events_away RENAME TO events").run();
		expect(await count()).toBe(0);
		expect((await post(e1Body(u))).status).toBe(200);
		expect(await count()).toBe(1);
	});
});

describe("§5.2 checks run in order (first failure wins)", () => {
	it("1 path before size/token", async () => {
		expect((await post(null, { path: "/x", raw: "x".repeat(9000), token: "bad" })).status).toBe(404);
	});
	it("2 size before token: header missing, header too big, or real body too big", async () => {
		const stream = new ReadableStream({ start(c) { c.enqueue(new TextEncoder().encode(JSON.stringify(e1Body()))); c.close(); } });
		const noLen = await post(null, { raw: stream, token: "bad" });
		expect(noLen.status).toBe(413);
		const big = await post(null, { raw: "x".repeat(9000), token: "bad" });
		expect(big.status).toBe(413);
	});
	it("3 token before rate limit and JSON", async () => {
		const ip = freshIp();
		for (let i = 0; i < 60; i++) await post(e1Body(), { ip });
		expect((await post(null, { raw: "{bad", token: "bad", ip })).status).toBe(401);
	});
	it("4 rate limit before JSON", async () => {
		const ip = freshIp();
		for (let i = 0; i < 60; i++) await post(e1Body(), { ip });
		expect((await post(null, { raw: "{bad", ip })).status).toBe(429);
	});
	it("5 shape (unknown key) before values", async () => {
		const b = e1Body(); b.batch[0].day = "1999-01-01"; b.batch[0].properties.zzz = 1;
		expect(await (await post(b)).json()).toEqual({ error: "bad_field:zzz" });
	});
	it("6 values: each §4.1 rule", async () => {
		const cases: [(b: any) => void, string][] = [
			[(b) => (b.batch[0].uuid = "not-a-uuid"), "bad_value:uuid"],
			[(b) => (b.batch[0].distinct_id = "pcmcp-proof-abc"), "bad_value:distinct_id"],
			[(b) => (b.batch[0].day = day(2)), "bad_value:day"],
			[(b) => (b.batch[0].day = "2026-02-30"), "bad_value:day"],
			[(b) => (b.batch[0].timestamp = "x".repeat(41)), "bad_value:timestamp"],
			[(b) => (b.batch[0].properties.pcmcp_version = "v1"), "bad_value:pcmcp_version"],
			[(b) => (b.batch[0].properties.python_minor = "2.7"), "bad_value:python_minor"],
			[(b) => (b.batch[0].properties.surface = "web"), "bad_value:surface"],
			[(b) => (b.batch[0].properties.ci = "no"), "bad_value:ci"],
			[(b) => (b.batch[0].properties.ok = -1), "bad_value:ok"],
			[(b) => (b.batch[0].properties.error = 100001), "bad_value:error"],
			[(b) => (b.batch[0].properties.tool_counts = { "Bad Name": 1 }), "bad_value:tool_counts"],
			[(b) => (b.batch[0].properties.command_counts = Object.fromEntries(Array.from({ length: 33 }, (_, i) => ["k" + i, 1]))), "bad_value:command_counts"],
			[(b) => (b.batch[0].event = "something_else"), "bad_value:event"],
			[(b) => (b.batch = [b.batch[0], b.batch[0]]), "bad_value:batch"],
		];
		for (const [mut, code] of cases) {
			const b = e1Body(); mut(b);
			const r = await post(b);
			expect(r.status, code).toBe(400);
			expect(await r.json()).toEqual({ error: code });
		}
		const f = firstBody(); f.batch[0].properties.install_source = "/Users/me/pcmcp";
		expect(await (await post(f)).json()).toEqual({ error: "bad_value:install_source" });
		const f2 = firstBody(); f2.batch[0].properties.installer = "brew";
		expect(await (await post(f2)).json()).toEqual({ error: "bad_value:installer" });
		const d = e1Body(); d.batch[0].properties.installer = "pip";
		expect(await (await post(d)).json()).toEqual({ error: "bad_field:installer" });
		const f3 = firstBody(); f3.batch[0].properties.ok = 1;
		expect(await (await post(f3)).json()).toEqual({ error: "bad_field:ok" });
		expect(await count()).toBe(0);
	});
	it("7 a valid first report stores installer/install_source and counts_json {}", async () => {
		const f = firstBody(); f.batch[0].properties.install_source = "direct_vcs:github.com";
		expect((await post(f)).status).toBe(200);
		const [r] = await rows();
		expect([r.kind, r.installer, r.install_source, r.counts_json, r.source, r.ci]).toEqual(["first", "pip", "direct_vcs:github.com", "{}", "live", 0]);
	});
});

describe("§13 worked examples", () => {
	it("E1 stores exactly one day row with the right columns", async () => {
		const u = crypto.randomUUID();
		const r = await post(e1Body(u));
		expect(r.status).toBe(200);
		const all = await rows();
		expect(all).toHaveLength(1);
		const x = all[0];
		expect([x.uuid, x.kind, x.os, x.ok, x.err, x.version, x.python, x.surface, x.ci, x.source]).toEqual([u, "day", "Darwin", 3, 1, "1.6.0", "3.12", "mcp_stdio", 0, "live"]);
		expect(x.counts_json).toBe('{"commands":{"mcp_tool":3,"status":1},"tools":{"swarm_status":2,"swarm_scan":1},"errors":{"swarm_scan":1}}');
		expect(Object.keys(x).sort()).toEqual(["ci", "counts_json", "day", "err", "install_id", "install_source", "installer", "kind", "ok", "os", "python", "received_at", "source", "surface", "uuid", "version"]);
	});
	it("E2 same uuid in upper case → 200 ok, still 1 row", async () => {
		const u = crypto.randomUUID();
		await post(e1Body(u));
		const r = await post(e1Body(u.toUpperCase()));
		expect(r.status).toBe(200);
		expect(await r.json()).toEqual({ results: { [u]: { result: "ok" } } });
		expect(await count()).toBe(1);
	});
	it("E3 created_at at top level → 400 bad_field:created_at, 0 rows", async () => {
		const b = e1Body(); b.created_at = new Date().toISOString();
		const r = await post(b);
		expect(r.status).toBe(400);
		expect(await r.json()).toEqual({ error: "bad_field:created_at" });
		expect(await count()).toBe(0);
	});
	it("E4 day 61 days old → 400 bad_value:day; 60 days old is accepted", async () => {
		const b = e1Body(); b.batch[0].day = day(-61);
		const r = await post(b);
		expect(r.status).toBe(400);
		expect(await r.json()).toEqual({ error: "bad_value:day" });
		const ok = e1Body(); ok.batch[0].day = day(-60);
		expect((await post(ok)).status).toBe(200);
		const tomorrow = e1Body(); tomorrow.batch[0].day = day(1);
		expect((await post(tomorrow)).status).toBe(200);
	});
	it("E5 dashboard metrics, hide_ci=1 and hide_ci=0", async () => {
		await clearStatsCache();
		const [D1, D2, D3] = [day(-2), day(-1), day(0)];
		const [A, B, C] = [hex32(), hex32(), hex32()];
		await insertRow({ id: A, kind: "first", day: D1 }); await insertRow({ id: A, kind: "day", day: D1 }); await insertRow({ id: A, kind: "day", day: D2 });
		await insertRow({ id: B, kind: "first", day: D2 }); await insertRow({ id: B, kind: "day", day: D2 });
		await insertRow({ id: C, kind: "day", day: D3, ci: 1 });
		const s1: any = await (await getStats("?range=7&hide_ci=1")).json();
		const d1 = (d: string) => s1.days.find((x: any) => x.day === d);
		expect(d1(D1)).toEqual({ day: D1, active: 1, new: 1, returning: 0 });
		expect(d1(D2)).toEqual({ day: D2, active: 2, new: 1, returning: 1 });
		expect(d1(D3)).toEqual({ day: D3, active: 0, new: 0, returning: 0 });
		expect([s1.total_installs, s1.hidden_ci_installs, s1.hide_ci, s1.range]).toEqual([2, 1, true, 7]);
		expect(s1.frequency).toEqual({ "1": 1, "2-3": 1, "4-7": 0, "8+": 0 });
		expect(s1.days).toHaveLength(7);
		const s0: any = await (await getStats("?range=7&hide_ci=0")).json();
		const d0 = (d: string) => s0.days.find((x: any) => x.day === d);
		expect(d0(D3)).toEqual({ day: D3, active: 1, new: 1, returning: 0 });
		expect([s0.total_installs, s0.hidden_ci_installs, s0.hide_ci]).toEqual([3, 0, false]);
		expect(s0.frequency).toEqual({ "1": 2, "2-3": 1, "4-7": 0, "8+": 0 });
	});
});

describe("duplicates", () => {
	it("same uuid twice → 1 row, both ok", async () => {
		const u = crypto.randomUUID();
		const a = await post(e1Body(u)), b = await post(e1Body(u));
		expect([a.status, b.status]).toEqual([200, 200]);
		expect(await count()).toBe(1);
	});
	it("50 parallel sends of one uuid → 1 row", async () => {
		const u = crypto.randomUUID();
		const ip = freshIp();
		const res = await Promise.all(Array.from({ length: 50 }, () => post(e1Body(u), { ip })));
		expect(res.every((r) => r.status === 200)).toBe(true);
		expect(await count()).toBe(1);
	});
	it("two different uuids for the same install and day are both kept", async () => {
		await post(e1Body()); await post(e1Body());
		expect(await count()).toBe(2);
	});
});

describe("/v1/stats", () => {
	it("401 bad_key without a key and with a wrong key, after about 1 s", async () => {
		for (const k of [null, "wrong-key"]) {
			const t0 = Date.now();
			const r = await getStats("", k);
			expect(r.status).toBe(401);
			expect(await r.json()).toEqual({ error: "bad_key" });
			expect(Date.now() - t0).toBeGreaterThanOrEqual(950);
		}
	});
	it("bad params → 400 bad_param:<name>; defaults range=30 hide_ci=1", async () => {
		await clearStatsCache();
		expect(await (await getStats("?range=14")).json()).toEqual({ error: "bad_param:range" });
		expect(await (await getStats("?hide_ci=yes")).json()).toEqual({ error: "bad_param:hide_ci" });
		const s: any = await (await getStats("")).json();
		expect([s.range, s.hide_ci, s.days.length]).toEqual([30, true, 30]);
		expect(Object.keys(s)).toEqual(["range", "hide_ci", "generated_at", "days", "total_installs", "hidden_ci_installs", "frequency", "tools", "errors", "commands", "versions", "os"]);
		expect(s.generated_at).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/);
	});
	it("own rate limit: 10 a minute per IP", async () => {
		await clearStatsCache();
		const ip = freshIp();
		const codes = [];
		for (let i = 0; i < 11; i++) codes.push((await getStats("", KEY, ip)).status);
		expect(codes.slice(0, 10).every((c) => c === 200)).toBe(true);
		expect(codes[10]).toBe(429);
	});
	it("exclusions (proof IDs, local installs) match a direct SQL count; sums and maps", async () => {
		await clearStatsCache();
		const real = hex32(), local = hex32();
		await insertRow({ id: real, kind: "first", day: day(-1), src: "unknown", version: "1.5.2", os: "Darwin" });
		await insertRow({ id: real, kind: "day", day: day(0), version: "1.6.0", os: "Darwin", counts: '{"commands":{"mcp_tool":3},"tools":{"swarm_scan":2,"swarm_status":5},"errors":{"swarm_scan":1}}' });
		await insertRow({ id: local, kind: "first", day: day(0), src: "local_file" });
		await insertRow({ id: local, kind: "day", day: day(0), counts: '{"commands":{"mcp_tool":99},"tools":{},"errors":{}}' });
		await insertRow({ id: "pcmcp-proof-0001", kind: "day", day: day(0) });
		const s: any = await (await getStats("?range=7")).json();
		const sql = await env.DB.prepare(
			"SELECT COUNT(DISTINCT install_id) AS n FROM events WHERE substr(install_id,1,12) != 'pcmcp-proof-' AND install_id NOT IN (SELECT install_id FROM events WHERE kind='first' AND install_source IN ('local_editable','local_file','not_installed_or_unreadable')) AND ci = 0",
		).first<{ n: number }>();
		expect(s.total_installs).toBe(sql!.n);
		expect(s.total_installs).toBe(1);
		expect(s.commands).toEqual({ mcp_tool: 3 });
		expect(Object.entries(s.tools)).toEqual([["swarm_status", 5], ["swarm_scan", 2]]);
		expect(s.errors).toEqual({ swarm_scan: 1 });
		expect(s.versions).toEqual({ "1.6.0": 1 });
		expect(s.os).toEqual({ Darwin: 1 });
	});
	it("cached answer is only served after the key check", async () => {
		await clearStatsCache();
		expect((await getStats("?range=90")).status).toBe(200);
		expect((await getStats("?range=90", "wrong")).status).toBe(401);
	});
});

describe("/dash and privacy of the source", () => {
	it("/dash and /dash.js hold no D1 data and send the CSP + no-store headers", async () => {
		const id = hex32();
		await insertRow({ id, kind: "day", day: day(0), version: "9.8.7" });
		for (const p of ["/dash", "/dash.js"]) {
			const r = await worker.fetch("https://pcmcp-analytics.test" + p);
			expect(r.status).toBe(200);
			expect(r.headers.get("Content-Security-Policy")).toBe("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'");
			expect(r.headers.get("Cache-Control")).toBe("no-store");
			const t = await r.text();
			expect(t).not.toContain(id);
			expect(t).not.toContain("9.8.7");
			expect(t).not.toContain(KEY);
		}
		const html = await (await worker.fetch("https://pcmcp-analytics.test/dash")).text();
		expect(html).toContain("Installs that reported");
		expect(html).toContain("Show test/robot installs");
		expect(html).not.toMatch(/https?:\/\/(?!www\.w3\.org)/);
	});
	it("source has no console. call", () => {
		expect(indexSrc).not.toContain("console.");
		expect(dashSrc).not.toContain("console.");
	});
});
