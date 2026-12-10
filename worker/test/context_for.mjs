/**
 * `context_for` (ADR-0034): the associating tool against in-memory tables and
 * fake R2 indexes — no bundle needed.
 * `node worker/test/context_for.mjs`
 */
import { DatabaseSync } from "node:sqlite";
import { TOOLS, CLASSES, DOMAINS, KINDS, MAX_BYTES, CONTEXT_SECTIONS, CONTEXT_DEPTHS, AGAINST_EMPTY,
         fitSections, bestPassage, overlap, contentWords, quotableSpan, quotableLines, pickSpan, stanceCues } from "../src/tools.js";

let fails = 0;
const ok = (c, m) => { console.log(`${c ? "  ok  " : "  FAIL"} ${m}`); if (!c) fails++; };
const t = TOOLS.context_for;

console.log("\n── the contract ──");
ok(Object.keys(TOOLS)[0] === "context_for", "listed first: it is the natural first call");
ok(t.class === "lens" && t.domain === "*" && t.kind === "mixed", "a lens over every domain (lens implies domain *)");
ok(CLASSES.includes(t.class) && DOMAINS.includes(t.domain) && KINDS.includes(t.kind), "facets are in the closed vocabularies");
for (const z of ["t1_notes", "t2_atom", "t1_post", "t0_raindrop", "t1_link", "t2_link", "t1_open_thread"])
  ok(t.reads.includes(z), `declares ${z}`);
ok(!t.reads.some((z) => z.endsWith("_vec")), "no vector zone in reads");
ok(/USE THIS FIRST/.test(t.description) && /EMPTY SECTIONS DO NOT MEAN NOBODY DISAGREES/.test(t.description),
   "the description says: first call for ideas; empty is not agreement");
ok(/ASSOCIATING, not concluding/.test(t.description) && /Do NOT write a synthesis/.test(t.description),
   "the description asks for associations, not a synthesis written for the owner");
ok(/full.*search the web/i.test(t.description), "full mode tells the caller to search the web itself");
ok(t.schema.required.join() === "idea" && !("offset" in t.schema.properties) && !("cursor" in t.schema.properties),
   "idea is required; no offset or cursor (ADR-0007)");
ok(!/\b(INSERT|UPDATE|DELETE|DROP|CREATE|fetch\()/.test(t.run.toString()), "read-only, and fetches nothing from the web");
ok(t.schema.properties.counter && !t.schema.required.includes("counter"), "counter is an optional parameter (ADR-0042)");
ok(/NEUTRAL TOPIC, NOT YOUR STANCE/.test(t.description) && /Pass `counter`/.test(t.description),
   "the description says: pass a neutral topic, not your stance; pass counter for the opposite view");

console.log("\n── helpers ──");
const w = contentWords("hedonic expansionism and acquired taste");
ok(overlap(w, "Is acquired taste just expansion?") >= 2, "overlap stems: 'expansion' meets 'expansionism'");
ok(overlap(w, "What should I cook tonight?") === 0, "no shared word, no overlap");
const long = "Filler sentence here. ".repeat(100) + "Acquired taste is a cost curve. " + "More filler. ".repeat(100);
const bp = bestPassage(long, w, 200);
ok(bp.includes("Acquired taste is a cost curve.") && bp.length <= 202 + 2, "bestPassage centres on the matching sentence, verbatim and bounded");
const fs = fitSections({ notes: [{ x: "y".repeat(5000) }, { x: 1 }], others: [{ x: 2 }], tensions: [{ x: 3 }], linked: [], threads: [{ x: 4 }] }, 3000, 50);
ok(fs.kept.others.length === 1 && fs.kept.tensions.length === 1 && fs.kept.threads.length === 1,
   "a huge note cannot push the other sections out: each keeps its floor");
ok(fs.held.notes >= 1, "and what did not fit is counted as held back");

console.log("\n── against a fixture ──");
// Three dims: 0 = taste, 1 = cooking, 2 = "acquired taste is not expansion".
const db = new DatabaseSync(":memory:");
db.exec(`CREATE TABLE t2_atom (id TEXT, text TEXT, origin_ref TEXT);
  CREATE TABLE t1_notes (origin_ref TEXT, title TEXT, created TEXT, notion_id TEXT, link TEXT, body TEXT);
  CREATE TABLE t1_post (slug TEXT, title TEXT, url TEXT, published TEXT, body TEXT);
  CREATE TABLE t0_raindrop (id TEXT, title TEXT, url TEXT, platform TEXT, by TEXT, note TEXT, post_text TEXT, excerpt TEXT, created TEXT);
  CREATE TABLE t1_link (src TEXT, dst TEXT, edge_type TEXT, via TEXT, src_kind TEXT, src_label TEXT, dst_kind TEXT, dst_label TEXT);
  CREATE TABLE t2_link (src TEXT, dst TEXT, edge_type TEXT, via TEXT, src_kind TEXT, src_label TEXT, dst_kind TEXT, dst_label TEXT, score REAL);
  CREATE TABLE t1_open_thread (id TEXT, question TEXT, state TEXT, created TEXT)`);
const ins = (tbl, ...v) => db.prepare(`INSERT INTO ${tbl} VALUES (${v.map(() => "?").join(",")})`).run(...v);
ins("t1_notes", "r1", "Hedonic expansionism", "2025-01-01T09:00", "nid-1", "",
  "Hedonic expansionism means coming to like more things. Acquired taste is one route to it.");
ins("t1_notes", "r2", "Taste, revisited", "2025-09-01", "nid2", "",
  "Some context first. I no longer think acquired taste is expansion; it is a cost you pay up front.");
ins("t1_notes", "r3", "Soup", "2025-02-01", "nid3", "", "Soup is good.");
ins("t1_notes", "r4", "Linked only", "2025-03-01", "nid4", "", "Nothing about it.");
ins("t2_atom", "a1", "Acquired taste is one route to it.", "r1");
ins("t1_post", "on-taste", "On taste", "https://blog/on-taste", "2025-05-01", "Hedonic expansionism, published.");
ins("t0_raindrop", "s1", "Why we learn to like bitter things", "https://x/1", "substack", "A. Writer", "", "Bitterness is learned.", "", "2024-01-01");
ins("t0_raindrop", "s2", "On acquired tastes", "https://x/2", "youtube", "B. Maker", "this is my whole thing", "Acquired taste is training.", "", "2024-02-01");
ins("t0_raindrop", "s3", "Cat video", "https://x/3", "tiktok", "C", "", "cat", "", "2024-03-01");
ins("t1_link", "nid1", "nid4", "wikilink", "[[Linked only]]", "note", "Hedonic expansionism", "note", "Linked only");
ins("t1_link", "nid1", "nid2", "relation", "Related", "note", "Hedonic expansionism", "note", "Taste, revisited");
ins("t2_link", "nid4", "nid3", "similar", "0.71", "note", "Linked only", "note", "Soup", 0.71);
ins("t1_open_thread", "q1", "Is acquired taste the same as expansion?", null, "2025-10-01");
ins("t1_open_thread", "q2", "What should I cook?", null, "2025-10-02");
ins("t1_open_thread", "q3", "Is taste expansion real?", "closed", "2025-10-03");

const idx = (vecs) => ({
  blob: new Float32Array(vecs.flatMap((v) => v[3])).buffer,
  meta: { dim: 3, count: vecs.length, normalized: true, rows: vecs.map(([kind, id, ref]) => ({ kind, id, ref, label: id })) },
});
const INDEX = {
  vectors: idx([["note", "n1", "r1", [1, 0, 0]], ["note", "n2", "r2", [0.8, 0, 0.6]], ["note", "n3", "r3", [0, 1, 0]],
                ["atom", "a1", "r1", [0.9, 0, 0.436]], ["post", "p1", "on-taste", [0.95, 0, 0.312]]]),
  saves: idx([["save", "s1", "s1", [0.9, 0, 0.436]], ["save", "s2", "s2", [1, 0, 0]], ["save", "s3", "s3", [0, 1, 0]]]),
};
let savesPublished = true;
const makeEnv = (database) => ({
  DB: { prepare(sql) { return { bind(...b) { this._b = b; return this; },
    async all() { return { results: database.prepare(sql).all(...(this._b ?? [])) }; } }; } },
  VECTORS: {
    async head(k) { const n = k.replace(".f32", ""); return n === "saves" && !savesPublished ? null : { etag: `v-${n}-${INDEX[n]?.ver ?? 0}` }; },
    async get(k) {
      const [n, ext] = k.split(".");
      if (!INDEX[n] || (n === "saves" && !savesPublished)) return null;
      return ext === "f32" ? { arrayBuffer: async () => INDEX[n].blob } : { text: async () => JSON.stringify(INDEX[n].meta) };
    },
  },
  AI: { async run(_m, { text: [s] }) { return { data: [/soup|cook/.test(s) ? [0, 1, 0] : [1, 0, 0]] }; } },
  BLOG_URL_TEMPLATE: "https://example.com/posts/{slug}/",
});
const env = makeEnv(db);
const ctx = { exposure: "private" };
const IDEA = "acquired taste versus hedonic expansionism";

const r = await t.run(env, { idea: IDEA }, ctx);
const sec = (s) => r.rows.filter((x) => x.section === s);
ok(r.depth === "quick", "quick is the default");
ok(CONTEXT_SECTIONS.every((s) => r.sections[s] && r.sections[s].class && r.sections[s].tier && r.sections[s].voice && "available" in r.sections[s]),
   "every section carries class, tier, voice and available");
ok(r.rows.every((x) => CONTEXT_SECTIONS.includes(x.section)), "every row names its section");
ok(sec("notes").length === 3 && sec("notes")[0].ref === "N1", `notes: the closest three, with refs (${sec("notes").length})`);
ok(sec("notes").some((x) => x.kind === "published" && x.url === "https://blog/on-taste"), "a post is labelled published, with its url");
ok(sec("notes").find((x) => x.notion_id === "nid-1").excerpt === "Acquired taste is one route to it.",
   "a note's excerpt is its best matching span, verbatim");
ok(sec("notes").filter((x) => x.notion_id === "nid-1").length === 1, "a span and its note are one row");
ok(r.sections.notes.class === "authored" && r.sections.others.class === "intent" && r.sections.tensions.class === "derived",
   "provenance per section: authored, intent, derived");

ok(sec("others").length === 2 && !sec("others").some((x) => x.title === "Cat video"), "others: close saves only, the unrelated one is dropped");
ok(sec("others").every((x) => x.text_class === "others_words"), "a save's text is labelled others' words");
ok(sec("others").find((x) => x.owner_note)?.owner_note_class === "authored", "only the owner's note on a save is labelled authored");
ok(/NEVER quote as the owner's/.test(r.sections.others.voice), "and the section voice says so");

const tz = sec("tensions");
ok(tz.length >= 1 && tz[0].why.some((x) => x.startsWith("revision")), "tensions: the revising note first, with its cue");
ok(tz[0].ref && !tz[0].title, "a tension already shown in notes is referred to, not repeated");
ok(tz.every((x) => !x.excerpt || x.excerpt_class === "authored"), "a tension excerpt is labelled authored");

const lk = sec("linked");
ok(lk.some((x) => x.label === "Linked only" && /a link the owner made/.test(x.why)), "linked: walked from the top note by an owner link");
ok(lk.some((x) => x.ref === "N2" || x.ref === "N3"), "a linked note already shown is a ref");
ok(!lk.some((x) => x.suggested), "quick follows links the owner made only");
const ids = r.rows.filter((x) => x.notion_id).map((x) => x.notion_id);
ok(new Set(ids).size === ids.length, "dedupe: no note appears in full twice");

ok(sec("threads").length === 1 && /acquired taste/.test(sec("threads")[0].question), "threads: the open one sharing words; closed and unrelated left out");
ok(JSON.stringify(r).length <= CONTEXT_DEPTHS.quick.bytes, `quick stays within ${CONTEXT_DEPTHS.quick.bytes} bytes (${JSON.stringify(r).length})`);
ok(/do not mean nobody disagrees/.test(r.note) && !/search the web/.test(r.note), "quick: empty-is-not-agreement, no web instruction");
ok(r.returned_count === r.rows.length && r.has_more === false, "returned_count and has_more are the usual ones");

const f = await t.run(env, { idea: IDEA, depth: "full" }, ctx);
ok(f.depth === "full" && /search the web/.test(f.note), "full: the answer tells the caller to search the web");
ok(f.rows.filter((x) => x.section === "linked").some((x) => x.suggested && /suggested/.test(x.why)),
   "full: two hops, a suggested edge is labelled as not the owner's link");
ok(JSON.stringify(f).length <= MAX_BYTES, "full stays under the byte cap");

const sd = await t.run(env, { idea: IDEA, seed: "nid2" }, ctx);
ok(sd.rows.find((x) => x.section === "notes").notion_id === "nid2", "seed leads the notes");

// One enormous note must not push the others out.
const big = new DatabaseSync(":memory:");
big.exec(db.prepare("SELECT group_concat(sql, ';') AS s FROM sqlite_master WHERE type='table'").get().s);
for (const tbl of ["t2_atom", "t1_notes", "t1_post", "t0_raindrop", "t1_link", "t2_link", "t1_open_thread"]) {
  const rows = db.prepare(`SELECT * FROM ${tbl}`).all();
  for (const row of rows) {
    const v = Object.values(row);
    if (tbl === "t1_notes" && row.origin_ref === "r1") v[5] = ("Acquired taste is expansion. ".repeat(3000));
    big.prepare(`INSERT INTO ${tbl} VALUES (${v.map(() => "?").join(",")})`).run(...v);
  }
}
big.exec("DELETE FROM t2_atom");
const bf = await t.run(makeEnv(big), { idea: IDEA, depth: "full" }, ctx);
ok(JSON.stringify(bf).length <= MAX_BYTES, "a huge note: still under the cap");
ok(["others", "tensions", "threads"].every((s) => bf.rows.some((x) => x.section === s)), "a huge note: other sections keep their rows");

ok((await t.run(env, { idea: IDEA }, { ...ctx, limit: 2 })).rows.length === 2, "limit narrows the total");

// Held zones: a missing table is `available: false`, not an empty result.
const bare = new DatabaseSync(":memory:");
bare.exec(`CREATE TABLE t1_notes (origin_ref TEXT, title TEXT, created TEXT, notion_id TEXT, link TEXT, body TEXT);
  CREATE TABLE t2_atom (id TEXT, text TEXT, origin_ref TEXT); CREATE TABLE t1_post (slug TEXT, title TEXT, url TEXT, published TEXT, body TEXT)`);
bare.prepare("INSERT INTO t1_notes VALUES (?,?,?,?,?,?)").run("r1", "Hedonic expansionism", "2025-01-01", "nid-1", "", "Acquired taste.");
const h = await t.run(makeEnv(bare), { idea: IDEA }, ctx);
ok(["others", "linked", "threads"].every((s) => h.sections[s].available === false && /held/.test(h.sections[s].note)),
   "held zones say held, distinct from nothing found");
ok(h.sections.tensions.available && h.sections.tensions.note === AGAINST_EMPTY, "an empty tension section says empty is not agreement");

savesPublished = false;
const wds = await t.run(env, { idea: IDEA }, ctx);
ok(/words only/.test(wds.sections.others.scope), "no saves index: words only, and said so");
savesPublished = true;

console.log("\n── a stance in the idea; the counter-phrasing (ADR-0042) ──");
ok(stanceCues("Seattle therapists charging $300").some((c) => c.cue === "number" && c.match === "$300"), "a dollar amount is a stance cue");
ok(stanceCues("strong convictions resist being misled").some((c) => c.cue === "assertion"), "an assertive verb is a stance cue");
ok(stanceCues("remote work is better than office work").length >= 1, "'X is better than Y' is a stance");
ok(stanceCues(IDEA).length === 0 && stanceCues("loneliness and emotional sharing").length === 0, "a bare topic is not");
ok(stanceCues("What is hedonic expansionism?").length === 0, "a copula in a question is a topic, not a claim");
ok(stanceCues("music in 2019").length === 0, "a bare year is a topic, not a guess");
ok(!/reads like a stance/.test(r.note), "a neutral idea gets no stance note");
const st = await t.run(env, { idea: "acquired taste is always expansion" }, ctx);
ok(/reads like a stance/.test(st.note) && /neutral topic/.test(st.note) && /`counter`/.test(st.note),
   "a stance-laden idea: the note says pass a neutral topic and a counter");
ok(st.rows.length > 0, "and the call still answers: the check advises, it does not refuse");
const sc = await t.run(env, { idea: "acquired taste is always expansion", counter: "cooking soup is its own pleasure" }, ctx);
ok(!/reads like a stance/.test(sc.note) && sc.counter === "cooking soup is its own pleasure",
   "with a counter passed, no stance note, and the answer echoes the counter");
ok(!sc.rows.some((x) => x.section === "notes" && x.notion_id === "nid3"),
   "a note near only the counter never shows in notes: notes are what sits near the idea");
const ct = sc.rows.filter((x) => x.section === "tensions");
ok(ct.some((x) => x.via === "counter" && x.title === "Soup" && x.excerpt === "Soup is good."
             && x.why.some((w) => /near the counter/.test(w))),
   "tensions: a row retrieved for the counter is offered, verbatim, labelled via counter");
ok(ct.length <= CONTEXT_DEPTHS.quick.tensions && ct.some((x) => x.why.some((w) => w.startsWith("revision"))),
   "and the counter row does not push the cued revision out");
ok(/counter-phrasing/.test(sc.sections.tensions.scope), "the tensions scope counts the counter's rows");
ok(!r.rows.some((x) => x.via === "counter") && !("counter" in r), "without a counter, nothing is labelled via counter");

console.log("\n── excerpts: the best quotable span ──");
ok(!quotableSpan("> Belief · Open question · confidence Unstated"), "a quoted register line is not quotable");
ok(!quotableSpan("Belief · Open question · confidence Unstated"), "nor a header line of middle dots");
ok(!quotableSpan("## How can we be intentional about this?"), "nor a bare heading");
ok(!quotableSpan("[pasted: a text exchange with a partner]"), "nor a pasted-content placeholder");
ok(!quotableSpan("![image](https://x/y.png)") && !quotableSpan("https://x/y"), "nor an image or a bare link");
ok(quotableSpan("hone in on loneliness is it about sharing load"), "a line of his own words is");
ok(!/Chat date|Belief/.test(quotableLines("Chat date: 2026-12-02\n> Belief · Open\nMy words.")), "quotableLines blanks header and quoted lines");
ok(quotableLines("---\ntitle: x\n---\nBody.").trim() === "Body.", "and closed front matter");
ok(quotableLines("---\nNo front matter here.").includes("No front matter"), "a lone rule is not front matter");
const lw = contentWords("loneliness and emotional sharing");
const pk = pickSpan([
  { text: "> Belief · Open question", score: 0.8 },
  { text: "let's model scenarios and test maybe", score: 0.777 },
  { text: "hone in on loneliness is it about sharing load", score: 0.705 },
  { text: "loneliness and sharing, far below the best", score: 0.6 },
], lw);
ok(pk.text.startsWith("hone in on loneliness"), "among close spans, the one naming the idea's words wins over a vague higher score");
ok(pickSpan([{ text: "let's model scenarios and test maybe", score: 0.7 }], lw).text.startsWith("let's"),
   "with nothing naming the idea, the closest quotable span stands");
ok(pickSpan([{ text: "## Heading only", score: 0.9 }], lw) === null, "no quotable span: null, and the caller falls back");
ok(!/Chat date/.test(bestPassage("Chat date: 2026-12-02\n\nSomething else entirely.", lw, 500)),
   "bestPassage never starts on a header line");

console.log("\n── tensions name the idea; a copy in linked is left out ──");
const d2 = new DatabaseSync(":memory:");
d2.exec(db.prepare("SELECT group_concat(sql, ';') AS s FROM sqlite_master WHERE type='table'").get().s);
const ins2 = (tbl, ...v) => d2.prepare(`INSERT INTO ${tbl} VALUES (${v.map(() => "?").join(",")})`).run(...v);
ins2("t1_notes", "L", "Loneliness and emotional sharing", "2026-12-02", "nidl", "",
  "Chat date: 2026-12-02\n\n> Belief · Open question · confidence Unstated\n\nlet's model scenarios and test maybe\n\n"
  + "hone in on loneliness is it about sharing load not understanding\n\nIs this a different loop? How does this affect our other diagram?");
ins2("t1_notes", "C", "Coordination", "2026-12-01", "nidc", "", "Maybe it's better to understand loneliness as a coordination problem?");
for (const [id, text] of [["aM", "> Belief · Open question · confidence Unstated"], ["aH", "## How can we be intentional about this?"],
  ["aV", "let's model scenarios and test maybe"], ["aL", "hone in on loneliness is it about sharing load not understanding"],
  ["aQ", "Is this a different loop? How does this affect our other diagram?"],
  ...[0, 1, 2, 3, 4, 5].map((i) => [`aX${i}`, `can you model that in diagram maybe ${i}`])]) ins2("t2_atom", id, text, "L");
ins2("t1_link", "nidl", "nidd", "relation", "Digest", "note", "Loneliness and emotional sharing", "note", "Loneliness and emotional sharing");
ins2("t1_link", "nidl", "nido", "wikilink", "[[Other note]]", "note", "Loneliness and emotional sharing", "note", "Other note");
const saved = INDEX.vectors;
INDEX.vectors = idx([["note", "nL", "L", [1, 0, 0]], ["note", "nC", "C", [0.9, 0.436, 0]],
  ["atom", "aM", "L", [1, 0, 0]], ["atom", "aH", "L", [1, 0, 0]], ["atom", "aV", "L", [0.99, 0.141, 0]],
  ["atom", "aL", "L", [0.95, 0.312, 0]], ["atom", "aQ", "L", [0.9, 0.436, 0]],
  // Six vague lines that all outscore the good one: a small per-note cut would drop it.
  ...[0, 1, 2, 3, 4, 5].map((i) => ["atom", `aX${i}`, "L", [0.985, 0.172, 0]])]);
INDEX.vectors.ver = 2;   // a new etag, so the isolate cache reloads
const lr = await t.run(makeEnv(d2), { idea: "loneliness and emotional sharing" }, ctx);
const ls = (x) => lr.rows.filter((r) => r.section === x);
ok(ls("notes")[0].excerpt.startsWith("hone in on loneliness"),
   `the excerpt is the close span naming the idea, not a header, heading or vague line ("${ls("notes")[0].excerpt}")`);
ok(!ls("tensions").some((r) => r.ref === "N1" || /different loop/.test(r.excerpt ?? "")),
   "a '?' in a sentence that does not name the idea is not a tension");
ok(ls("tensions").some((r) => (r.ref === "N2" || r.title === "Coordination") && r.why.some((w) => w.startsWith("open question"))),
   "a question naming the idea's words is");
ok(ls("tensions").every((r) => r.why.every((w) => !/not in a sentence naming/.test(w))), "so no tension carries the not-naming caveat");
ok(!ls("linked").some((r) => r.label === "Loneliness and emotional sharing"), "a linked page with a shown note's title is left out as a copy");
ok(ls("linked").some((r) => r.label === "Other note") && /left out as a copy/.test(lr.sections.linked.scope),
   "other links stay, and the scope counts the copy");
ok(/published nightly/.test(lr.note) && /SAME-DAY GAP/.test(t.description), "the same-day gap is said in the answer and the description");
INDEX.vectors = saved;

console.log(fails ? `\n${fails} FAILED` : "\nall passed");
process.exit(fails ? 1 : 0);
