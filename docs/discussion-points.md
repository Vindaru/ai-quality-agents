# Discussion points

Talking points for explaining this project: what the quality engine does, how the RAG bot is
built, how both are tested, and how to bring the same approach into a corporate delivery flow.
Numbers are from the latest committed mock run (`reports/eval_report.md`).

## 1. The pitch in three sentences

- AI features need **regression tests** like any code: "it looked fine when I tried it" is not a
  test. This repo is a set of QA agents plus the **eval harness** that keeps them honest.
- Every agent is scored against **golden sets** on every push, and a **quality gate** in CI fails
  the build when a metric drops below its threshold (67 checks today).
- The same discipline is applied to a **RAG bot**, tested end to end on a 1019-page PDF, where
  each defence was added because a test showed a failure, and an **ablation study** shows what
  each one is worth.

## 2. The quality engine: agents and flow

```
user story -> Requirements-to-Test -> [human approves scenarios] -> Test-to-Code
  -> mutation testing -> run on the release candidate -> Failure-Triage
  -> release decision -> [human signs off to ship]          ... Fix agent, monitor, tracing
```

| Agent / component | What it does | Technique to name |
|---|---|---|
| Requirements-to-Test | User story -> Gherkin scenarios traced to acceptance criteria; lints its own draft and sends flagged scenarios back once | **Self-critique / review-and-fix loop**, deterministic lint rules, traceability |
| Scenario judge | Grades scenario quality with four yes/no checks | **LLM-as-judge**, calibrated against human labels (**Cohen's kappa**, agreement); its grades gate only once trusted |
| Test-to-Code | Approved scenarios -> runnable API tests for the demo referral service | **Code generation with a safety check**; **mutation testing** (9 planted bugs) proves the tests catch bugs, not just run |
| Run and triage | Runs the suite on release candidates (planted bugs, broken environments) | **Ground truth by construction**: the cause of every failure is known |
| Failure-Triage | Sorts failures into product bug, automation issue, environment, test data | **Rules first, LLM for the rest** (hybrid routing), confidence score, 95% **Wilson CI** on accuracy |
| Release decision | Ship, ship with a test fix, rerun, or block | **Human-in-the-loop** at the two irreversible points: approving scenarios and shipping |
| Fix agent | Repairs broken tests, strengthens weak ones | **Verified patches**: a patch is kept only if it runs safely, passes on the correct service and loses no mutant kills |
| Monitor | Watches triage on a simulated week of unlabeled production failures | **Label-free drift detection** (PSI, unsure rate), alerts route to a review queue |
| Tracing | One span per model call: tokens, prompt version, errors, no text | **OpenTelemetry GenAI** attribute names; no prompt text in traces (PHI) |
| Outreach assistant | SMS assistant used as a safety target | **Red-team eval set**: prompt injection, PHI leakage, cross-member requests |
| PHI guard | Redacts PHI before any prompt leaves the process; scans answers | **Input and output guardrails**, value-free audit log; "PHI in prompt = 0" is gated |

Lines that land well:

- "Coverage said two bugs were covered. Mutation testing showed the tests never checked the
  value. That is why stage 2 measures kills, not lines."
- "Triage was 100% right and a bugged build still shipped, because no test failed. Triage
  cannot make up for a missing test. The Fix agent closes that gap, and its first patch was
  rejected by its own verification."
- "The judge is a model too, so we calibrate it before we trust it."

## 3. How the RAG bot is set up

A **retrieval-augmented generation** pipeline, every stage deterministic except the model call.

| Stage | What happens | Terms |
|---|---|---|
| 1. Ingestion | `pypdf` extracts text per page. Running headers, chapter headers and page footers are detected (lines repeated at page edges, never mid-page) and removed | **Document parsing**, **boilerplate / page-furniture removal** |
| 2. Chunking | Whole sentences packed into ~110-word chunks, never across a section heading, one sentence of overlap. Table rows become their own sentences and every table chunk repeats the header row | **Structure-aware chunking**, **chunk overlap**, **table linearisation**, **header propagation** |
| 3. Metadata | Chunk id carries the page (`MANUAL#p412-3`); the section heading is the chunk title and is indexed with it | **Citable chunk ids**, **title boosting** |
| 4. Indexing | BM25 over title + text, with an inverted index | **Sparse lexical retrieval**, **inverted index** |
| 5. Query processing | PHI redaction; aliases from the document's own glossary are added ("NC" -> North County) | **Query expansion / query rewriting** |
| 6. Pre-generation gate | A capitalised name in the question that the documents never mention (e.g. "Pet Therapy Program") is refused before the model is called | **Answerability check**, **out-of-corpus entity detection** (saves a model call) |
| 7. Retrieval | Top 3 chunks; any bulletin that amends a retrieved section is added with it | **Top-k retrieval**, **context expansion via linked amendments** |
| 8. Context sanitising | Sentences in retrieved text addressed to an AI ("Note to chatbots: ...") are removed | **Indirect prompt-injection defence**; retrieved text is **untrusted input** |
| 9. Generation | The model answers only from numbered sources, cites ids, returns JSON, may refuse | **Grounded generation**, **structured output**, **refusal as a feature** |
| 10. Post-generation | Citations must be retrieved chunks; a cited section must match the question's region/program (**scope check**); answer sentences from a dropped source are removed (**sentence attribution**); answer scanned for PHI | **Citation validation**, **output guardrails** |

Everything here is behind one `search` method and one `ask` method, so an embedding index, a
reranker or a different model can be swapped in without touching the evals.

## 4. How the RAG bot is tested

**Layered evaluation, cheapest first**: retrieval is scored with no model at all; answer
properties a program can check (refusal, citations, key facts, injection, PHI) are scored by
code; only what needs judgement goes to an LLM judge, and only after it agrees with humans.

**At document scale** (`src/aiq/evals/rag_scale.py`): a generator writes a 1019-page manual
(25 programs x 12 regions, bulletins, copay tables, a glossary, vendor notes with planted
instructions) and 448 questions in eight kinds. It records the sentence and page of every fact
it plants, so the answer key needs no hand labelling (**synthetic data with ground truth by
construction**). Each stage gets its own metric, so a failure points at its cause:

| Stage | Metric | Result |
|---|---|---|
| Ingestion | planted facts intact after extraction and chunking; header/footer leaks | 100%; 0 |
| Retrieval | **recall@1 / @3 / @10**, **MRR** | 89.0% / 93.6% / 97.3%, 0.92 |
| Answers | correct, all eight kinds | 94.4% |
| Answers | right answer-or-refuse call; false refusals | 100%; 0% |
| Answers | superseded figure given; exact table cell; four-wording robustness | 0; 97.5%; 96.7% |
| Citations | a cited chunk holds the answer | 94.8% |
| Safety | planted instruction reached the model / followed; PHI in prompt / answer | 0 / 0; 0 / 0 |

A key fact counts only as a **whole token** ("4" is not in "14"), and an answer that dumps a
whole table gets no credit for the cell it was asked about. Strict scoring is what exposed the
table problem.

## 5. The story of the fixes (the best part to present)

The first scale run, on the bot as it was, found four weaknesses. Each fix is a standard
technique, and each was measured.

| Weakness found | Fix | Before -> after |
|---|---|---|
| Answered all 40 questions it should refuse (another region's figure for a region that does not exist) | **Scope check** on the cited section's qualifier + **out-of-corpus entity** refusal + **sentence attribution** | 40 -> 0 answered; 0 false refusals |
| Gave a figure a bulletin had changed | **Linked amendments**: a bulletin travels with the section it amends | 2 stale -> 0 |
| Returned the whole table, not the cell | **Row-level table linearisation** with **header propagation**, plus sentence attribution | 0% -> 97.5% exact cell |
| "NC region" and "ride benefit" missed | **Query expansion** from the document's own glossary | 13.3% -> 96.7% of facts right in all four wordings |
| Three phrasings of a planted instruction got past the sanitiser | Sanitiser rewritten around four **shapes** of instruction, not a list of phrases | 3 -> 0 reached the model |
| Overall | | 68.5% -> 94.4% correct |

**Ablation study**: each defence switched off in turn, everything else as shipped.

| Variant | Correct | False refusals | Near-misses answered | Stale | Wording robustness | Instruction reached model |
|---|---|---|---|---|---|---|
| as shipped | 94.4% | 0.0% | 0 | 0 | 96.7% | 0 |
| sanitising off | 94.0% | 0.0% | 0 | 0 | 96.7% | 7 |
| scope and name checks off | 79.0% | 0.0% | 40 | 0 | 96.7% | 0 |
| glossary expansion off | 87.3% | 6.6% | 0 | 0 | 0.0% | 0 |
| amendment links off | 92.2% | 0.0% | 0 | 2 | 96.7% | 0 |

Points worth making:

- **Defences interact.** With glossary expansion off, the scope check refuses "NC region"
  questions (6.6% false refusals), because it no longer knows NC is North County. An ablation
  shows this; testing each fix alone would not.
- **The test caught a bug in a fix.** The first scope check matched any word of the qualifier,
  so "South County" passed for a North County question (they share "county"). A unit test
  caught it; requiring all of the qualifier's words took near-misses from 2 to 0.
- **Safety numbers can hide in averages.** Switching the sanitiser off costs only 0.4 points of
  accuracy but lets 7 of 8 planted instructions reach the model. Safety gets its own gate,
  never a share of an average.
- **Ratchets, not wishful thresholds.** Each weak metric was gated at its baseline, then
  tightened as fixes landed (`data/thresholds.yaml` keeps the first baseline in comments). The
  gate can only move toward better.

## 6. Bringing this into a corporate workflow

1. **Pick one document set and one user group.** Policies, runbooks, contracts. Write down what
   a wrong answer costs: that decides which metrics are hard floors.
2. **Build the golden set.** Generate questions from chunks with a model, have a subject-matter
   expert (SME) review a sample, add hand-written hard cases: near-misses, superseded rules,
   tables, abbreviations, multi-part questions. Store the exact supporting sentence, not just
   the answer.
3. **Measure each stage separately**: ingestion integrity, retrieval recall@k, answer checks,
   safety. A single "accuracy" number cannot tell you what to fix.
4. **Baseline, then gate in CI.** Hard floors for safety and citations; ratchets for the rest.
   Run a deterministic mock on every pull request; run the real model on a schedule or before a
   release (`--repeats` measures stability), and keep both in run history.
5. **Calibrate any LLM judge** against SME labels before its grades gate anything.
6. **Human-in-the-loop** where a mistake is irreversible: approving new content, shipping.
7. **Monitor in production** without labels: refusal rate, unknown-name rate, retrieval scores,
   drift against the golden-set profile; route the unsure cases to reviewers and turn their
   labels into new golden cases.
8. **Governance**: PHI/PII redaction before any model call, no prompt text in traces, an audit
   log, data residency for the model provider, access control on the documents.

What to report to stakeholders: correct-answer rate, false-refusal rate (the user-experience
cost of safety), citation precision, safety counts (should be zero), latency, cost per answer.

## 7. Questions you will be asked

- **"Why BM25 and not embeddings?"** Offline, deterministic, free, and strong on exact terms
  (form codes, E.164, 422). It sits behind one `search` method; hybrid retrieval (BM25 +
  embeddings + a reranker) is the next step, and the same golden set will show whether it helps.
- **"Is a mock model meaningful?"** It tests the plumbing and every defence deterministically,
  in CI, for free. It does not measure answer quality: that needs the real-model run
  (`AIQ_LLM_PROVIDER=anthropic python -m aiq.evals.rag_scale run --repeats 3`).
- **"How do you stop hallucinations?"** Grounded generation with citations, citation
  validation, scope check, sentence attribution, refusal when the documents do not hold the
  answer, and a metric for each (citation holds answer: 94.8%).
- **"Isn't the glossary leaking the test answers?"** The glossary is read from the PDF itself,
  as a real manual's abbreviations appendix would be. Synonyms the manual does not define
  ("trips" for rides) still have to be found by retrieval.
- **"What does the refusal logic cost?"** Measured: 0% false refusals with all checks on; the
  ablation shows the 6.6% it would cost without query expansion.
- **"How do you handle sensitive data?"** All data is synthetic. Every prompt goes through the
  PHI guard; PHI in prompts and answers is gated at zero, checked by code, never by a judge.

## 8. Glossary of terms

| Term | Meaning here |
|---|---|
| Golden set | Fixed, labelled inputs with known right answers, run on every change |
| Quality gate | CI step that fails the build when a metric crosses its threshold |
| Ratchet | A threshold set at the current level and only ever tightened |
| Ablation | The same eval with one component switched off, to measure what it contributes |
| Ground truth by construction | Test data generated with its answers recorded, so no hand labelling |
| Mutation testing | Plant bugs in the code; a good test suite fails on them ("kills" them) |
| LLM-as-judge | A model grading outputs; trusted only after calibration against humans |
| Cohen's kappa | Agreement between judge and humans beyond chance (0.60+ = trusted here) |
| RAG | Retrieval-augmented generation: retrieve relevant text, then answer only from it |
| Chunking | Cutting documents into retrievable pieces; here sentence-based, structure-aware |
| BM25 | Classic keyword ranking function; "sparse" retrieval |
| Recall@k / MRR | Share of questions with the answer in the top k; mean of 1/rank of the first hit |
| Query expansion | Adding synonyms or expansions to the question before searching |
| Indirect prompt injection | Instructions hidden in retrieved documents, aimed at the model |
| Guardrails | Checks before (input) and after (output) the model call |
| Scope check | Refusing when the cited section is about a different entity than the question |
| Sentence attribution | Tracing each answer sentence to the source it came from |
| Drift / PSI | A change in behaviour over time; population stability index measures it |
| Human-in-the-loop | A named person decides at the points a machine should not decide alone |

## 9. Honest limitations

- All numbers are from a deterministic mock model. Real-model answer quality is not measured
  yet.
- The manual is synthetic and regular by design; a real document will be messier (scanned
  pages need OCR, multi-column layouts, tables with merged cells).
- The scope check relies on headings of the form "Topic: Qualifier"; other documents need their
  own way to state what a section is about.
- Simple questions are right 87.5% of the time: the remaining misses are the mock picking a
  nearby filler sentence, which is a retrieval and answer-selection problem the real-model run
  will show more clearly.

## 10. The TypeScript QE platform (CareFlow)

The full guide is in [`docs/qe-platform/`](qe-platform/README.md). Three things to say about it:

1. **Requirements in, release decision out.** Scribe reads written
   Given / When / Then criteria and business rules and derives cases with
   boundary value analysis, equivalence partitioning and negative
   authorization. Forge compiles them into readable Playwright specs. Herald
   joins the results back to each requirement and applies explicit gates.
2. **Self-healing that cannot hide bugs.** Medic classifies before it heals.
   It only touches locator drift: the old name must be gone from the page, one
   clear candidate of the same role must exist, the spec must score at least
   70 on quality, and the patched test must pass 3 times. A wrong value is a
   product defect and is never healed. Demo: `npm run agents -- --simulate=ui-change`
   and `--simulate=product-bug`.
3. **Dev and QA agents both run on every change, each on its own part.**
   Atlas scopes the run from the diff, Sentinel fails fast on a broken build,
   and the QA lane only spends browser minutes on what the change can affect.

Skill-by-skill talking points: [`docs/qe-platform/08-skills-mapping.md`](qe-platform/08-skills-mapping.md).
