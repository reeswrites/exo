/**
 * `against` (ADR-0033): the cue ranker on its own, and the tool against
 * in-memory tables and a fake R2 index — no bundle needed.
 * `node worker/test/against.mjs`
 */
import { DatabaseSync } from "node:sqlite";
import { TOOLS, AGAINST_EMPTY, againstCues, rankAgainst, contentWords, sentenceKey, plainLines, CLASSES, DOMAINS, KINDS, MAX_BYTES } from "../src/tools.js";

let fails = 0;
const ok = (c, m) => { console.log(`${c ? "  ok  " : "  FAIL"} ${m}`); if (!c) fails++; };

console.log("\n── the cue ranker ──");
const w = contentWords("Defaults beat nothing for starting a project");
ok(w.has("defaults") && w.has("starting") && !w.has("for") && !w.has("a"), "content words drop short and stop words");

const rev = againstCues("I used to think defaults beat nothing. I no longer believe defaults help.", w);
ok(rev.cues.some((c) => c.cue === "revision") && rev.near, "a revision near the claim's words fires, in full");
ok(rev.excerpt.includes("I no longer believe defaults help."), "the excerpt is the owner's sentence verbatim");

const none = againstCues("Defaults beat nothing for starting. Defaults are great.", w);
ok(none.weight === 0 && none.excerpt === null, "agreeing text with no cue scores nothing");

const far = againstCues("Defaults matter. Lunch was good but cold.", w);
const nearC = againstCues("Defaults matter but not always.", w);
ok(far.weight > 0 && far.weight < nearC.weight, "a cue away from the claim's words counts for less");

const q = againstCues("Do defaults really beat nothing?", w);
ok(q.cues.some((c) => c.cue === "open question"), "a question is an open-question cue");

ok(againstCues("Actually defaults lose.", w).cues[0].cue === "correction", "'actually' is a correction");

const long = "x ".repeat(2000) + "But defaults fail sometimes. " + "y ".repeat(2000);
const lc = againstCues(long, w);
ok(lc.excerpt.length < 520 && lc.excerpt.startsWith("…") && lc.excerpt.endsWith("…"),
   "a long body yields a bounded excerpt, marked where it was cut");

const ranked = rankAgainst([
  { key: "a", kind: "note", text: "Defaults beat nothing for starting.", date: "2025-01-01", similarity: 0.9 },
  { key: "b", kind: "note", text: "Defaults beat nothing, but only for small projects.", date: "2025-01-05", similarity: 0.8 },
  { key: "c", kind: "span", text: "I was wrong: defaults beat nothing is false for starting.", date: "2025-06-01", similarity: 0.7 },
  { key: "c", kind: "note", text: "Whole note. But also defaults.", date: "2025-06-01", similarity: 0.6 },
], "Defaults beat nothing for starting");
ok(ranked.map((r) => r.key).join() === "c,b", "a revision outranks a contrast; a row with no cue is dropped, not padded");
ok(ranked.length === 2, "one row per source");
ok(ranked[0].why.some((x) => x.startsWith("revision")) && ranked[0].why.some((x) => x.startsWith("later:")),
   "why names the cue and the timing");
ok(!ranked[1].why.some((x) => x.startsWith("later:")), "'later' needs the gap, not just a later date");

const ap = rankAgainst(
  [{ key: "n", kind: "note", text: "But defaults fail.", date: "2026-03-01", similarity: 0.7 }],
  "defaults", { posts: [{ key: "p", title: "On defaults", date: "2026-01-01" }] });
ok(ap[0].why.some((x) => /after publishing: .*On defaults/.test(x)), "a note written after a published post says so");

const same = "I used to think defaults beat nothing, but they anchor too early.";
const dup = rankAgainst([
  { key: "d1", kind: "note", title: "Defaults", text: same, date: "2025-03-01", notion_id: "x1", similarity: 0.9 },
  { key: "d2", kind: "note", title: "Defaults, lineage", text: "Notes. " + same.toUpperCase().replace(",", " ;"), date: "2025-03-02", notion_id: "x2", similarity: 0.8 },
  { key: "d3", kind: "note", title: "Starting projects", text: "Context here.  " + same, date: "2025-03-03", link: "https://chat/3", similarity: 0.7 },
  { key: "d4", kind: "note", title: "Defaults, later", text: "Actually defaults lose when the choice is reversible.", date: "2025-03-04", similarity: 0.6 },
], "Defaults beat nothing for starting");
ok(dup.length === 2, `the same cue sentence in three notes comes back once (${dup.length} rows)`);
ok(dup[0].key === "d1" && dup[0].also_in?.map((x) => x.title).join() === "Defaults, lineage,Starting projects",
   "the best-ranked copy stays and also_in names the others, in rank order");
ok(dup[0].also_in[0].notion_id === "x2" && dup[0].also_in[1].link === "https://chat/3", "each also_in entry keeps its link");
ok(dup[1].key === "d4", "the freed slot goes to different pushback");
ok(sentenceKey("But why?") === null, "a short sentence is never merged");
const short = rankAgainst([
  { key: "s1", kind: "note", text: "Defaults: but why?", similarity: 0.9 },
  { key: "s2", kind: "note", text: "Defaults: but why?", similarity: 0.8 },
], "defaults");
ok(short.length === 2 && !short[0].also_in, "two notes asking the same short question stay two rows");

console.log("\n── quoted lines and replaced views ──");
ok(plainLines("mine\n> theirs\n  > also theirs\nmine again") === "mine\n\n\nmine again", "plainLines blanks `>` lines, keeps the line count");
const qd = againstCues("> Claim, in the register's wording: is cold brew good?\nCold brew is good.", contentWords("cold brew is good"));
ok(qd.weight === 0 && qd.excerpt === null, "a cue on a `>`-quoted line does not fire");
const mixedQ = againstCues("> But this is a pasted quote about defaults.\nI no longer think defaults help.", w);
ok(mixedQ.cues[0].cue === "revision" && !mixedQ.excerpt.includes("pasted quote"), "an excerpt never reaches into a quoted line");
const onlyQ = rankAgainst([{ key: "q", kind: "span", text: "> Is there a best editor? But no.", similarity: 0.99,
  replaces: [{ notion_id: "o", title: "Old view" }] }], "best editor");
ok(onlyQ.length === 0, "a row that is all quoted lines is dropped, even with a Supersedes link");
const rep = rankAgainst([
  { key: "new", kind: "note", title: "Is a standing desk worth it?", text: "> Belief · Open question\nI don't think the desk is what helps.",
    similarity: 0.6, replaces: [{ notion_id: "old", title: "Standing desks fix back pain" }] },
  { key: "c", kind: "note", title: "Desks", text: "A standing desk is worth it, but not always.", similarity: 0.6 },
], "a standing desk is worth it");
ok(rep[0].key === "new" && rep[0].why[0].startsWith("revision: replaces an earlier view") && /fix back pain/.test(rep[0].why[0]),
   "a Supersedes link is a revision, and outranks a contrast");
ok(rep[0].excerpt === "I don't think the desk is what helps." && rep[0].replaces[0].notion_id === "old",
   "with no wording cue, the excerpt is his plain text, and the replaced view rides along");

console.log("\n── the tool contract ──");
const t = TOOLS.against;
ok(t.class === "derived" && CLASSES.includes(t.class), "class is derived (ADR-0033 §1)");
ok(t.domain === "mind" && DOMAINS.includes(t.domain) && KINDS.includes(t.kind), "facets are in the closed vocabularies");
ok(JSON.stringify(t.reads) === JSON.stringify(["t2_atom", "t1_notes", "t1_post", "t1_link"]), "reads whats_relevant's three zones, plus t1_link for Supersedes links");
ok(/empty result does not mean nobody disagrees/i.test(t.description) && /search the web/i.test(t.description),
   "the description says an empty result is not agreement, and to search the web");
ok(t.schema.required.join() === "claim" && !("offset" in t.schema.properties), "claim is required; no offset");
ok(!/\b(INSERT|UPDATE|DELETE|DROP|CREATE)\b/.test(t.run.toString()), "read-only");

// Fixture: three dims — 0 = defaults, 1 = cooking, 2 = "defaults are bad".
const db = new DatabaseSync(":memory:");
db.exec(`CREATE TABLE t2_atom (id TEXT, text TEXT, origin_ref TEXT);
  CREATE TABLE t1_notes (origin_ref TEXT, title TEXT, created TEXT, notion_id TEXT, link TEXT, body TEXT);
  CREATE TABLE t1_post (slug TEXT, title TEXT, url TEXT, published TEXT, body TEXT)`);
db.prepare("INSERT INTO t1_notes VALUES (?,?,?,?,?,?)").run("r1", "Defaults", "2025-01-01T09:00:00", "nid1", "",
  "Defaults beat nothing for starting anything.");
db.prepare("INSERT INTO t1_notes VALUES (?,?,?,?,?,?)").run("r2", "Defaults, revisited", "2025-09-01T09:00:00", "nid2", "",
  "Some context first. I no longer think defaults beat nothing; they anchor too early.");
db.prepare("INSERT INTO t1_notes VALUES (?,?,?,?,?,?)").run("r3", "Soup", "2025-02-01", "", "", "But soup is good.");
db.prepare("INSERT INTO t2_atom VALUES (?,?,?)").run("a1", "Do defaults really beat nothing for starting?", "r1");
db.prepare("INSERT INTO t1_post VALUES (?,?,?,?,?)").run("on-defaults", "On defaults", "https://blog/on-defaults", "2025-05-01",
  "Defaults beat nothing for starting.");
const VEC = [["note", "n1", "r1", [1, 0, 0]], ["note", "n2", "r2", [0.8, 0, 0.6]], ["note", "n3", "r3", [0, 1, 0]],
             ["atom", "a1", "r1", [0.9, 0, 0.436]], ["post", "p1", "on-defaults", [0.95, 0, 0.312]]];
const blob = new Float32Array(VEC.flatMap((v) => v[3])).buffer;
const meta = { dim: 3, count: VEC.length, normalized: true,
  rows: VEC.map(([kind, id, ref]) => ({ kind, id, ref, label: id })) };
let published = true;
const env = {
  DB: { prepare(sql) { return { bind(...b) { this._b = b; return this; },
    async all() { return { results: db.prepare(sql).all(...(this._b ?? [])) }; } }; } },
  VECTORS: {
    async head() { return published ? { etag: "v1" } : { etag: "v0" }; },
    async get(k) {
      if (k === "vectors.f32") return { arrayBuffer: async () => (published ? blob : new Float32Array(0).buffer) };
      if (k === "vectors.json") return { text: async () => JSON.stringify(published ? meta : { ...meta, count: 0, rows: [] }) };
      return null;
    },
  },
  AI: { async run(_m, { text: [s] }) {
    return { data: [/soup/.test(s) ? [0, 1, 0] : /bad|anchor/.test(s) ? [0, 0, 1] : [1, 0, 0]] }; } },
};
const ctx = { exposure: "private" };

const r = await t.run(env, { claim: "defaults beat nothing for starting" }, ctx);
ok(r.rows.length >= 2, `returns cued rows (${r.rows.length})`);
ok(r.rows[0].title === "Defaults, revisited" && r.rows[0].why.some((x) => x.startsWith("revision")),
   "the revising note ranks first");
ok(r.rows[0].excerpt.includes("I no longer think defaults beat nothing") && r.rows[0].excerpt_class === "authored",
   "its excerpt is verbatim and labelled authored");
ok(r.rows[0].notion_id === "nid2" && r.rows[0].date === "2025-09-01", "carries its link and date");
ok(r.rows[0].why.some((x) => /after publishing: .*On defaults/.test(x)), "and that it postdates the published post");
ok(!r.rows.some((x) => x.title === "On defaults"), "the agreeing post, with no cue, is not padded in");
ok(r.rows.filter((x) => x.notion_id === "nid1").length === 1, "the span and its note collapse to one row");
ok(r.rows.every((x) => Array.isArray(x.why) && x.why.length && "excerpt" in x && "date" in x), "every row has excerpt, date, why");
ok(/derived/.test(r.voice) && /authored/.test(r.voice), "the answer says which part is whose");
ok(/search the web/.test(r.note), "even a full answer reminds the caller about outside dissent");
ok(JSON.stringify(r).length <= MAX_BYTES + 400, "within the byte cap");

const lim = await t.run(env, { claim: "defaults beat nothing for starting" }, { ...ctx, limit: 1 });
ok(lim.rows.length === 1 && lim.has_more === true, "limit narrows and has_more says so");

const c = await t.run(env, { claim: "soup", counter: "defaults are bad" }, ctx);
ok(c.rows.some((x) => x.via === "counter") && c.rows.some((x) => !x.via), "rows closer to `counter` than to the claim say so");

console.log("\n── following Supersedes links in the tool ──");
// A replaced view (does not ground) matches the claim; the view that replaced
// it grounds and is found only through the link. A held view replaces another.
const db2 = new DatabaseSync(":memory:");
db2.exec(`CREATE TABLE t2_atom (id TEXT, text TEXT, origin_ref TEXT);
  CREATE TABLE t1_notes (origin_ref TEXT, title TEXT, created TEXT, notion_id TEXT, link TEXT, body TEXT, grounds INTEGER);
  CREATE TABLE t1_post (slug TEXT, title TEXT, url TEXT, published TEXT, body TEXT);
  CREATE TABLE t1_link (src TEXT, dst TEXT, edge_type TEXT, via TEXT, src_kind TEXT, src_label TEXT, dst_kind TEXT, dst_label TEXT)`);
const n2 = db2.prepare("INSERT INTO t1_notes VALUES (?,?,?,?,?,?,?)");
n2.run("b/old", "Remote work makes a team faster", "2024-01-01", "aaaa-1111", "",
  "> Belief · Revised\n14. Remote work makes a team faster.", 0);
n2.run("b/new", "Remote work slows a team down", "2026-11-01", "bbbb-2222", "",
  "> Belief · Held\n> Claim, in the register's wording (not his verbatim): Remote work slows a team down?\ni only ship well when we sit in one room", 1);
n2.run("b/mixed", "Claude's take", "2026-11-02", "cccc-3333", "", "Remote is fine, but who knows.", 0);
const l2 = db2.prepare("INSERT INTO t1_link VALUES (?,?,?,?,?,?,?,?)");
l2.run("aaaa1111", "bbbb2222", "relation", "Superseded by", "note", "Remote work makes a team faster", "note", "Remote work slows a team down");
l2.run("bbbb2222", "aaaa1111", "relation", "Supersedes", "note", "Remote work slows a team down", "note", "Remote work makes a team faster");
l2.run("aaaa1111", "cccc3333", "relation", "Superseded by", "note", "Remote work makes a team faster", "note", "Claude's take");
const V2 = [["note", "n-old", "b/old", [1, 0], { note_grounds: false, notion_id: "aaaa-1111" }]];
const blob2 = new Float32Array(V2.flatMap((v) => v[3])).buffer;
const env2 = { ...env,
  DB: { prepare(sql) { return { bind(...b) { this._b = b; return this; },
    async all() { return { results: db2.prepare(sql).all(...(this._b ?? [])) }; } }; } },
  VECTORS: { async head() { return { etag: "v2" }; },
    async get(k) {
      if (k === "vectors.f32") return { arrayBuffer: async () => blob2 };
      if (k === "vectors.json") return { text: async () => JSON.stringify({ dim: 2, count: 1, normalized: true,
        rows: V2.map(([kind, id, ref, , x]) => ({ kind, id, ref, label: id, ...x })) }) };
      return null; } },
  AI: { async run() { return { data: [[1, 0]] }; } } };
const rw = await t.run(env2, { claim: "remote work makes a team faster" }, ctx);
ok(rw.rows.length === 1 && rw.rows[0].notion_id === "bbbb-2222", `the view that replaced the match comes back (${rw.rows.map((x) => x.title)})`);
ok(rw.rows[0].supersedes?.[0]?.title === "Remote work makes a team faster" && rw.rows[0].why[0].startsWith("revision: replaces"),
   "it names the view it replaced, and why says so");
ok(rw.rows[0].excerpt.startsWith("i only ship well when we sit") && !/register|Belief ·/.test(rw.rows[0].excerpt),
   "its excerpt is his line only, never the register's quoted wording");
ok(!JSON.stringify(rw).includes("Remote is fine"), "a successor that does not ground is not quoted");
ok(!rw.rows.some((x) => x.notion_id === "aaaa-1111"), "the replaced view itself is not quoted as his");
ok(/1 later view added/.test(rw.scope) && /labels/.test(rw.voice), "scope counts what was followed; voice says titles are labels");

published = false;
const e = await t.run(env, { claim: "anything at all" }, ctx);
ok(e.rows.length === 0 && e.note === AGAINST_EMPTY, "nothing retrieved: empty, with the outside-dissent note");
ok(/does NOT mean nobody disagrees/.test(AGAINST_EMPTY), "the empty note says plainly that empty is not agreement");

console.log(fails ? `\n${fails} FAILED` : "\nall passed");
process.exit(fails ? 1 : 0);
