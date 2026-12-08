
## Chapter 2 — Tools and the retriever (12 min)

**Goal:** wrap your tools so Strands can call them without Strands owning validation or authority.

| Your code today | Strands construct |
|---|---|
| `Tool<A>` and `defineTool` (`tools/types.ts`, `tools/define.ts`): zod `args`, `risk`, `tier`, `handleArgs`, `policy`, `run` | `tool({ name, description, inputSchema, callback })`. Only name, description, schema and callback exist. No risk, tier or policy fields |
| `RegisteredTool.schema.parameters`, from `z.toJSONSchema` | `inputSchema` accepts a Zod schema **or a plain JSON Schema object**. With plain JSON Schema the callback gets `unknown` and no runtime validation is done by the SDK |
| `ToolRegistry`, `registerTools`, `TOOL_CATALOGUE` (`tools/registry.ts`), including the startup check that every tool has a case file and no identity field in any schema | `new Agent({ tools: [...] })`. No registry checks. Keep your `registerTools` and build the Strands tool list from its output |
| `ToolResult` `{ ok, data }` or `{ ok: false, error }` | `ToolResultBlock` `{ toolUseId, status: 'success' or 'error', content, error? }`. A returned string or JSON-serialisable value becomes the result. A thrown exception is caught and becomes an error result; the exact message text is **UNVERIFIED** |
| `ToolContext` (`auth`, `sor`, `retriever`, `pack`, `handles`) | `callback(input, context)`. `context` has `toolUse`, `agent`, `invocationState`, `cancelSignal`. Pass your own context through `invocationState` (**MINE**) |
| `Retriever.search(query, { pack, k })` (`ports/retriever/port.ts`), `KeywordRetriever`, tool `kb_search` capped at `KB_MAX_K = 5` | No retriever abstraction in the TS docs I read. A `retrieve`-style tool is not documented for TS (**UNVERIFIED**). The port stays and `kb_search` stays as an ordinary tool |
| `ToolExecutor.execute` (`agent/executor.ts`): action log entry before the run | The tool callback, wrapped (chapter 3) |

**What survives unchanged:** `Retriever`, `KeywordRetriever`, `TIERS`, every `policy` and `run`, `findIdentityProperty`, `registerTools`. **Replaced:** only the thin shell that exposes a tool to the model. **Harder:** Strands's own zod validation would run before your gate's ordering (`knownTool`, then `noIdentityField`, then `schema`), so a model that supplies `customer_id` could get a generic schema error instead of `identity_in_args`. When Strands validates relative to `BeforeToolCallEvent` is **UNVERIFIED**. The adapter below avoids the question by giving Strands a plain JSON Schema and letting your gate call `RegisteredTool.parse`.

```ts
import { tool } from '@strands-agents/sdk'

// MINE: one adapter for every RegisteredTool. Strands only sees name, description, JSON schema.
const toStrandsTool = (t: RegisteredTool) =>
  tool({
    name: t.schema.name,
    description: t.schema.description,
    inputSchema: t.schema.parameters as never,   // plain JSON Schema, so no SDK-side validation
    callback: async (input, context) => runThroughGate(t, input, context!),  // chapter 3
  })
```

**Check yourself**

1. *Where do tier, risk and policy live once you use Strands tools?* Not in Strands. They stay on your `RegisteredTool` and in `TIERS`; the Strands tool is a shell, and the gate hook reads your registry.
2. *The retriever returns untrusted text. Does Strands treat it as data?* No. Strands passes the tool result to the model as it is. Your `mark-untrusted` guard still has to wrap it, which you can do in `AfterToolCallEvent` (chapter 6).
3. *Why keep `registerTools`' case-file check?* It enforces "no tool without an eval" (`registry.ts`). Strands will register anything you hand it.

---

