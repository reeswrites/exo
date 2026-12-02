/**
 * A listed Mixed note (ADR-0036, "Listed, not grounding"): findable, never
 * quoted as the owner's. The vector sidecar marks it `note_grounds: false`.
 * `node worker/test/mixed.mjs`
 */
import { DatabaseSync } from "node:sqlite";
import { TOOLS, NOT_HIS } from "../src/tools.js";

let fails = 0;
const ok = (c, m) => { console.log(`${c ? "  ok  " : "  FAIL"} ${m}`); if (!c) fails++; };

const CLAUDE = "Claude wrote this paragraph about acquired taste.";
const HIS = "Acquired taste is a cost you pay up front.";
const db = new DatabaseSync(":memory:");
db.exec(`CREATE TABLE t2_atom (id TEXT, text TEXT, origin_ref TEXT);
  CREATE TABLE t1_notes (origin_ref TEXT, title TEXT, created TEXT, notion_id TEXT, link TEXT, body TEXT,
                         folder TEXT, source TEXT, uuid TEXT);
  CREATE TABLE t1_post (slug TEXT, title TEXT, url TEXT, published TEXT, body TEXT);
  CREATE TABLE t0_raindrop (id TEXT, title TEXT, url TEXT, platform TEXT, by TEXT, note TEXT, post_text TEXT, excerpt TEXT, created TEXT);
  CREATE TABLE t1_link (src TEXT, dst TEXT, edge_type TEXT, via TEXT, src_kind TEXT, src_label TEXT, dst_kind TEXT, dst_label TEXT);
  CREATE TABLE t2_link (src TEXT, dst TEXT, edge_type TEXT, via TEXT, src_kind TEXT, src_label TEXT, dst_kind TEXT, dst_label TEXT, score REAL);
  CREATE TABLE t1_open_thread (id TEXT, question TEXT, state TEXT, created TEXT)`);
const ins = (tbl, ...v) => db.prepare(`INSERT INTO ${tbl} VALUES (${v.map(() => "?").join(",")})`).run(...v);
// m1: a Mixed page, one verified span of his (atom a1) beside Claude's text.
ins("t1_notes", "m1", "Taste chat digest", "2025-01-01", "nid-m", "", `${CLAUDE}\n\n${HIS}`, "", "notion-writing", "nid-m");
ins("t1_notes", "h1", "His own note", "2025-02-01", "nid-h", "", "Taste is trained, I think.", "", "notion-writing", "nid-h");
ins("t2_atom", "a1", HIS, "m1");

const idx = (vecs) => ({
  blob: new Float32Array(vecs.flatMap((v) => v[3])).buffer,
  meta: { dim: 2, count: vecs.length, normalized: true,
          rows: vecs.map(([kind, id, ref, , extra]) => ({ kind, id, ref, label: id, ...extra })) },
});
const INDEX = {
  vectors: idx([["note", "n-m1", "m1", [1, 0], { note_grounds: false, notion_id: "nid-m" }],
                ["atom", "a1", "m1", [0.95, 0.312], { note_grounds: false }],
                ["note", "n-h1", "h1", [0.8, 0.6], { notion_id: "nid-h" }]]),
  saves: idx([]),
};
const env = {
  DB: { prepare(sql) { return { bind(...b) { this._b = b; return this; },
    async all() { return { results: db.prepare(sql).all(...(this._b ?? [])) }; } }; } },
  VECTORS: {
    async head(k) { return { etag: `v-${k}` }; },
    async get(k) {
      const [n, ext] = k.split(".");
      if (!INDEX[n]) return null;
      return ext === "f32" ? { arrayBuffer: async () => INDEX[n].blob } : { text: async () => JSON.stringify(INDEX[n].meta) };
    },
  },
  AI: { async run() { return { data: [[1, 0]] }; } },
  BLOG_URL_TEMPLATE: "https://example.com/posts/{slug}/",
};
const ctx = { exposure: "private" };

console.log("\n── notes_on ──");
const list = await TOOLS.notes_on.run(env, { topic: "acquired taste" }, ctx);
const m = list.rows.find((r) => r.notion_id === "nid-m");
ok(m && m.voice === "mixed", "a Mixed note is listed, labelled mixed");
ok(!list.rows.find((r) => r.notion_id === "nid-h").voice, "his own note carries no label");
ok(list.note.includes(NOT_HIS), "the answer says never to quote it as his");
const full = await TOOLS.notes_on.run(env, { topic: "acquired taste", full: true }, ctx);
ok(full.rows[0].voice === "mixed" && full.note.includes(NOT_HIS), "full:true on a Mixed note is labelled too");

console.log("\n── whats_relevant ──");
const wr = await TOOLS.whats_relevant.run(env, { topic: "acquired taste" }, ctx);
ok(wr.rows.find((r) => r.kind === "note" && r.notion_id === "nid-m")?.voice === "mixed", "a Mixed note hit is labelled");
ok(!wr.rows.find((r) => r.kind === "atom").voice, "its verified span is not");

console.log("\n── context_for ──");
const cf = await TOOLS.context_for.run(env, { idea: "acquired taste" }, ctx);
const text = JSON.stringify(cf);
ok(!text.includes(CLAUDE), "Claude's words never reach `notes`, which is quoted as his");
ok(text.includes(HIS), "his verified span still does");

console.log(fails ? `\n${fails} FAILED` : "\nall ok");
process.exit(fails ? 1 : 0);
