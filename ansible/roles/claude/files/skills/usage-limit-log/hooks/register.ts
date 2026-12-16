import type { Register, SessionRateLimit } from "claude-code";

type Row = { at: string; session: string; limits: SessionRateLimit[] };

const lastLimits = (log: string): string | undefined => {
  const line = log.trimEnd().split("\n").at(-1);
  if (!line) return undefined;
  try {
    return JSON.stringify((JSON.parse(line) as Row).limits);
  } catch {
    // 書きかけの行が残っていても、次の値は記録する。
    return undefined;
  }
};

export const register: Register = (on) => {
  on("session.measure", async ($, e, next) => {
    const result = await next(e);
    if (!e.changed.includes("rateLimits") || e.rateLimits.length === 0)
      return result;

    const state =
      (await $.env.get("XDG_STATE_HOME")) ||
      `${await $.env.get("HOME")}/.local/state`;
    const session = await $.session.id();
    // $.fs には追記が無く、読んで書き直す。並行するセッションの行を消さないように、セッションごとに分ける。
    const path = `${state}/claude-usage-limits/${session}.jsonl`;
    const log = (await $.fs.exists(path)) ? await $.fs.read(path) : "";
    // mod の再読み込みや再開の直後は、値が同じでも changed に入る。
    if (lastLimits(log) === JSON.stringify(e.rateLimits)) return result;

    const row: Row = {
      at: new Date(await $.clock.now()).toISOString(),
      session,
      limits: e.rateLimits,
    };
    const head = log === "" || log.endsWith("\n") ? log : `${log}\n`;
    await $.fs.write(path, `${head}${JSON.stringify(row)}\n`);
    return result;
  });
};
