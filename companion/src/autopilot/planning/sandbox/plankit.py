"""plankit: the helper library a layout script may import (placeholder until plan_script Task 3).

Task 3 replaces this file with the API in the plan's "The line for the helper library". Until
then it exposes nothing public. It is loaded only inside the sandbox child, by path.
"""

_facts = None


def _load(facts):
    """Called by the sandbox child before the script runs; out of the script's reach."""
    global _facts
    _facts = facts
