/**
 * `memories` over t1_memory, against an in-memory table — no bundle needed, so
 * it runs anywhere. `node worker/test/memories.mjs`
 *
 * The table holds a Pending row on purpose. Publish never lets one reach D1
 * (ADR-0030); the tool's own `status = 'Confirmed'` is the second lock, and
 * this checks that it holds if the first one ever does not.
 */
import { DatabaseSync } from "node:sqlite";
import { TOOLS } from "../src/tools.js";

const db = new DatabaseSync(":memory:");
db.exec(`CREATE TABLE t1_memory (id TEXT, created TEXT, memory TEXT, subject TEXT, quote TEXT,
  status TEXT, type TEXT, authorship TEXT, source_kind TEXT, source_path TEXT, source_link TEXT,
  synced_at TEXT, superseded INTEGER, notion_id TEXT)`);
const ins = db.prepare("INSERT INTO t1_memory VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)");
ins.run("a", "2026-11-01", "Prefers walking to driving", "the owner", "I'd rather walk",
        "Confirmed", "Preference", "mixed", "In-chat save", "", "https://chat.example/1",
        "2026-11-20", 0, "p-a");
ins.run("b", "2026-11-01", "Cooks vegan with a friend on Sundays", "June", "",
        "Confirmed", "Person", "ai", "Chat digest", "digests/x", "https://notion.example/b",
        "2026-11-25", 0, "p-b");
ins.run("c", "2026-10-01", "Planned to buy land first", "housing", "",
        "Confirmed", "Decision", "human", "owner", "", "", "2026-10-01", 1, "p-c");
ins.run("d", "2026-11-29", "A proposal nobody accepted", "the owner", "",
        "Pending", "Fact", "ai", "Claude memory", "", "", "2026-11-29", 0, "p-d");

const env = { DB: { prepare(sql) { return {
  bind(...b) { this._b = b; return this; },
  async all() { return { results: db.prepare(sql).all(...(this._b ?? [])) }; },
}; } } };
const ctx = { exposure: "private" };

let fails = 0;
const ok = (c, m) => { console.log(`${c ? "  ok  " : "  FAIL"} ${m}`); if (!c) fails++; };
const run = (args) => TOOLS.memories.run(env, args, ctx);

const all = await run({});
ok(all.rows.map((r) => r.memory).join("|") === "Cooks vegan with a friend on Sundays|Prefers walking to driving",
   "confirmed, not superseded, newest synced first");
ok(all.rows.every((r) => r.status === "Confirmed"), "a Pending row never comes back, even if it reached the table");
ok(all.order === "recent" && /2 standing/.test(all.scope), "order and scope stated");
ok(all.rows[1].quote === "I'd rather walk" && all.rows[0].quote === null, "quote verbatim, or null");
ok(all.rows[1].source_link === "https://chat.example/1" && all.rows[1].source === "In-chat save",
   "every row carries its source and link");
ok(all.rows[0].notion_id === "p-b", "and the row it lives on");
ok(/verbatim/.test(all.voice), "says which field is the owner's words");

ok((await run({ order: "oldest" })).rows[0].memory === "Prefers walking to driving", "order=oldest");
ok((await run({ subject: "jun" })).rows.length === 1, "subject is a substring match");
ok((await run({ type: "preference" })).rows[0]?.memory === "Prefers walking to driving", "type, case-blind");
ok((await run({ text: "rather walk" })).rows.length === 1, "text matches the quote");
const sup = await run({ include_superseded: true });
ok(sup.rows.length === 3 && sup.rows.find((r) => r.memory.startsWith("Planned")).superseded === true,
   "include_superseded returns history, marked");
const miss = await run({ text: "sourdough" });
ok(miss.rows.length === 0 && /notes_on/.test(miss.note), "a miss points at notes_on");
ok(/never here/.test(TOOLS.memories.description), "the description says writes happen in Notion");

if (fails) { console.log(`\n${fails} failed`); process.exit(1); }
console.log("\nall passed");
