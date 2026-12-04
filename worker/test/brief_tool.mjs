/**
 * The brief as a tool (ADR-0041) — no D1 bundle, no corpus.
 *
 * Separate from run.mjs for the reason surface.mjs is: run.mjs needs a
 * published bundle on disk, and what this file pins needs only brief.md. The
 * point of the tool is that it is the resource by another road, so the check
 * that matters is byte-for-byte equality with resources/read — and that it
 * survives a surface.json that offers nothing, because it is not one of the
 * engine's named questions. Run it with `node test/brief_tool.mjs`.
 */
import worker, { briefTool } from "../src/index.js";

let pass = 0, fail = 0;
const ok = (c, m) => { c ? (pass++, console.log("  ok   " + m)) : (fail++, console.log("  FAIL " + m)); };

const BRIEF = "# Standing context\n\n## Hard constraints\n- none here — a fixture\n\n## What you can ask this surface for\n- `notes_on`\n";

/** R2 holding a brief (or not) and a surface.json that offers nothing at all. */
function envWith(brief, { surface = { tools: [] } } = {}) {
  const objects = { "surface.json": JSON.stringify(surface), ...(brief === null ? {} : { "brief.md": brief }) };
  const audited = [];
  return {
    audited,
    AUTH_TOKEN: "test-token",
    OWNER_NAME: "Ada",
    VECTORS: {
      head: async (k) => (k in objects ? { etag: `e-${k}-${objects[k].length}` } : null),
      get: async (k) => (k in objects ? { text: async () => objects[k] } : null),
    },
    // Only the audit and caller logs write here; record what the audit saw.
    DB: {
      prepare(sql) {
        return {
          bind(...b) { this._b = b; return this; },
          async run() { if (/INSERT INTO wh_audit/.test(sql)) audited.push(this._b); },
          async all() { return { results: [] }; },
        };
      },
    },
  };
}

const rpc = async (env, body) =>
  (await worker.fetch(new Request("https://x/", {
    method: "POST",
    headers: { authorization: "Bearer test-token", "content-type": "application/json" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, ...body }),
  }), env)).json();

console.log("\n── listed, first, and not subject to surface.json ──");
const env = envWith(BRIEF);
const list = await rpc(env, { method: "tools/list" });
const tools = list.result?.tools ?? [];
ok(tools[0]?.name === "brief", "brief is the first tool listed");
ok(tools.length === 1, "an instance offering no engine tools still lists the brief");
ok(Object.keys(tools[0]?.inputSchema?.properties ?? {}).length === 0,
   "it takes no arguments — not even the `limit` every engine tool gets");
ok(tools[0]?.annotations?.readOnlyHint === true, "it is annotated read-only");
ok(/^Call first, once per chat: who Ada is/.test(tools[0]?.description ?? ""),
   "the description tells a client to call it first, once per chat, and names the owner");

console.log("\n── the same bytes as the resource ──");
const viaTool = await rpc(env, { method: "tools/call", params: { name: "brief", arguments: {} } });
const viaRes = await rpc(env, { method: "resources/read", params: { uri: "exo://brief" } });
ok(viaTool.result?.content?.[0]?.type === "text", "answers with one text block");
ok(viaTool.result?.content?.[0]?.text === BRIEF, "the tool returns the brief verbatim — raw markdown, not JSON");
ok(viaTool.result?.content?.[0]?.text === viaRes.result?.contents?.[0]?.text,
   "byte-for-byte what resources/read returns");
ok(env.audited.some((b) => b[1] === "brief" && b[3] === 1), "the call is audited under its own name");
const stray = await rpc(env, { method: "tools/call", params: { name: "brief", arguments: { offset: 5, limit: 1 } } });
ok(stray.result?.content?.[0]?.text === BRIEF, "stray arguments are ignored, not an error");

console.log("\n── the resource stays ──");
const rlist = await rpc(env, { method: "resources/read", params: { uri: "warehouse://brief" } });
ok(rlist.result?.contents?.[0]?.text === BRIEF, "the old spelling still resolves");

console.log("\n── no brief published ──");
const bare = envWith(null);
const missing = await rpc(bare, { method: "tools/call", params: { name: "brief" } });
ok(missing.error?.code === -32603 && /not published/.test(missing.error.message),
   "a bundle without brief.md is an error, the same one the resource gives");

console.log("\n── the instructions point at the tool ──");
const init = await rpc(env, { method: "initialize" });
ok(/Call the `brief` tool first/.test(init.result?.instructions ?? ""), "initialize says to call `brief` first");
ok(briefTool({}).description.includes("the owner"), "with no OWNER_NAME it says 'the owner'");

console.log(`\n${pass} passed, ${fail} failed`);
process.exit(fail ? 1 : 0);
