import { expect, mock, test } from "claude-code/testing";
import type { On, SessionMeasureInput } from "claude-code";

const PATH = "/state/claude-usage-limits/s1.jsonl";

const measure = (
  percentUsed: number,
  changed: SessionMeasureInput["changed"] = ["rateLimits"],
) => ({
  context: { window: 1_000_000 } as SessionMeasureInput["context"],
  rateLimits: [
    { kind: "seven_day", percentUsed, resetsAt: "2026-12-21T09:00:00Z" },
  ],
  changed,
});

const engine = (
  on: On,
  files: Map<string, string>,
  env: Record<string, string> = { XDG_STATE_HOME: "/state" },
) => {
  mock.env(on, env);
  mock.clock(on, { now: Date.parse("2026-12-16T05:00:00Z") });
  on("session.id", () => ({ value: "s1" }));
  on("session.measure", (_, e) => ({ changed: e.changed }));
  on("fs.exists", (_, e) => ({ value: files.has(e.path) }));
  on("fs.read", (_, e) => ({ value: files.get(e.path) ?? "" }));
  on("fs.write", (_, e) => {
    files.set(e.path, String(e.text));
    return { value: undefined };
  });
};

const percents = (files: Map<string, string>, path = PATH) =>
  (files.get(path) ?? "")
    .split("\n")
    .filter((line) => line.startsWith('{"at"'))
    .map((line) => JSON.parse(line).limits[0].percentUsed);

test("消費率が動くたびに 1 行足す", async ($, on) => {
  const files = new Map<string, string>();
  engine(on, files);
  await $.session.measure(measure(27));
  await $.session.measure(measure(28));
  expect(percents(files)).toEqual([27, 28]);
  expect(JSON.parse(files.get(PATH)!.split("\n")[0]!).at).toBe(
    "2026-12-16T05:00:00.000Z",
  );
});

test("同じ値と、ほかの項目だけが動いた計測は残さない", async ($, on) => {
  const files = new Map<string, string>();
  engine(on, files);
  await $.session.measure(measure(27));
  await $.session.measure(measure(27));
  await $.session.measure(measure(28, ["context"]));
  expect(percents(files)).toEqual([27]);
});

test("書きかけの行の後ろにも続けて書く", async ($, on) => {
  const files = new Map([[PATH, '{"at":']]);
  engine(on, files);
  await $.session.measure(measure(27));
  expect(files.get(PATH)!.startsWith('{"at":\n{"at":"2026')).toBe(true);
});

test("XDG_STATE_HOME が無ければ ~/.local/state に書く", async ($, on) => {
  const files = new Map<string, string>();
  engine(on, files, { HOME: "/home/me" });
  await $.session.measure(measure(27));
  expect([...files.keys()]).toEqual([
    "/home/me/.local/state/claude-usage-limits/s1.jsonl",
  ]);
});
