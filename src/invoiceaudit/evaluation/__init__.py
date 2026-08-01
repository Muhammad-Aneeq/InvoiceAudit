"""Evaluation harness — spec FR-9.

Named `evaluation` rather than `eval` for two reasons: `eval` shadows the
builtin, and FR-9.5 fixes the report artefact at `eval/report.md` (plan D-3).

This package imports the pipeline. The pipeline must never import this
(spec §3.1) — asserted by tests/test_architecture.py.
"""
