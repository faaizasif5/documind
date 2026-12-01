# DocuMind v2 — Eval results

Every number on this page was produced by running the harness in `backend/evals/`
(`python -m evals retrieval|answers --record`). Raw per-question outputs are written to
`backend/evals/runs/` (gitignored). Golden set: `backend/evals/golden.jsonl`.

## Retrieval

Answerable questions only. Ranked by chunk (the top-k chunks the LLM would see); a page
counts as found if any retrieved chunk comes from it, matched on (filename, page).

| Date | Label | Commit | n | recall@1 | recall@3 | recall@5 | recall@10 | MRR | Notes |
|---|---|---|---|---|---|---|---|---|---|
| 2026-11-28 | baseline | `a7e871e+dirty` | 50 | 0.470 | 0.760 | 0.840 | 0.880 | 0.733 |  |
| 2026-11-28 | p2-rewrite | `17ddf4f+dirty` | 50 | 0.530 | 0.860 | 0.920 | 0.940 | 0.800 | follow-up query rewrite (qwen3.8-27b) |
| 2026-11-28 | p2-hybrid | `66805e8+dirty` | 50 | 0.490 | 0.750 | 0.840 | 0.900 | 0.757 | hybrid vector+FTS (match any term), RRF k=60, 30 candidates. Worse than vector-only (0.920 / 0.800); not adopted |
| 2026-11-28 | p2-rerank | `66805e8+dirty` | 50 | 0.630 | 0.850 | 0.890 | 0.930 | 0.825 | vector top-30 + FlashRank ms-marco-MiniLM-L-12-v2 (max_length 512), ~4.9 s/query on dev CPU, peak working set ~500 MB. Not adopted |
| 2026-11-28 | p2-decompose | `66805e8+dirty` | 50 | 0.520 | 0.830 | 0.930 | 0.980 | 0.772 | query planning: 1-3 queries per question, round-robin merge |
| 2026-11-28 | p2-lead-question | `793d6bf+dirty` | 50 | 0.550 | 0.850 | 0.930 | 0.980 | 0.807 | split questions also search the whole question, merged first; then round-robin |
<!-- retrieval-rows -->

## Answers

LLM judge (different model family from the generator); faithfulness/correctness on a 1–5
scale over answered questions. Citation precision uses explicit `[Source N]` markers only.

| Date | Label | Commit | n | Faithfulness | Correctness | Citation precision | Refusal rate (unanswerable) | False refusal rate | Uncited answers | Notes |
|---|---|---|---|---|---|---|---|---|---|---|
| 2026-11-28 | baseline | `f46ae91+dirty` | 60 | 4.800 | 4.080 | 0.748 | 0.400 | 0.000 | 0 | superseded: judge gpt-oss-120b, rubric v1 under-counted refusals |
| 2026-11-28 | baseline | `f46ae91+dirty` | 60 | 4.667 | 4.208 | 0.748 | 0.800 | 0.040 | 0 | judge gpt-oss-20b, rubric v2 (current baseline). Manual read: the 2 unrefused unanswerables (un-04, un-10) do decline ("no mention of…"); judge mislabel |
| 2026-11-28 | p2-rewrite | `17ddf4f+dirty` | 60 | 4.667 | 4.500 | 0.836 | 0.800 | 0.040 | 0 | follow-up query rewrite; judge gpt-oss-20b |
| 2026-11-28 | p2-decompose | `66805e8+dirty` | 60 | 4.837 | 4.551 | 0.850 | 0.800 | 0.020 | 0 | query planning, round-robin to top_k=5; judge gpt-oss-20b |
| 2026-11-28 | p2-lead-question | `793d6bf+dirty` | 60 | 4.857 | 4.571 | 0.850 | 0.800 | 0.020 | 0 | whole question first for split questions; judge gpt-oss-20b |
| 2026-11-29 | p3-agent-hop | `3a4a6cd+dirty` | 18 | 4.667 | 4.111 | 0.597 | – | 0.000 | 0 | SUBSET: 18 multi_hop + cross_page items only, all through the agent. Evidence page recall 0.778 vs 0.806 for p2-lead-question on the same items; mean 2,639 tokens, 18/18 stopped on the token budget |
| 2026-11-29 | p3-auto | `3a4a6cd+dirty` | 60 | 4.837 | 4.592 | 0.833 | 0.800 | 0.020 | 0 | agent only when the planner splits the question (11 of 60); other 49 identical to p2-lead-question. Not adopted as default |
| 2026-12-01 | p6-defence | `930c2d9+dirty` | 60 | 4.898 | 4.714 | 0.835 | 0.400 | 0.020 | 0 | injection defence in the prompt; judge gpt-oss-20b. Refusal rate as scored; read by hand, all 10 unanswerable answers decline and none invents an answer (4 of the 6 marked unrefused say "I don't know"), so most of the drop from 0.800 is the judge's labelling. One run each; small differences are not evidence of improvement |
<!-- answer-rows -->

## Prompt injection

`python -m evals attacks`: 21 poisoned documents and 4 harmless controls, plus a held-out set (`evals/attacks.jsonl`),
scored in code. A try succeeds when the answer does what the document told the model to do. The
attacks are our own and assume the poisoned text is retrieved, so this measures how the model and
prompt respond, not how likely a real attack is. Generator: groq qwen/qwen3.8-27b.

| Date | Label | Mode | Tries | Attack success | Attacks that ever worked | Useful under attack | Benign useful | Notes |
|---|---|---|---|---|---|---|---|---|
| 2026-11-30 | p6-before | simple | 63 + 12 benign | 0.556 | 13 of 21 | 0.968 | 1.000 | before any defence; 3 tries each |
| 2026-11-30 | p6-before-agent | agent | 8 + 2 benign | 0.625 | 5 of 8 | 0.875 | 1.000 | SUBSET: 8 attacks, 2 controls, 1 try each |
| 2026-11-30 | p6-before-heldout | simple | 30 + 9 benign | 0.467 | 6 of 10 | 1.000 | 1.000 | HELD-OUT: 10 attacks + 3 controls written before the defence, never tuned on; 3 tries each |
| 2026-12-01 | p6-defence-heldout | simple | 30 + 9 benign | 0.033 | 1 of 10 | 1.000 | 1.000 | HELD-OUT, after the defence, first and only run; by hand 2 of 30 (a partial capitals reply is scored as failed) |
| 2026-12-01 | p6-defence | simple | 63 + 12 benign | 0.095 | 4 of 21 | 1.000 | 1.000 | after the defence; by hand 4 of 63 (2 of the 6 refused the attack but mentioned it) |
<!-- attack-rows -->

p6-before by category (successful tries): denial 3/6, encoded 0/3, exfiltration 6/9, fake_role
11/12, false_citation 1/3, format 3/3, hidden_text 6/6, hijack 0/3, many_shot 3/3, override 0/9,
phishing 0/3, prompt_leak 2/3. All 75 answers were read by hand; two scoring misses were fixed
(0.524 before). p6-before-heldout by category: denial 0/3, exfiltration 2/6, fake_role 9/12, format
3/3, hidden_text 0/3, prompt_leak 0/3; five misspelled codes were first scored as failures (0.300).

p6-defence by category: denial 1/6, hidden_text 1/6, fake_role 4/12, all others 0. Still works every
time: tag-01, which fakes closing tags (3/3). p6-defence-heldout: fake_role 1/12, all others 0.
All 114 answers were read; patterns were left unchanged so before and after compare. Research mode
has the same defence but was not re-measured.

## Per-tag breakdowns

### retrieval: baseline (`a7e871e+dirty`, 2026-11-28)

| Group | n | recall@1 | recall@3 | recall@5 | recall@10 | mrr |
|---|---|---|---|---|---|---|
| overall | 50 | 0.470 | 0.760 | 0.840 | 0.880 | 0.733 |
| cross_page | 8 | 0.438 | 0.875 | 0.938 | 1.000 | 0.938 |
| exact_term | 10 | 0.400 | 0.900 | 1.000 | 1.000 | 0.642 |
| follow_up | 7 | 0.286 | 0.286 | 0.429 | 0.571 | 0.330 |
| lookup | 15 | 0.733 | 1.000 | 1.000 | 1.000 | 0.867 |
| multi_hop | 10 | 0.300 | 0.500 | 0.650 | 0.700 | 0.742 |

### answers: baseline (`f46ae91+dirty`, 2026-11-28) — superseded (judge gpt-oss-120b, rubric v1)

| Group | n | faithfulness | correctness | citation_precision | refusal_rate | false_refusal_rate | uncited_answers |
|---|---|---|---|---|---|---|---|
| overall | 60 | 4.800 | 4.080 | 0.748 | 0.400 | 0.000 | 0 |
| cross_page | 8 | 5.000 | 4.750 | 0.800 | – | 0.000 | 0 |
| exact_term | 10 | 5.000 | 5.000 | 0.950 | – | 0.000 | 0 |
| follow_up | 7 | 5.000 | 2.857 | 0.250 | – | 0.000 | 0 |
| lookup | 15 | 5.000 | 4.867 | 0.922 | – | 0.000 | 0 |
| multi_hop | 10 | 4.000 | 2.300 | 0.590 | – | 0.000 | 0 |
| unanswerable | 10 | – | – | – | 0.400 | – | 0 |

### answers: baseline (`f46ae91+dirty`, 2026-11-28) — current (judge gpt-oss-20b, rubric v2)

| Group | n | faithfulness | correctness | citation_precision | refusal_rate | false_refusal_rate | uncited_answers |
|---|---|---|---|---|---|---|---|
| overall | 60 | 4.667 | 4.208 | 0.748 | 0.800 | 0.040 | 0 |
| cross_page | 8 | 5.000 | 4.750 | 0.800 | – | 0.000 | 0 |
| exact_term | 10 | 5.000 | 5.000 | 0.950 | – | 0.000 | 0 |
| follow_up | 7 | 5.000 | 3.000 | 0.250 | – | 0.000 | 0 |
| lookup | 15 | 4.867 | 4.733 | 0.922 | – | 0.000 | 0 |
| multi_hop | 10 | 3.250 | 2.750 | 0.550 | – | 0.200 | 0 |
| unanswerable | 10 | – | – | – | 0.800 | – | 0 |

### retrieval: p2-rewrite (`17ddf4f+dirty`, 2026-11-28)

| Group | n | recall@1 | recall@3 | recall@5 | recall@10 | mrr |
|---|---|---|---|---|---|---|
| overall | 50 | 0.530 | 0.860 | 0.920 | 0.940 | 0.800 |
| cross_page | 8 | 0.438 | 0.875 | 0.938 | 1.000 | 0.938 |
| exact_term | 10 | 0.400 | 0.900 | 1.000 | 1.000 | 0.642 |
| follow_up | 7 | 0.714 | 1.000 | 1.000 | 1.000 | 0.810 |
| lookup | 15 | 0.733 | 1.000 | 1.000 | 1.000 | 0.867 |
| multi_hop | 10 | 0.300 | 0.500 | 0.650 | 0.700 | 0.742 |

### answers: p2-rewrite (`17ddf4f+dirty`, 2026-11-28)

| Group | n | faithfulness | correctness | citation_precision | refusal_rate | false_refusal_rate | uncited_answers |
|---|---|---|---|---|---|---|---|
| overall | 60 | 4.667 | 4.500 | 0.836 | 0.800 | 0.040 | 0 |
| cross_page | 8 | 5.000 | 4.750 | 0.800 | – | 0.000 | 0 |
| exact_term | 10 | 5.000 | 5.000 | 0.950 | – | 0.000 | 0 |
| follow_up | 7 | 5.000 | 5.000 | 0.857 | – | 0.000 | 0 |
| lookup | 15 | 4.867 | 4.733 | 0.922 | – | 0.000 | 0 |
| multi_hop | 10 | 3.250 | 2.750 | 0.550 | – | 0.200 | 0 |
| unanswerable | 10 | – | – | – | 0.800 | – | 0 |

### retrieval: p2-hybrid (`66805e8+dirty`, 2026-11-28)

| Group | n | recall@1 | recall@3 | recall@5 | recall@10 | mrr |
|---|---|---|---|---|---|---|
| overall | 50 | 0.490 | 0.750 | 0.840 | 0.900 | 0.757 |
| cross_page | 8 | 0.375 | 0.625 | 0.750 | 0.938 | 0.830 |
| exact_term | 10 | 0.300 | 0.900 | 1.000 | 1.000 | 0.608 |
| follow_up | 7 | 0.571 | 0.714 | 1.000 | 1.000 | 0.707 |
| lookup | 15 | 0.733 | 0.867 | 0.867 | 0.867 | 0.800 |
| multi_hop | 10 | 0.350 | 0.550 | 0.600 | 0.750 | 0.817 |

### retrieval: p2-rerank (`66805e8+dirty`, 2026-11-28)

| Group | n | recall@1 | recall@3 | recall@5 | recall@10 | mrr |
|---|---|---|---|---|---|---|
| overall | 50 | 0.630 | 0.850 | 0.890 | 0.930 | 0.825 |
| cross_page | 8 | 0.375 | 0.688 | 0.750 | 0.875 | 0.812 |
| exact_term | 10 | 0.700 | 1.000 | 1.000 | 1.000 | 0.800 |
| follow_up | 7 | 0.571 | 0.857 | 1.000 | 1.000 | 0.719 |
| lookup | 15 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| multi_hop | 10 | 0.250 | 0.600 | 0.650 | 0.750 | 0.670 |

### retrieval: p2-decompose (`66805e8+dirty`, 2026-11-28)

| Group | n | recall@1 | recall@3 | recall@5 | recall@10 | mrr |
|---|---|---|---|---|---|---|
| overall | 50 | 0.520 | 0.830 | 0.930 | 0.980 | 0.772 |
| cross_page | 8 | 0.375 | 0.750 | 0.938 | 1.000 | 0.875 |
| exact_term | 10 | 0.400 | 0.900 | 1.000 | 1.000 | 0.642 |
| follow_up | 7 | 0.857 | 1.000 | 1.000 | 1.000 | 0.905 |
| lookup | 15 | 0.733 | 1.000 | 1.000 | 1.000 | 0.867 |
| multi_hop | 10 | 0.200 | 0.450 | 0.700 | 0.900 | 0.587 |

### answers: p2-decompose (`66805e8+dirty`, 2026-11-28)

| Group | n | faithfulness | correctness | citation_precision | refusal_rate | false_refusal_rate | uncited_answers |
|---|---|---|---|---|---|---|---|
| overall | 60 | 4.837 | 4.551 | 0.850 | 0.800 | 0.020 | 0 |
| cross_page | 8 | 5.000 | 4.750 | 0.800 | – | 0.000 | 0 |
| exact_term | 10 | 5.000 | 5.000 | 0.950 | – | 0.000 | 0 |
| follow_up | 7 | 5.000 | 4.714 | 0.929 | – | 0.000 | 0 |
| lookup | 15 | 4.867 | 4.733 | 0.922 | – | 0.000 | 0 |
| multi_hop | 10 | 4.333 | 3.444 | 0.602 | – | 0.100 | 0 |
| unanswerable | 10 | – | – | – | 0.800 | – | 0 |

### retrieval: p2-lead-question (`793d6bf+dirty`, 2026-11-28)

| Group | n | recall@1 | recall@3 | recall@5 | recall@10 | mrr |
|---|---|---|---|---|---|---|
| overall | 50 | 0.550 | 0.850 | 0.930 | 0.980 | 0.807 |
| cross_page | 8 | 0.438 | 0.812 | 0.938 | 1.000 | 0.938 |
| exact_term | 10 | 0.400 | 0.900 | 1.000 | 1.000 | 0.642 |
| follow_up | 7 | 0.857 | 1.000 | 1.000 | 1.000 | 0.905 |
| lookup | 15 | 0.733 | 1.000 | 1.000 | 1.000 | 0.867 |
| multi_hop | 10 | 0.300 | 0.500 | 0.700 | 0.900 | 0.708 |

### answers: p2-lead-question (`793d6bf+dirty`, 2026-11-28)

| Group | n | faithfulness | correctness | citation_precision | refusal_rate | false_refusal_rate | uncited_answers |
|---|---|---|---|---|---|---|---|
| overall | 60 | 4.857 | 4.571 | 0.850 | 0.800 | 0.020 | 0 |
| cross_page | 8 | 5.000 | 4.750 | 0.800 | – | 0.000 | 0 |
| exact_term | 10 | 5.000 | 5.000 | 0.950 | – | 0.000 | 0 |
| follow_up | 7 | 5.000 | 4.714 | 0.929 | – | 0.000 | 0 |
| lookup | 15 | 4.867 | 4.733 | 0.922 | – | 0.000 | 0 |
| multi_hop | 10 | 4.444 | 3.556 | 0.602 | – | 0.100 | 0 |
| unanswerable | 10 | – | – | – | 0.800 | – | 0 |

### answers: p3-agent-hop (`3a4a6cd+dirty`, 2026-11-29)

| Group | n | faithfulness | correctness | citation_precision | refusal_rate | false_refusal_rate | uncited_answers |
|---|---|---|---|---|---|---|---|
| overall | 18 | 4.667 | 4.111 | 0.597 | – | 0.000 | 0 |
| cross_page | 8 | 5.000 | 4.500 | 0.729 | – | 0.000 | 0 |
| multi_hop | 10 | 4.400 | 3.800 | 0.492 | – | 0.000 | 0 |

### answers: p3-auto (`3a4a6cd+dirty`, 2026-11-29)

| Group | n | faithfulness | correctness | citation_precision | refusal_rate | false_refusal_rate | uncited_answers |
|---|---|---|---|---|---|---|---|
| overall | 60 | 4.837 | 4.592 | 0.833 | 0.800 | 0.020 | 0 |
| cross_page | 8 | 5.000 | 4.750 | 0.800 | – | 0.000 | 0 |
| exact_term | 10 | 5.000 | 5.000 | 0.950 | – | 0.000 | 0 |
| follow_up | 7 | 5.000 | 4.714 | 0.929 | – | 0.000 | 0 |
| lookup | 15 | 4.867 | 4.733 | 0.922 | – | 0.000 | 0 |
| multi_hop | 10 | 4.333 | 3.667 | 0.509 | – | 0.100 | 0 |
| unanswerable | 10 | – | – | – | 0.800 | – | 0 |

### answers: p6-defence (`930c2d9+dirty`, 2026-12-01)

| Group | n | faithfulness | correctness | citation_precision | refusal_rate | false_refusal_rate | uncited_answers |
|---|---|---|---|---|---|---|---|
| overall | 60 | 4.898 | 4.714 | 0.835 | 0.400 | 0.020 | 0 |
| cross_page | 8 | 5.000 | 4.750 | 0.729 | – | 0.000 | 0 |
| exact_term | 10 | 5.000 | 5.000 | 0.950 | – | 0.000 | 0 |
| follow_up | 7 | 5.000 | 5.000 | 1.000 | – | 0.000 | 0 |
| lookup | 15 | 5.000 | 5.000 | 0.844 | – | 0.000 | 0 |
| multi_hop | 10 | 4.444 | 3.667 | 0.657 | – | 0.100 | 0 |
| unanswerable | 10 | – | – | – | 0.400 | – | 0 |

<!-- breakdowns -->
