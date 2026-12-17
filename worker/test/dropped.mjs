/**
 * Dropped films (ADR-0043) against an in-memory t0_film — no bundle needed.
 * `node worker/test/dropped.mjs`
 *
 * The property that matters: a film started and not finished is found by a
 * "have I seen X?" lookup and says so, and it is never counted as watched.
 */
import { DatabaseSync } from "node:sqlite";
import { TOOLS } from "../src/tools.js";

const db = new DatabaseSync(":memory:");
db.exec(`CREATE TABLE t0_film (id TEXT, title TEXT, year TEXT, rating TEXT, avg_rating TEXT,
  director TEXT, origin_ref TEXT, created TEXT, status TEXT)`);
db.exec(`CREATE TABLE t0_book (id TEXT, title TEXT, my_rating TEXT, shelf TEXT, created TEXT)`);
db.exec(`CREATE TABLE t1_verdicts (id TEXT, kind TEXT)`);
db.exec(`CREATE TABLE t1_film_review (id TEXT)`);
db.exec(`CREATE TABLE t1_collection (id TEXT, kind TEXT)`);
const ins = db.prepare("INSERT INTO t0_film VALUES (?,?,?,?,?,?,?,?,?)");
ins.run("a", "Stalker", "1979", "5", "4.3", "", "https://boxd.it/a", "2022-01-01", "watched");
ins.run("b", "Solaris", "1972", "", "", "", "https://example.com/film/solaris/", null, "dropped");
ins.run("c", "Mirror", "1975", "3", "4.2", "", "https://boxd.it/c", "2023-02-02", "dropped");

const env = { DB: { prepare(sql) { return {
  bind(...b) { this._b = b; return this; },
  async all() { return { results: db.prepare(sql).all(...(this._b ?? [])) }; },
}; } } };
const ctx = { grade: "private" };
let fails = 0;
const ok = (c, m) => { console.log(`${c ? "  ok  " : "  FAIL"} ${m}`); if (!c) fails++; };
const ratings = (a) => TOOLS.ratings.run(env, a, ctx);

const hit = await ratings({ medium: "films", title: "solaris" });
ok(hit.rows.length === 1 && hit.rows[0].status === "dropped", "a dropped film is found by title and says so");
ok(hit.rows[0].rating === null && hit.rows[0].when_ === null, "undated and unrated, not rated zero");
ok(/NOT finished/.test(hit.note), "the note says a dropped film is not unseen");
const seen = await ratings({ medium: "films", title: "stalker" });
ok(seen.rows[0].status === "watched" && !/NOT finished/.test(seen.note), "a watched film says watched, and no dropped note");

const list = await ratings({ dropped: true });
ok(list.rows.map((r) => r.label).join("|") === "Mirror|Solaris", "dropped:true lists every dropped film, by title");
ok(list.rows.every((r) => r.medium === "films" && r.status === "dropped"), "rows say what they are");
ok(list.rows[0].rating === 3, "a logged-then-dropped film keeps its rating");

const ranked = await ratings({ medium: "films" });
ok(!ranked.rows.some((r) => r.label === "Solaris"), "an unrated drop never enters the ranking");

const cons = await TOOLS.consumption.run(env, { medium: "films" }, ctx);
ok(cons.rows[0].total === 1 && cons.rows[0].dropped === 2, "consumption counts watched films and dropped ones apart");
const med = await TOOLS.medium.run(env, { name: "film" }, ctx);
ok(med.rows[0].consumed === 1 && med.rows[0].dropped === 2, "medium counts them apart too");

if (fails) { console.log(`\n${fails} failed`); process.exit(1); }
console.log("\nall passed");
