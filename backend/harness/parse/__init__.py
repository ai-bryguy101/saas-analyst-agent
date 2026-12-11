"""Step 1, parsing (spec 003, ADR-0019): turn every raw file into labeled
blocks and table rows. Chunking comes later and reads only what this writes.

Flow for one file:
    bytes -> sniff (first bytes, not the name) -> one reader -> blocks + tables
The parse runner (run.py) hashes every file, skips files it has already parsed
with the same reader version, and writes everything to a parse database."""
