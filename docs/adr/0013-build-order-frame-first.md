# ADR-0013: Build order: frame and scorecard first, then real parts as setup #1

- Status: Accepted
- Date: 2026-12-01
- Decider: Bryan

## Context
The 001 plan started with project setup and the database. The harness
(ADR-0012) changes what comes first. Bryan, Dec 1: "Frame first". Hosting
(D7) is deferred; his words: "skip the server question for now".

## Options considered
1. Database and ingest first, then wrap them in the frame.
2. Frame and scorecard first, proven with stand-in parts, then plug real
   parts in one at a time.

## Decision
Option 2. Order:
1. Frame, rails and registry ($0).
2. Empty and perfect stand-in parts and the exam, to prove the scorecard
   tells 0 from 52 of 52 ($0).
3. Real-use log.
4. The 001 phases, each adding real parts to setup #1: local Postgres with
   pgvector and the data load first, then ingest parts, then the agent parts.
5. Site, security and deployment after that; hosting decided later.

The stand-in parts were the coordinator's proposed default, included in the
write-up Bryan confirmed.

## Consequences
- The first scorecard exists before any money is spent.
- Each real part arrives with a measured before and after.
- The first real answer comes later than in the 001 plan.
