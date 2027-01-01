# Dueframe development instructions

Follow the roadmap and preserve the existing behaviors listed in `README.md`. Before changing a behavior the owner requested, explain the proposed change and obtain their approval. Add roadmap features alongside existing workflows. After the relevant regression tests pass, deploy changes to the live Docker installation, verify it is healthy, and keep the previous image available for rollback.

Use synthetic data for development and tests. Keep the live Docker installation and its data separate from the demo. Preserve the wording “Developed with OpenAI Codex” in the README and the app’s About screen.

Navigation is part of the working context: preserve scroll position, open working sections, filters, and pagination after a save, cancel, refresh, or same-view action. New flows stay next to the initiating control whenever possible. Add browser-level regression tests for changes that could reset the viewport.
