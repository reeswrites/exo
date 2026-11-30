/**
 * `neighbors` over t1_link and t2_link, against in-memory tables — no bundle
 * needed. `node worker/test/neighbors.mjs`
 *
 * The graph:   A -relation-> B -wikilink-> C          (owner's links)
 *              A ~similar~ D ~similar~ E              (suggestions)
 *              B ~similar~ F
 *              M (a memory) -supersedes-> N
 */
import { DatabaseSync } from "node:sqlite";
import { TOOLS } from "../src/tools.js";

const db = new DatabaseSync(":memory:");
const COLS = "id TEXT, src TEXT, dst TEXT, edge_type TEXT, via TEXT, src_kind TEXT, src_label TEXT, dst_kind TEXT, dst_label TEXT";
db.exec(`CREATE TABLE t1_link (${COLS}); CREATE TABLE t2_link (${COLS}, score REAL)`);
const one = db.prepare("INSERT INTO t1_link VALUES (?,?,?,?,?,?,?,?,?)");
const two = db.prepare("INSERT INTO t2_link VALUES (?,?,?,?,?,?,?,?,?,?)");
const L = { a: "Alpha note", b: "Beta note", c: "Gamma note", d: "Delta note", e: "Epsilon note",
            f: "Phi note", m: "Prefers walking", n: "Prefers driving" };
const k = (x) => (x === "m" || x === "n" ? "memory" : "note");
const e1 = (s, d, t, v) => one.run(`${s}${d}`, s, d, t, v, k(s), L[s], k(d), L[d]);
const e2 = (s, d, sc) => two.run(`${s}${d}`, s, d, "similar", `cosine ${sc}`, k(s), L[s], k(d), L[d], sc);
e1("a", "b", "relation", "Related"); e1("b", "c", "wikilink", "Gamma note"); e1("m", "n", "supersedes", "Supersedes");
e2("a", "d", 0.91); e2("d", "e", 0.88); e2("b", "f", 0.85);

const env = { DB: { prepare(sql) { return {
  bind(...b) { this._b = b; return this; },
  async all() { return { results: db.prepare(sql).all(...(this._b ?? [])) }; },
}; } } };
const ctx = { exposure: "private" };
let fails = 0;
const ok = (c, m) => { console.log(`${c ? "  ok  " : "  FAIL"} ${m}`); if (!c) fails++; };
const run = (args) => TOOLS.neighbors.run(env, args, ctx);
const ids = (r) => r.rows.map((x) => x.id).sort().join(",");

const h1 = await run({ id: "a" });
ok(ids(h1) === "b,d", "one hop: the owner's link and the suggestion");
const b = h1.rows.find((r) => r.id === "b");
ok(b.path[0].tier === "t1" && b.path[0].edge_type === "relation" && b.path[0].via === "Related" && !b.suggested,
   "a t1 hop says which link and why");
const d = h1.rows.find((r) => r.id === "d");
ok(d.suggested && d.path[0].tier === "t2" && /not a link the owner made/.test(d.path[0].why) && d.path[0].score === 0.91,
   "a t2 hop is marked as a suggestion, with its score");
ok(h1.rows[0].id === "b", "owner-only paths sort before suggested ones");

const h3 = await run({ id: "a", hops: 3 });
ok(ids(h3) === "b,c,d,f", "three hops: t1 chains freely, at most one t2 per path (no E via D)");
ok(h3.rows.find((r) => r.id === "c").path.length === 2, "the path is every hop, in order");
ok(h3.rows.find((r) => r.id === "f").path.map((p) => p.tier).join(">") === "t1>t2", "t1 then one t2 is allowed");

const owner = await run({ id: "a", hops: 3, edge_types: "relation,wikilink" });
ok(ids(owner) === "b,c" && owner.rows.every((r) => !r.suggested), "edge_types narrows to the owner's links");

const back = await run({ id: "c", hops: 2 });
ok(back.rows.find((r) => r.id === "b").path[0].direction === "in", "links are walked both ways and say which");

const byTitle = await run({ title: "walking" });
ok(byTitle.start.id === "m" && ids(byTitle) === "n" && byTitle.rows[0].path[0].edge_type === "supersedes",
   "title finds a memory; supersedes is a link like any other");
ok((await run({ id: "zzz" })).rows.length === 0, "an unlinked node is an empty answer, not an error");
ok(/ignored unknown/.test((await run({ id: "a", edge_types: "relation,bogus" })).note), "unknown edge types are named");
ok(/at most one t2/.test(h1.rule), "the rule rides on the answer");

if (fails) { console.log(`\n${fails} failed`); process.exit(1); }
console.log("\nall passed");
