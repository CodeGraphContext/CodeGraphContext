import test from "node:test";
import assert from "node:assert/strict";
import { connectWithRetry, connectionFailure } from "../mcp/startup";

test("diagnose an occupied or unavailable engine port without exposing stderr", () => {
  const busy = connectionFailure("/opt/cgc", "secret EADDRINUSE 127.0.0.1:8131");
  assert.match(busy, /\/opt\/cgc via MCP stdio/);
  assert.match(busy, /Free port 8131/);
  assert.doesNotMatch(busy, /secret|8080/);
  assert.match(connectionFailure("cgc", "ECONNREFUSED 127.0.0.1:7687"), /Start the database/);
  assert.match(connectionFailure("cgc", "spawn cgc ENOENT"), /executable path/);
  assert.doesNotMatch(connectionFailure("cgc", "unknown error"), /port/i);
});

test("activation finishes before an explicit retry and updates status on reconnect", async () => {
  const states: boolean[] = [];
  let retry!: (choice: string) => void;
  const choice = new Promise<string>(resolve => { retry = resolve; });
  await connectWithRetry({
    async start() { if (!states.length) throw new Error("offline"); },
    status: online => states.push(online),
    prompt: () => choice,
    settings: () => assert.fail(),
    output: () => assert.fail(),
  });
  assert.deepEqual(states, [false]);
  retry("Retry");
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(states, [false, true]);
});

for (const action of ["Open Settings", "Show Output", undefined]) {
  test(`startup choice ${action} does not restart the engine`, async () => {
    const log: string[] = [];
    await connectWithRetry({
      async start() { log.push("start"); throw new Error("offline"); },
      status: () => {},
      prompt: async () => action,
      settings: () => log.push("Open Settings"),
      output: () => log.push("Show Output"),
    });
    assert.deepEqual(log, action ? ["start", action] : ["start"]);
  });
}
