import { strToU8, zipSync } from "fflate";
import { describe, expect, it } from "vitest";
import { compareCases, gateArtifact, latest, naiveVerdict, parseArtifact, parseCases, setChange, summarize, type Rec } from "../lib/artifact";

const rec = (fields: Partial<Rec> & Pick<Rec, "case">): Rec => ({ rep: 0, config_hash: "c1", score: 1, hits: {}, ...fields });
const lines = (rs: Rec[]) => rs.map((r) => JSON.stringify(r)).join("\n") + "\n";

const verdict = {
  outcome: "quality fail",
  exit_code: 10,
  base_mean: 1,
  candidate_mean: 0.5,
  diff_pp: -50,
  base_config: "c1",
  candidate_config: "c2",
  cost_usd: { base: 0.01, candidate: 0.02 },
};

describe("gateArtifact", () => {
  it("reads the gate's name and the attempt out of the artifact's name", () => {
    expect(gateArtifact("release-gate-1")).toEqual({ gate: "", attempt: 1 });
    expect(gateArtifact("release-gate-support-3")).toEqual({ gate: "support", attempt: 3 });
    expect(gateArtifact("release-gate-v2-1")).toEqual({ gate: "v2", attempt: 1 });
    expect(gateArtifact("coverage-1")).toBeNull();
    expect(gateArtifact("release-gate")).toBeNull();
    // runs the gate shares between jobs, and a refresh: no verdicts
    expect(gateArtifact("llm-release-gate-runs-support-0123456789abcdef-0123456789abcdef")).toBeNull();
    expect(gateArtifact("llm-release-gate-base-support-1")).toBeNull();
  });
});

describe("parseArtifact", () => {
  const base = [
    rec({ case: "book", trace: { steps: [{ seq: 0, kind: "llm", actor: "agent", text: "Booked." }] } }),
    rec({ case: "receipt", hits: { company: true, total: true }, trace: null }),
  ];
  const candidate = [
    rec({ case: "book", config_hash: "c2", score: 0, hits: { state: false } }),
    rec({ case: "receipt", config_hash: "c2", hits: { company: true, total: true } }),
  ];
  const zip = zipSync({
    "verdict.json": strToU8(JSON.stringify(verdict)),
    "comment.md": strToU8("**Release gate: ❌ quality fail**"),
    "base.jsonl": strToU8(lines(base) + '{"case": "cut off by a cra'),
    "candidate.jsonl": strToU8(lines(candidate)),
    "candidate.native.jsonl": strToU8("not read"),
  });

  it("reads the verdict, the comment and the records, skipping a broken line", () => {
    const p = parseArtifact(zip);
    expect(p.verdict?.outcome).toBe("quality fail");
    expect(p.comment).toContain("quality fail");
    expect(p.base.map((r) => r.case)).toEqual(["book", "receipt"]);
    expect(p.base[1].trace).toBeNull();
    expect(p.candidate).toHaveLength(2);
  });

  it("summarizes a verdict", () => {
    expect(summarize(parseArtifact(zip))).toEqual({
      outcome: "quality fail",
      exit_code: 10,
      base_mean: 1,
      candidate_mean: 0.5,
      diff_pp: -50,
      cost: 0.03,
      same_version: false,
    });
  });

  it("reads a verdict of the former naive rule, as old pull requests keep it", () => {
    const naive = { ...verdict, limit_pp: 5, rule: "naive rule: block if the mean drops by more than 5 points", threshold_pp: 5, relative: false, mean: null, runs_per_case: { base: 1, candidate: 1 } };
    const p = parseArtifact(zipSync({ "verdict.json": strToU8(JSON.stringify(naive)) }));
    expect([p.verdict?.mean, p.verdict?.limit_pp, p.verdict?.rule]).toEqual([null, 5, naive.rule]);
    expect(summarize(p)).toMatchObject({ outcome: "quality fail", diff_pp: -50, cost: 0.03 });
    // 17.–24.10.: no `mean` key, and a rule without the "naive rule" prefix
    const older = parseArtifact(zipSync({ "verdict.json": strToU8(JSON.stringify({ ...verdict, limit_pp: 5, rule: "block if the mean drops by more than 5 points" })) }));
    expect([naiveVerdict(p.verdict), naiveVerdict(older.verdict)]).toEqual([true, true]);
    const betting = { ...verdict, mean: { lower: -0.1, upper: 0.02, delta: 0.05, decided_at: null } };
    const unchanged = { outcome: "unchanged", exit_code: 0, base_mean: null, candidate_mean: null, diff_pp: null };
    const noBase = { outcome: "no base", exit_code: 0, base_mean: null, candidate_mean: 0.75, diff_pp: null };
    expect([betting, unchanged, noBase, null].map((v) => naiveVerdict(v as never))).toEqual([false, false, false, false]);
  });

  it("summarizes a version the request did not change", () => {
    const verdict = { outcome: "unchanged", exit_code: 0, base_mean: null, candidate_mean: null, diff_pp: null, base_config: "a", candidate_config: "a" };
    const p = parseArtifact(zipSync({ "verdict.json": strToU8(JSON.stringify(verdict)) }));
    expect(summarize(p)).toEqual({ outcome: "unchanged", exit_code: 0, base_mean: null, candidate_mean: null, diff_pp: null, cost: null, same_version: true });
  });

  it("summarizes a candidate without a base version", () => {
    const verdict = { outcome: "no base", exit_code: 0, base_mean: null, candidate_mean: 0.75, diff_pp: null, base_config: null, candidate_config: "b" };
    const p = parseArtifact(zipSync({ "verdict.json": strToU8(JSON.stringify(verdict)) }));
    expect(summarize(p)).toMatchObject({ outcome: "no base", exit_code: 0, candidate_mean: 0.75, same_version: null });
  });

  it("summarizes a pass on a test set the request changed", () => {
    const change = { files: ["golden/a.yaml"], added: [], removed: [], edited: ["a"], outcome: "unchanged" };
    const verdict = { outcome: "set changed", exit_code: 13, base_mean: null, candidate_mean: null, diff_pp: null, base_config: "a", candidate_config: "a", set_change: change };
    const p = parseArtifact(zipSync({ "verdict.json": strToU8(JSON.stringify(verdict)) }));
    expect(summarize(p)).toMatchObject({ outcome: "set changed", exit_code: 13, base_mean: null, same_version: true });
    expect(setChange(change)).toBe("edited: a");
    const many = ["a", "b", "c", "d", "e", "f", "g"];
    expect(setChange({ ...change, added: many, edited: [] })).toBe("added: a, b, c, d, e and 2 more");
    expect(setChange({ ...change, edited: [] })).toBe("files: golden/a.yaml");
    expect(setChange({ ...change, files: ["golden/a.yaml"], edited: [], manifest: "removed" })).toBe("manifest dropped");
  });

  it("calls a run without a verdict an infra error", () => {
    const p = parseArtifact(zipSync({ "comment.md": strToU8("**Release gate: ⚠️ infra error**"), "base.jsonl": strToU8(lines(base)) }));
    expect(p.verdict).toBeNull();
    expect(summarize(p)).toMatchObject({ outcome: "infra error", exit_code: 20, base_mean: null, same_version: null });
  });
});

describe("latest", () => {
  it("keeps the last record without an error, else the last one", () => {
    const rs = [
      rec({ case: "a", score: 0.1 }),
      rec({ case: "a", score: null, error: "timeout" }),
      rec({ case: "b", error: "first" }),
      rec({ case: "b", error: "second" }),
      rec({ case: "c", error: "first" }),
      rec({ case: "c", score: 0.7 }),
    ];
    const by = Object.fromEntries(latest(rs).map((r) => [r.case, r]));
    expect(by.a.score).toBe(0.1);
    expect(by.b.error).toBe("second");
    expect(by.c.score).toBe(0.7);
  });
});

describe("compareCases", () => {
  it("puts changed cases first, the most worsened at the top, and names the checks that flipped", () => {
    const base = [
      rec({ case: "same", hits: { x: true } }),
      rec({ case: "worse", hits: { x: true, y: true } }),
      rec({ case: "slightly", score: 1, hits: { x: true } }),
      rec({ case: "better", score: 0, hits: { x: false } }),
    ];
    const candidate = [
      rec({ case: "same", hits: { x: true } }),
      rec({ case: "worse", score: 0, hits: { x: true, y: false } }),
      rec({ case: "slightly", score: 0.5, hits: { x: true } }),
      rec({ case: "better", score: 1, hits: { x: true } }),
    ];
    const rows = compareCases(base, candidate);
    expect(rows.map((r) => r.case)).toEqual(["worse", "slightly", "better", "same"]);
    expect(rows[0].flipped).toEqual(["y"]);
    expect(rows[1].flipped).toEqual([]);
    expect(rows[3].changed).toBe(false);
  });

  it("compares repetitions by their mean and share of passing checks", () => {
    const base = [rec({ case: "a", rep: 0, score: 1, hits: { x: true } }), rec({ case: "a", rep: 1, score: 0, hits: { x: false } })];
    const candidate = [rec({ case: "a", rep: 0, score: 0, hits: { x: false } }), rec({ case: "a", rep: 1, score: 1, hits: { x: true } })];
    const [row] = compareCases(base, candidate);
    expect(row.baseMean).toBe(0.5);
    expect(row.flipped).toEqual([]);
    expect(row.changed).toBe(false);
  });

  it("counts a case that errs on one side only as changed", () => {
    const [row] = compareCases([rec({ case: "a" })], [rec({ case: "a", error: "boom" })]);
    expect(row.changed).toBe(true);
  });
});

describe("parseCases", () => {
  const files = (prefix: string) =>
    zipSync({
      [`${prefix}book-desk.yaml`]: strToU8("id: book-desk\ninput:\n  case: inputs/book-desk.yaml\n  world: inputs/world.json\nexpected:\n  booked: D-1\n"),
      [`${prefix}receipt.yaml`]: strToU8("id: X51\ninput:\n  text: inputs/X51.txt\n  image: inputs/X51.jpg\n"),
      [`${prefix}notes.yaml`]: strToU8("just: notes\n"),
      [`${prefix}inputs/book-desk.yaml`]: strToU8("ticket: Anna wants a desk on Wednesday.\n"),
      [`${prefix}inputs/world.json`]: strToU8('{"spaces": 3}'),
      [`${prefix}inputs/X51.txt`]: strToU8("TOTAL 7.60"),
      [`${prefix}inputs-url.txt`]: strToU8("https://github.com/acme/app/releases/download/set-1/{name}\n"),
    });

  it.each(["", "cases/"])("reads the case files and their text inputs (%s)", (prefix) => {
    const cases = parseCases(files(prefix));
    expect(Object.keys(cases).sort()).toEqual(["X51", "book-desk"]);
    expect(cases["book-desk"].spec.expected).toEqual({ booked: "D-1" });
    expect(cases["book-desk"].inputs.case.parsed).toEqual({ ticket: "Anna wants a desk on Wednesday." });
    expect(cases["book-desk"].inputs.world.parsed).toEqual({ spaces: 3 });
    expect(cases.X51.inputs.text).toEqual({ path: "inputs/X51.txt", text: "TOTAL 7.60", parsed: undefined });
    expect(cases.X51.inputs.image).toEqual({ path: "inputs/X51.jpg", url: "https://github.com/acme/app/releases/download/set-1/X51.jpg" });
  });

  it("reads YAML as the gate does, normalises ./ and says when a text input is too large", () => {
    const zip = zipSync({
      "c.yaml": strToU8("id: c\ninput:\n  a: ./inputs/a.txt\n  big: inputs/big.txt\n  odd: 7\nexpected:\n  ok: yes\n"),
      "inputs/a.txt": strToU8("hi"),
      "inputs/big.txt": strToU8("x".repeat(70 * 1024)),
      "inputs-url.txt": strToU8("https://x.example/{path}?n={name}"),
      "list.yaml": strToU8("- not a case\n"),
    });
    const c = parseCases(zip).c;
    expect(c.spec.expected).toEqual({ ok: true });
    expect(c.inputs).toEqual({ a: { path: "inputs/a.txt", text: "hi", parsed: undefined }, big: { path: "inputs/big.txt", large: true } });
  });

  it("encodes file names in links", () => {
    const zip = zipSync({ "a.yaml": strToU8("id: a\ninput:\n  image: inputs/a b#c.jpg\n"), "inputs-url.txt": strToU8("https://x.example/{path}") });
    expect(parseCases(zip).a.inputs.image.url).toBe("https://x.example/inputs/a%20b%23c.jpg");
  });

  it("links only to https", () => {
    const zip = zipSync({ "a.yaml": strToU8("id: a\ninput:\n  image: inputs/a.jpg\n"), "inputs-url.txt": strToU8("javascript:alert(1)//{name}") });
    expect(parseCases(zip).a.inputs.image).toEqual({ path: "inputs/a.jpg", url: undefined });
  });
});
