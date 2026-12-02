"""Top-level alias re-exporting Phase 15 MutationTester."""
from services.quality.mutation_tester import (
    MutationTester,
    MutationTestingError,
    render_mutation_report_markdown,
)

__all__ = [
    "MutationTester",
    "MutationTestingError",
    "render_mutation_report_markdown",
]
