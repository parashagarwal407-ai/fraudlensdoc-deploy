# FraudLensDoc

### Document Forensics and Fraud-Ring Discovery for Indian Lending

_Formerly DocTrace Rings. The repository and the Python package keep the name `doctrace`._

FraudLensDoc is an open-source prototype designed to help lending institutions identify suspicious modifications in financial documents and discover potential coordination patterns across multiple loan applications.

It combines PDF integrity analysis, bank-document provenance checks, document-level evidence scoring, and cross-application similarity analysis into one reviewer-oriented workflow.

> **Disclaimer:** FraudLensDoc is a decision-support prototype. It does not establish fraud, determine borrower intent, or automatically make lending decisions.

---

## Live site

[Open the deployed website](https://fraudlensdoc2026.streamlit.app/)

## Table of Contents

- [Overview](#overview)
- [The Problem](#the-problem)
- [How FraudLensDoc Works](#how-fraudlensdoc-works)
- [Key Features](#key-features)
- [System Architecture](#system-architecture)
- [Risk Assessment](#risk-assessment)
- [Reviewer Dashboard](#reviewer-dashboard)
- [Technology Stack](#technology-stack)
- [Installation](#installation)
- [Running FraudLensDoc](#running-fraudlensdoc)
- [Docker](#docker)
- [Benchmark and Evaluation](#benchmark-and-evaluation)
- [Project Structure](#project-structure)
- [Privacy and Responsible Use](#privacy-and-responsible-use)
- [Limitations](#limitations)
- [Roadmap](#roadmap)
- [Contributing](#contributing)
- [Team](#team)
- [References](#references)
- [License](#license)

---

## Overview

Financial documents such as bank statements and salary slips are commonly used during loan applications. However, these documents can be modified, reconstructed, or manipulated before submission.

Traditional verification approaches may focus on individual document inconsistencies. They can miss repeated editing patterns or relationships between seemingly unrelated applications.

FraudLensDoc approaches this problem through three complementary layers:

1. **Document Integrity Analysis:** Examines PDF structure, metadata, text, fonts, revisions, transaction balances, and payslip consistency.
2. **Bank Provenance Analysis:** Compares document-generation characteristics against locally available reference profiles.
3. **Fraud-Ring Discovery:** Compares document fingerprints and explores suspicious relationships across multiple applications.

The objective is to provide reviewers with explainable evidence rather than an unexplained fraud prediction.

## The Problem

Loan applications may contain financial documents that have been:

- Edited using PDF editors.
- Reconstructed from screenshots or exported documents.
- Modified through text overlays.
- Manipulated to change transaction amounts or balances.
- Altered to misrepresent salary, employment, or financial activity.
- Reused across multiple applications with similar editing characteristics.

Individual document verification does not necessarily reveal coordinated activity.

For example, several applications may contain different-looking bank statements but share unusual PDF-generation characteristics, repeated editing patterns, or other suspicious similarities.

FraudLensDoc attempts to identify both document-level anomalies and potential cross-application relationships.

---

## How FraudLensDoc Works

### 1. Document Integrity Analysis

The first layer examines the internal characteristics of uploaded financial PDFs.

It looks for signals such as:

- PDF metadata inconsistencies.
- Hidden or overlapping text.
- Unusual font characteristics.
- Text writing-order anomalies.
- Incremental PDF revisions.
- Suspicious document modifications.
- Transaction balance inconsistencies.
- Payslip arithmetic inconsistencies.

For bank statements, the system can examine transaction sequences and running balances.

For payslips, it can examine relationships between salary components, deductions, and net pay.

### 2. Bank Provenance Analysis

Different banks and document-generation systems may produce PDFs with characteristic metadata and structural patterns.

FraudLensDoc compares available document characteristics against locally maintained reference profiles.

The purpose is to identify possible inconsistencies between a document and its claimed source.

This is a reference-based comparison, not cryptographic proof that a document originated from a particular bank.

### 3. Fraud-Ring Discovery

The third layer compares suspicious characteristics across applications.

FraudLensDoc generates a document fingerprint called **Forgery DNA** from selected anomaly and editing characteristics.

It then uses MinHash similarity and graph relationships to explore potentially coordinated applications.

The graph can help identify:

- Repeated document-editing patterns.
- Similar document fingerprints.
- Shared identifiers where available.
- Potentially related applications.
- Groups that require additional investigation.

A relationship is a lead for human review, not proof of fraudulent coordination.

Two rules keep honest people out of a ring they only brushed against:

- A phone named by more than 8 applicants (a cyber cafe, a shop or an agent's office) doesn't link honest customers. It links two applications only if both documents look edited, or if something else links them too.
- A clean application tied to a group by a single link, such as a cousin's phone, is shown beside the group but not counted in it.

In a simulated case, a ring of 5 shared a phone with 25 honest cafe customers. Before these rules the whole ring was missed (0 of 5). Now all 5 are found and none of the 25 is pulled in. The price: a ring member with a clean document and a single link to the ring is shown to the reviewer, but not held.

A file that was only re-saved by another program carries no Forgery DNA. Before this rule, eight honest fictional files that one agent had passed through the same program scored 0.55 as a group, above the 0.5 hold line. They are now not linked at all, and the simulated ring results below did not change.

---

## Key Features

### PDF Forensics

- PDF metadata extraction.
- Font and text analysis.
- Hidden-text inspection.
- Writing-order analysis.
- Incremental revision inspection.
- Document structure analysis.
- Nothing unread passes as clean: if a table, a page or a payslip's totals can't be read, the app says so and asks for the bank's copy.
- Scans and photos: offline OCR rechecks every sum, which is what catches a number painted onto a scan. A number typed over a scan in a PDF editor can also be spotted by its missing paper grain.

### Financial Consistency Checks

- Bank statement running-balance verification.
- Transaction sequence checks.
- Payslip arithmetic checks.
- Salary component consistency checks.
- Payment dates hidden in references: a 22-character NEFT/RTGS reference contains its own date, and older-style UPI references do too. Invented references usually don't.
- IFSC codes checked against [Razorpay's open branch list](https://github.com/razorpay/ifsc) (MIT).
- Salary months that don't fit the usual pattern.

### Bank Record Comparison (Account Aggregator step-up)

- Compares a statement, row by row, with the bank's own data in Account Aggregator form.
- Names each changed, added or missing transaction.
- Live data needs a regulated lender, so the demo uses a simulated reply. See [docs/LIMITS.md](docs/LIMITS.md).

### Provenance Analysis

- Local bank reference profiles.
- PDF-generation characteristic comparison.
- Potential source inconsistencies.

### Fraud-Ring Analysis

- Forgery DNA generation.
- MinHash signature similarity.
- NetworkX relationship graphs.
- Cross-application pattern discovery.
- Coordination-oriented heuristic analysis.

### Reviewer Interface

- Streamlit-based interface.
- Document-level findings.
- Risk assessment.
- Evidence inspection.
- Application relationship visualization.
- **Batch upload for rings:** upload up to 100 applications, with an optional CSV of their agents, employers and devices, and see which are connected. A ready-made fictional batch is included.
- **Live challenge:** take a genuine fictional statement, edit it any way you like, and see what is caught.
- Case notes in which every piece of evidence cites its finding.
- Sign-in with a password and an authenticator code.
- A decision log that shows if an old entry was changed, as long as a later one is still there. A checkpoint kept outside the project folder also shows if the newest entries were removed or the whole log was rebuilt, and new decisions pause until a lead looks into it. Both files are on the same computer, so someone who can change both could still hide a change.
- An HTTP API for lenders' own systems.

---

## System Architecture

FraudLensDoc uses a modular pipeline that separates document-level analysis from cross-application relationship analysis.

### Architecture overview

```text
                    DOCUMENT INPUT
              Bank Statements / Payslips
                           |
                           v
                  PDF PARSING LAYER
              Metadata, Text, Fonts, Pages
         (scans: offline OCR reads them first)
                           |
             +-------------+-------------+
             |             |             |
             v             v             v
       INTEGRITY       BANK           FORGERY
       ANALYSIS        PROVENANCE     DNA
             |             |             |
             |             |             v
             |             |       SIGNATURE
             |             |       SIMILARITY
             |             |       (MinHash)
             |             |             |
             v             v             v
        DOCUMENT RISK SCORE       APPLICATION GRAPH
          (Noisy-OR)                (NetworkX)
       (+ advisory ML second
        opinion; AA comparison
        when a bank record exists)
             |                          |
             |                          |
             +------------+-------------+
                          |
                          v
                    ACTION ROUTER
                          |
                          v
                  REVIEWER DASHBOARD
                 Streamlit / Plotly
```

### Architecture components

| Component | Responsibility |
| --- | --- |
| PDF Parsing Layer | Extracts PDF metadata, text, fonts, page information and document structure using PyMuPDF. |
| Integrity Analysis | Checks document structure, hidden text, writing order, revisions, transaction balances and payslip consistency. |
| Bank Provenance | Compares PDF-generation characteristics against locally available bank reference profiles. |
| Forgery DNA | Builds a signature from selected document anomalies and editing characteristics. |
| Signature Similarity | Uses MinHash similarity to compare document signatures across applications. |
| Application Graph | Uses NetworkX to represent relationships between applications and identify potentially coordinated groups. |
| Risk Combiner | Combines document-level evidence into a heuristic risk score using a Noisy-OR calculation. |
| Scan Reader | Turns scanned pages into positioned words with offline OCR, and re-reads any number that breaks a sum. |
| Second Opinion | A CatBoost model weighs the same evidence and explains itself with SHAP. It advises and never changes the action. |
| Bank Record Comparison | Compares the document with Account Aggregator data when a lender has it. |
| Action Router | Uses the available document and group-level findings to suggest a review action. |
| Reviewer Dashboard | Presents findings, evidence, document comparisons and application relationships through Streamlit and Plotly. |

### Processing flow

1. **Document submission:** A reviewer uploads a bank statement or payslip.
2. **PDF parsing:** PyMuPDF extracts the document's readable content and structural information.
3. **Parallel document analysis:** Integrity checks and bank-provenance checks examine the parsed document. Forgery DNA is generated from selected findings.
4. **Document risk assessment:** The risk combiner combines applicable document-level evidence.
5. **Cross-application comparison:** Forgery DNA signatures are compared with signatures from other applications. The graph layer represents detected relationships.
6. **Review routing:** The action router considers the available document and group-level findings.
7. **Human review:** The dashboard displays the evidence and suggested next action.

The document risk score and application graph serve different purposes. The document score evaluates evidence within an individual application, while the graph explores possible relationships across applications. A graph connection does not, by itself, establish that an applicant has committed fraud.

### Repository-level structure

The codebase is separated into the following areas:

- `app/` — Streamlit reviewer interface.
- `src/doctrace/parse/` — PDF parsing and document extraction.
- `src/doctrace/checks/` — Integrity and financial consistency checks.
- `src/doctrace/provenance/` — Bank reference-profile comparison.
- `src/doctrace/rings/` — Forgery DNA and application graph analysis.
- `src/doctrace/score/` — Document risk-score calculation and the learned second opinion.
- `src/doctrace/aa.py` — Comparison with the bank's own record.
- `src/doctrace/security/` — Sign-in and the decision log.
- `api/` — HTTP API.
- `docs/LIMITS.md` — What can't be done, with evidence.
- `bench/` — Synthetic data generation and evaluation.
- `tests/` — Automated tests.
- `LICENSE` — MIT licence governing the project's distribution.

---

## Risk Assessment

FraudLensDoc uses a rule-based evidence-scoring system. It does not currently use a fraud classifier trained on a large, independently labelled real-world dataset.

The document risk combiner uses a Noisy-OR calculation to combine evidence strengths.

Let:

- `p_i` represent the configured evidence strength of finding `i`.
- `n` represent the number of applicable findings.
- `R` represent the combined document risk score.

Each evidence strength is represented by a value between 0 and 1.

The calculation is:

```text
R = 1 - (1 - p_1) × (1 - p_2) × ... × (1 - p_n)
```

Equivalently:

```text
R = 1 - ∏(1 - p_i), for i = 1 to n
```

The implementation derives each finding's contribution from its severity and configured rule weight before combining the evidence. Repeated findings from the same check count once (the strongest).

### Example

Suppose a document has two findings:

```text
Finding 1 evidence strength: 0.40
Finding 2 evidence strength: 0.50
```

The combined score is:

```text
R = 1 - (1 - 0.40) × (1 - 0.50)

R = 1 - (0.60 × 0.50)

R = 0.70
```

The combined score is therefore `0.70`.

This calculation increases the combined score when additional evidence is present while keeping the result within the range from 0 to 1.

**Important interpretation:** Noisy-OR is a scoring combination method. It does not prove that the findings are statistically independent, and the resulting score is not a calibrated probability that an applicant has committed fraud.

### Suggested actions

| Action | Document risk | Meaning |
| --- | --- | --- |
| Continue | below 0.25 | The current checks did not identify significant warning signals. |
| Account Aggregator Step-up | 0.25 to 0.55 | Obtain bank-sourced verification where available. |
| Manual Review | 0.55 to 0.9 | A reviewer should investigate the supporting findings. |
| Hold for Investigation | 0.9 or more | Pause the workflow while strong document or group-level concerns are investigated. |

A document in a group whose ring score is 0.5 or more goes to Manual Review, or to Hold if its own risk is 0.55 or more.

FraudLensDoc does not automatically reject borrowers or make credit decisions.

If only the file's wrapper differs (software name, dates, password protection) and nothing in its content looks changed, the strongest suggestion is the Account Aggregator step-up. Honest people cause those differences too.

The comparison with Account Aggregator data is built and tested with simulated replies. Receiving live data requires a regulated lender.

---

## Reviewer Dashboard

The reviewer interface is built using Streamlit.

It is intended to provide a single place to:

- Upload financial documents.
- Inspect document analysis results.
- Review integrity findings.
- Examine financial consistency checks.
- View risk assessment results.
- Explore relationships between applications.
- Investigate supporting evidence.

The dashboard is designed to support human investigation rather than replace it.

---

## Technology Stack

| Technology | Purpose |
| --- | --- |
| Python | Core implementation |
| PyMuPDF | PDF parsing and structural inspection |
| Streamlit | Reviewer interface |
| Plotly | Interactive visualizations |
| pandas | Tables in the reviewer app |
| NetworkX | Application relationship graphs |
| MinHash | Document signature similarity |
| RapidOCR and ONNX Runtime | Reading scans offline |
| OpenCV | Simulating scans for the stress test |
| CatBoost | Learned second opinion, explained with SHAP values |
| FastAPI and Uvicorn | HTTP API |
| qrcode | QR code for authenticator sign-in |
| pytest | Automated testing |
| Ruff | Code quality and linting |
| Docker | Containerized execution |

---

## Installation

### Requirements

- Python 3.11 or newer.
- Git.
- pip.
- Docker (optional).

### Clone the repository

```bash
git clone https://github.com/paulsagar7796-cmyk/doctrace-rings.git
cd doctrace-rings
```

### Create a virtual environment

Linux/macOS:

```bash
python -m venv .venv
source .venv/bin/activate
```

Windows:

```powershell
python -m venv .venv
.venv\Scripts\activate
```

### Install dependencies

```bash
python -m pip install --upgrade pip
pip install -r requirements.txt
pip install -e .
```

The second command installs the `doctrace` package itself. The benchmark scripts, the API and `python -m doctrace.security.auth` need it. Clean installs of both commands were tested on Python 3.11 (macOS); `ruff check .` and `pytest` pass afterwards.

---

## Running FraudLensDoc

### Start the reviewer dashboard

```bash
streamlit run app/streamlit_app.py
```

Streamlit will provide a local URL in the terminal. Open it in your browser. On a first start the app unpacks `bench/demo_data.zip`, a prebuilt copy of the fictional demo documents and results (0.7 MB), so it opens in seconds, including on Streamlit Community Cloud. If the benchmark or the checks have changed since that copy was made, the app builds the data itself instead (about 2 minutes). After changing them, rebuild the copy with `python -m bench.generate --seed 7 && python -m bench.evaluate && python -m bench.bundle`.

### Require sign-in (optional)

Adding the first account turns sign-in on. Scan the QR code with any authenticator app.

```bash
python -m doctrace.security.auth add asha --role reviewer
```

### Start the API (optional)

```bash
FRAUDLENS_API_KEY=choose-a-long-key uvicorn api.main:app
curl -H "X-API-Key: choose-a-long-key" -F "file=@statement.pdf" http://127.0.0.1:8000/v1/check
```

### Run the tests

```bash
pytest
```

### Run lint checks

```bash
ruff check .
```

### Generate benchmark data

```bash
python -m bench.generate --seed 7
```

### Evaluate the benchmark

```bash
python -m bench.evaluate
```

### Attack it, and test the learned model

```bash
python -m bench.batch    # 14 fictional applications to upload on the Rings page, a few seconds
python -m bench.stress   # scans and forgeries built to beat the checks, about 8 to 10 minutes
python -m bench.learn    # trains the second opinion, about 1 to 2 minutes (it overwrites the saved model)
```

### Held-out evaluation workflow

The nine fictional originals, the answer sheet and the instructions for the editor are already in `bench/heldout_test/`. The editors are listed in `bench/config.toml`. To rebuild them (same seed, same text; the PDF bytes differ):

```bash
python -m bench.heldout prepare
```

Someone outside the team edits the originals by hand and saves the results under `bench/heldout_test/edited/` and `resaved/`, as `INSTRUCTIONS.md` says. Those edited files are not in the repository, so no held-out result is reported here. Then run the scoring step:

```bash
python -m bench.heldout score
```

Until the edited files exist, every editor shows "not done".

---

## Docker

Build the image:

```bash
docker build -t fraudlensdoc .
```

Run the application:

```bash
docker run --rm -p 8501:8501 fraudlensdoc
```

Reviewer accounts, the decision log and its checkpoint are lost when that container stops. To keep them, and to answer only this computer:

```bash
docker run --rm -p 127.0.0.1:8501:8501 -v fraudlens-var:/app/var \
  -v fraudlens-checkpoint:/app/checkpoint fraudlensdoc
```

Open:

```text
http://localhost:8501
```

---

## Benchmark and Evaluation

FraudLensDoc includes a synthetic benchmark generator and evaluation workflow.

The benchmark is intended to test document integrity detection and cross-application relationship analysis under controlled conditions.

### Synthetic benchmark composition

The reported benchmark includes:

| Document category | Count |
| --- | ---: |
| Genuine bank statements | 120 |
| Genuine payslips | 120 |
| Edited statement copies | 60 |
| Reconstructed statements | 30 |
| Edited payslips | 30 |

The generator is seeded (`--seed 7`): two runs give the same manifest, application stream and trained provenance model, and the same text and metadata in every PDF. The PDF bytes differ between runs.

Half of the genuine statements and payslips (the training split, 60 of each) train the provenance model. Every result below uses only the test split: 60 genuine statements, their 60 edited copies, 30 rebuilt statements, 60 genuine payslips and 30 edited payslips. Data set: FraudLensDoc-Bench v0.2 (fictional banks, generated, seed 7). Nothing is measured on real documents in these tables.

### Bank statement evaluation

Reported results (FraudLensDoc-Bench, test split):

| Method | Edited statements detected | Reconstructed statements detected | Genuine statements falsely flagged |
| --- | ---: | ---: | ---: |
| FraudLensDoc | 60/60 | 30/30 | 0/60 |
| Metadata-only baseline | 40/60 | 30/30 | 0/60 |
| Balance-only baseline | 40/60 | 0/30 | 0/60 |

### Edited-line localization

Data: FraudLensDoc-Bench, test split. "Correctly localized" means a finding names the edited page and the old or new amount.

| Editing method | Flagged | Correctly localized |
| --- | ---: | ---: |
| Overlay/retyping | 20/20 | 20/20 |
| Removal/retyping | 20/20 | 19/20 |
| Careful editing with later balances corrected | 20/20 | 18/20 |

### Stress test: attacks built to beat it

We built these attacks ourselves, on fictional statements, to find what the tool misses. Scans and Account Aggregator (AA) replies are simulated.

| Attack | Accused (review or hold) | Stopped (not 'Continue') | Caught by the AA comparison |
|---|---|---|---|
| Genuine, printed and scanned (should not be accused) | 0/60 | 60/60 | 0/60 |
| White-box edit, then printed and scanned | 6/6 | 6/6 | 6/6 |
| Retyped edit, then printed and scanned | 6/6 | 6/6 | 6/6 |
| Careful edit (sums fixed), then printed and scanned | 0/8 | 8/8 | 8/8 |
| Number painted onto a scan | 20/20 | 20/20 | 20/20 |
| Number painted onto a scan, later balances fixed | 20/20 | 20/20 | 19/20 |
| Rebuilt with the bank's exact software, invented references | 0/20 | 17/20 | - |
| Perfect edit inside the file, sums fixed, every month raised | 0/15 | 0/15 | 15/15 |

What this shows:

- **A perfect edit beats every file check (0 of 15).** Only the bank's own record catches it. [docs/LIMITS.md](docs/LIMITS.md) explains why no file check ever could.
- **No genuine scan was accused.** All 60 were sent for a better copy, because a scan can't prove its origin.
- **A careful edit that is then printed and scanned is stopped but not proved** (0 of 8 accused, 8 of 8 stopped).
- The scan reader got the date, amount and balance right on 3,533 of 3,546 rows (99.6%) of the 60 genuine scans.
- The perfect edit could be made on 15 of the 20 sampled statements; the other 5 had fewer than two salary credits and were skipped, so the row counts 15.

The same people wrote the attacks and the checks, so real forgeries may do better than these.

### Learned second opinion

A CatBoost model was trained on 420 separate fictional files. Each forgery kit was judged by a model that had never seen it.

| Measure | Rules | Learned model |
| --- | ---: | ---: |
| Forgeries from unseen kits flagged (10 kits) | 233/240 | 192/240 |
| Genuine files flagged, as downloaded | 0/60 | 0/60 |
| Genuine files flagged after a harmless program re-saved them | 49/60 | 0/60 |

The rules catch more, so they decide and the model only advises. The comparison favours the rules, which were developed on these same kits; the model never saw the kit it was tested on. The learned model flagged none of the 24 forgeries made with the bank's exact software, or of the 24 from one ring kit; the rules flagged 17 of the first and all of the second. The harmless re-saves in the last row use the same four program names as the training set, so that row doesn't test unfamiliar programs. The last row showed our rules were too harsh on honest people: 26 of those 60 files used to reach manual review. Since then, evidence about the file's wrapper alone can lead at most to an Account Aggregator step-up, so all 49 get a request for a better copy and none is accused.

### Payslip evaluation

Data: FraudLensDoc-Bench, test split.

| Metric | Reported result |
| --- | ---: |
| Edited payslips detected | 30/30 |
| Genuine payslips falsely flagged | 0/60 |

### Processing performance

| Metric | Reported result |
| --- | ---: |
| Median processing time, PDF | 0.06 to 0.18 seconds |
| Slowest processing time, PDF | 0.26 to 0.55 seconds |
| One scanned statement of 2 or 3 pages, run alone | about 4 seconds (3.5 to 4.4) |
| Scanned statements, 3 running at once | median 11 to 15 seconds each |

Data: the 60 test-split genuine statements, 60 edited and 30 rebuilt ones, and the stream's applications, all fictional. The ranges come from separate runs of `bench.evaluate` and `bench.stress` on the same laptop, once with other programs running. They should not be interpreted as universal processing performance.

### Fraud-ring evaluation

The reported synthetic ring evaluation includes:

| Metric | Reported result |
| --- | ---: |
| Simulated rings detected | 4/4 |
| Ring applications detected | 28/28 |
| Clean-looking ring members detected | 8/8 |
| Genuine applications in flagged groups | 0/300 |
| Family members sharing a phone flagged as a ring | No |

These results are based on simulated groups and do not demonstrate equivalent performance on real-world fraud networks.

### Private document evaluation

The reported private evaluation included:

- 10 genuine bank statements from 3 Indian banks.
- 4 externally edited statements, of which 1 was unreadable.
- 3 readable edited statements flagged.
- 5 reconstructed statements flagged.
- 2,771 genuine transaction rows compared with the row before.
- 0 false balance breaks.

Rerun on 17 December 2026 with version 0.2: the same counts. The new reference-date check fired on 3 of the 5 reconstructed statements, which were made before the check existed, and on 0 of the 10 genuine ones. One other new check (the same UPI reference with different amounts) wrongly flagged a genuine statement, so it was removed.

Rerun on 18 December 2026 after a code review: the same documents flagged (0 of 10 genuine, all 5 reconstructed, all 4 edited, with the unreadable one sent to an Account Aggregator step-up). The table reader now also reads 18 closing transactions it used to skip because of a summary box on the last page, so 2,771 rows are compared instead of 2,753. All of them add up.

This is a small preliminary evaluation and should not be treated as evidence of generalizable real-world detection accuracy.

### Evaluation limitations

The benchmark results are controlled experimental results. They do not establish:

- Real-world fraud detection rates.
- Generalization across every Indian bank.
- Generalization across all PDF editors.
- Production-level false-positive rates.
- Calibrated fraud probabilities.

Other caveats about these tables: the same team wrote the fictional banks, the forgery kits and the checks. The rebuilt fakes in the first table name their own software, so even the metadata-only baseline finds all of them; the stress test's "bank's exact software" row is the harder case. The 30 edited payslips come from the first 30 test applicants, which covers two of the three fictional banks.

Further testing on independently labelled, representative datasets is necessary.

---

## Project Structure

```text
doctrace-rings/
│
├── app/
│   └── streamlit_app.py
│
├── api/
│   └── main.py
│
├── docs/
│   └── LIMITS.md
│
├── src/
│   └── doctrace/
│       ├── parse/
│       ├── checks/
│       ├── provenance/
│       ├── rings/
│       ├── score/
│       ├── security/
│       └── aa.py
│
├── bench/
│   ├── generate.py      fictional banks, tampered copies, simulated stream
│   ├── evaluate.py
│   ├── stress.py
│   ├── learn.py
│   ├── batch.py         ready-made batch for the Rings page
│   ├── heldout.py       held-out editor test
│   ├── banks.py, people.py, tamper.py
│   ├── evaluate_private.py   private data only; prints counts and check names
│   ├── config.toml
│   └── heldout_test/
│
├── tests/
│
├── .github/workflows/ci.yml
├── requirements.txt
├── pyproject.toml
├── Dockerfile
├── README.md
└── LICENSE
```

The tree above is a high-level representation of the repository. Refer to the actual repository for the complete file list.

---

## Privacy and Responsible Use

Financial documents contain sensitive personal and financial information.

Anyone deploying or evaluating FraudLensDoc should:

- Use synthetic or appropriately authorized documents during development.
- Restrict access to uploaded documents.
- Avoid exposing personal information in logs.
- Apply appropriate retention and deletion policies.
- Secure document storage and processing environments.
- Obtain appropriate authorization before processing real borrower documents.
- Ensure that human reviewers examine the evidence before taking action.

Local processing does not automatically establish compliance with applicable data-protection laws.

Organizations deploying the system must independently assess their legal, security, and operational obligations.

---

## Limitations

FraudLensDoc is an experimental prototype. Its current limitations include:

1. **No file check can catch every forgery:** A perfect edit inside the file passes every file check. Only the bank's own record settles the transactions, and even that doesn't check the name or account number yet. [docs/LIMITS.md](docs/LIMITS.md) explains why and shows the measurement.
   - **Scans:** A scan can't prove its origin, so it never gets "Continue" on its own; it needs a match with the bank's record. Scan results come from simulated scans, not real scanners.
2. **Reference coverage:** Bank provenance analysis depends on the availability and quality of local bank reference profiles.
3. **Heuristic scoring:** The risk score is not a calibrated probability of fraud.
4. **Graph interpretation:** Graph relationships can produce misleading connections, particularly when identifiers are missing, shared, or common.
5. **Human verification:** Similarity and graph connections require investigation before conclusions are drawn.
6. **Dataset size:** The real-document evaluation is small and cannot establish broad generalization.
7. **External verification:** The Account Aggregator comparison is tested with simulated replies only.
8. **Production readiness:** The prototype requires further security, performance, and operational validation before production deployment.

---

## Roadmap

Potential future development areas include:

- Improved multi-document and multi-applicant handling.
- Stronger graph relationship validation.
- Better handling of missing identifiers.
- More robust PDF revision and editing analysis.
- Expanded bank reference profiles.
- Checking banks' digital signatures on PDFs.
- Testing on real scans and phone photos.
- Larger independently labelled evaluation datasets.
- Better false-positive analysis.
- Live Account Aggregator data through a regulated partner.

The roadmap is subject to evaluation results and implementation priorities.

---

## Contributing

Contributions are welcome.

To contribute:

1. Fork the repository.
2. Create a feature branch.
3. Make a focused change.
4. Add or update tests.
5. Run the test suite.
6. Run lint checks.
7. Submit a pull request describing the change.

Before submitting a major feature, open an issue to discuss the proposed implementation.

Please avoid submitting real borrower documents, personal financial information, or confidential banking data.

---

## Team

**FraudLensDoc Contributors**

- Kankan Kalita
- Sagar Paul
- Sakib Ashraf
- Parash Agarwala

---

## References

The project uses established open-source technologies and document-analysis techniques.

- [PyMuPDF Documentation](https://pymupdf.readthedocs.io/)
- [Streamlit Documentation](https://docs.streamlit.io/)
- [NetworkX Documentation](https://networkx.org/documentation/stable/)
- [Plotly Documentation](https://plotly.com/python/)
- [pytest Documentation](https://docs.pytest.org/)
- [Ruff Documentation](https://docs.astral.sh/ruff/)

---

## License

This project is licensed under the MIT License.

See the [LICENSE](LICENSE) file for the full license text.
