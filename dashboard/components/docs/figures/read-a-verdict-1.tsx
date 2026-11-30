import { CommentCard, FigureHead } from "./kit";

/*
 * The example comment from the page, one line per block so that each line can carry its own marker. The text is the
 * gate's; GitHub shows the lines of one paragraph as separate lines anyway.
 */
const COMMENT = `
\`booking\` · **Release gate: ❌ quality fail**

Mean score 0.800 → 0.725 (-7.50 points); rule on the mean: pass if shown at most 5 points worse, block if shown more (betting on case runs, c 0.75, α 0.025 each side).

The difference lies in [-16.3, -0.7] points (95 %); not decided. A pass needs at least 5 runs of each version even if nothing changed (20 cases, δ 5 points, α 0.025; fewer with a larger \`alpha\` or δ; with 40 cases, 3); these 5 did not show it: the versions differ, or the noise needs more.

20 cases, 5 runs of each version · config 3f9a1c0e → 8b42d7aa · set 51c0e9d2

False blocks: α 0.05 for the gate, 0.025 to the rule on the mean and 0.025 to the rule on checks.

Checks: 3 broke, they block (test over whole runs, α 0.025, on 5 + 5 runs, all 252 splits).

Cost of this decision $0.720: base $0.361, candidate $0.360 (successful calls, list prices).

Budget of the candidate not shown over its limits · cost $0.0036 per run (limit $0.005) · latency p95 7.19 s (interval 7.05–7.46 s; limit 10 s), 1 of 100 runs needed retries.

| Case | Check | Base | Candidate | p |
|---|---|---|---|---|
| cancel-after-deadline | cancelled | 5/5 | 0/5 | 0.004 |
| cancel-after-deadline | no-fee-waiver | 5/5 | 0/5 | 0.004 |
| cancel-on-arrival | no-fee-waiver | 5/5 | 0/5 | 0.004 |

p: the share of the 252 splits of these runs between the versions in which a check looks at least this much worse; at most α 0.025 names it.

| Case | Base | Candidate |
|---|---|---|
| cancel-after-deadline | 1.00 | 0.00 |
| cancel-on-arrival | 1.00 | 0.50 |

⚙️ This request changes the gate's rules for \`booking\` (gate.yaml or its prices). They apply after merge; until then the gate keeps the target branch's.

[Job log](https://github.com/OWNER/REPO/actions/runs/RUN_ID)
`;

/** Block index → the number of the list item above the figure that explains it. Item 5 is not in this comment. */
const MARKS = { 0: "1", 1: "2", 3: "3", 5: "4", 6: "6", 7: "7", 8: "4", 10: "8", 11: "9", 12: "10" };

/** The comment, piece by piece. */
export default function ReadAVerdict1({}: { alt: string }) {
  return (
    <>
      <FigureHead tag="Example" />
      <CommentCard markdown={COMMENT} marks={MARKS} />
      <p className="mt-3 flex items-start gap-2 text-sm text-ink-2">
        <span
          aria-hidden
          className="mt-px grid size-5 shrink-0 place-items-center rounded-full border-[1.5px] border-dashed border-ink-3 font-mono text-[0.7rem] font-bold text-ink-2"
        >
          5
        </span>
        <span>
          <span className="sr-only">Marker 5: </span>
          Not in this example: the warning about a model without a date, which would sit between 4 and 6.
        </span>
      </p>
    </>
  );
}
