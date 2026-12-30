# Patient counts

Made with Clinical Research Copilot (http://localhost:8000) on 2026-12-30 02:51 UTC.

## 1. What share of patients with diabetes took metformin?

| Group | Patients |
| --- | ---: |
| Patients with Diabetes | 382 |
| Patients with Diabetes who took metformin | 215 |

- Patients with Diabetes who took metformin: **56.3%** of 382 patients with Diabetes. The other 167 are not in this group.

Checked by privacy rules and AI. AI models used: openai/gpt-oss-120b, qwen/qwen3.8-27b.

Exact filters:

```json
{"condition":"44054006"}
{"condition":"44054006","drug":"metformin"}
```

## 2. Compare men and women who took lisinopril.

| Group | Patients |
| --- | ---: |
| Male patients who took lisinopril | 478 |
| Female patients who took lisinopril | 352 |

- **126** more patients in the first group than in the second.

Checked by privacy rules and AI. AI models used: openai/gpt-oss-120b, qwen/qwen3.8-27b.

Exact filters:

```json
{"drug":"lisinopril","gender":"M"}
{"drug":"lisinopril","gender":"F"}
```

## 3. What share of tamoxifen patients are women?

| Group | Patients |
| --- | ---: |
| Patients who took tamoxifen | 26 |
| Female patients who took tamoxifen | Kept private |

- Female patients who took tamoxifen: This cohort differs from one you already asked about by fewer than 10 patients, so the two answers together could single someone out.

Checked by privacy rules and AI. AI models used: openai/gpt-oss-120b, qwen/qwen3.8-27b.

Exact filters:

```json
{"drug":"tamoxifen"}
{"drug":"tamoxifen","gender":"F"}
```

## About these numbers

- The 3,539 patients are synthetic. This is a research demo, not medical advice.
- Groups of fewer than 10 patients are never shown. An answer is also kept private if it would reveal such a group together with earlier answers.
- “Took” means that the data has a prescription for the drug, and the first dose is the date of the first one. A lab limit is met if any recorded result meets it.
- Code counted the patients, worked out the percentages and wrote this report. AI only helped to read the questions and to look for privacy risks.
- Data: Synthea Coherent Data Set, MITRE, CC BY 4.0, https://registry.opendata.aws/synthea-coherent-data/, cleaned and with shifted dates.
