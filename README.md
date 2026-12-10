# saas-analyst-agent

> **ALL DATA IN THIS REPOSITORY IS SYNTHETIC.** Brindlecove Software, its
> customers, staff, emails, contracts and numbers are invented by a seeded
> program. Any resemblance to real companies or people is coincidental. Phone
> numbers use the reserved 555-01xx range, and every email address and web
> domain uses the reserved `.example` suffix. There are no real credentials;
> anything that looks like a key is a placeholder such as `REDACTED`.

A learning and portfolio project: build an AI analyst agent that can answer
questions over a large, messy enterprise data estate, and show its work by
citing the exact file it pulled each fact from.

## What is here

| Path | What it is |
|---|---|
| `docs/COMPANY_BIBLE.md` | The fake company: history, products, prices, people, systems by era, ID schemes |
| `generator/` | Seeded Python program that builds the whole data estate |
| `data/raw/` | The generated "proprietary" files, ~221 MB, ~8,300 files, 66 source folders |
| `data/CATALOG.md` | Map of every source: format, era, encoding, quirks. Starts with what to review |
| `data/GOLDEN_FACTS.yaml` | 52 answer-key questions and 4 planted cross-source patterns, each with a trail of files and the traps along the way |

## Regenerate and verify

```bash
pip install -r requirements.txt
python -m generator            # seed 42 -> data/raw/ and data/GOLDEN_FACTS.yaml (~80 s)
python -m generator.verify     # re-derives 31 golden answers and 2 patterns by parsing the raw files
```

The same seed gives byte-identical files on every run. Options:
`--seed N`, `--out DIR`, `--scale 0.25` (fewer customers), `--only crm billing`.

## The agent harness

The agent is built inside a swappable frame (spec `specs/002-agent-harness`,
ADR-0012): 10 slots, each holding one part named in a YAML setup file, with
fixed rails for citations, SQL, spend and grading. Today every slot holds
free stand-in parts; real parts arrive with the `001-analyst-app` phases.

```bash
pip install pydantic PyYAML              # the harness needs only these two
./harness parts                          # every slot and its parts
./harness exam setups/stand-in-perfect.yaml
./harness grade                          # mark written answers right or wrong
./harness compare stand-in-perfect stand-in-perfect-one-shot stand-in-empty
pip install -e 'backend[langgraph]'      # only for setups with loop: langgraph (ADR-0018)
./harness exam setups/stand-in-perfect-langgraph.yaml
./harness setups                         # setup IDs and labels, with their parts
./harness log                            # run-log summary per setup
PYTHONPATH=backend python3 -m unittest discover -s backend/tests
```

Run folders, the leaderboard and grading marks live in `results/`. Every
answered question also gets a row in `results/agent_log.sqlite` (tables
`answers` and `setups`, view `setup_summary`), tied to its setup's ID; the key
from each ID to its parts is in `results/setups/` and `results/setup-key.csv`.

## Status

The data store and agent stack are not chosen yet. The raw data is
deliberately store-agnostic. Decisions are recorded as we go using the
Spec Kit workflow:

- Constitution (the project's rules): `.specify/memory/constitution.md`
- Spec for the end-to-end analyst app: `specs/001-analyst-app/spec.md`
- Decision records: `docs/adr/`
