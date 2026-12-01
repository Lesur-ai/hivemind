"""Empty shipped MID documents, with no inferred project or personal facts."""

# Pin the rules content, not its operator-configurable path. The bootstrap test
# verifies this fingerprint against the shipped file whenever the rules change.
STANDARD_RULES_SHA256 = "d3f9d725d22d7a33bbf66563158cc7a6b86d7cbf07b3e8631151ad70fc8401c2"

CANONICAL_BANK_TITLES = {
    "activeContext.md": "Active Context",
    "systemPatterns.md": "System Patterns",
    "techContext.md": "Tech Context",
    "productContext.md": "Product Context",
    "projectbrief.md": "Project Brief",
    "progress.md": "Progress",
}

STANDARD_BANK = {
    "projectbrief.md": "# Project Brief\n\n## Goals\n\n## Scope\n",
    "productContext.md": "# Product Context\n\n## Purpose\n\n## Workflow\n",
    "systemPatterns.md": "# System Patterns\n\n## Architecture\n\n## Decisions\n",
    "techContext.md": "# Tech Context\n\n## Stack\n\n## Constraints\n",
    "activeContext.md": "# Active Context\n\n## Current Focus\n\n## Next Steps\n",
    "progress.md": "# Progress\n\n## History\n",
}

# Personal provisioning pins the same content for login and reconciliation.
PERSONAL_RULES_SHA256 = "9d22c7b15058e43aedb5b4aea5109d3c2112320c83bd249b9131de4339fe9a7a"

PERSONAL_BANK = {
    "activeContext.md": "# Active Context\n\n## Current Focus\n\n## Next Steps\n\n## To Verify\n",
    "profile.md": "# Profile\n\n## Identity and Roles\n\n## Goals and Values\n\n## Constraints\n",
    "preferences.md": "# Preferences\n\n## Communication\n\n## Collaboration\n\n## Decisions and Boundaries\n",
    "activities.md": "# Activities\n\n## Current Activities\n\n## Paused and Past Activities\n\n## Pointers\n",
    "environment.md": "# Environment\n\n## Tools and Setup\n\n## Routines\n\n## References\n",
    "knowledge.md": "# Knowledge\n\n## Lessons and Methods\n\n## Concepts\n\n## References\n",
    "journal.md": "# Journal\n\n## Milestones and Changes\n\n## Import Record\n",
}
