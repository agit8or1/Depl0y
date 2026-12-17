# Instructions for AI coding agents

Read and follow, in this order:

1. [`docs/ENGINEERING_STANDARDS.md`](docs/ENGINEERING_STANDARDS.md): engineering, security and code-quality
   standards for every change.
2. [`CLAUDE.md`](CLAUDE.md): Depl0y's project-specific requirements (credentials, authorization, host isolation,
   provisioning integrity, upgrades and rollback), the quality checks to run, the roadmap inventory and
   `Roadmap:` trailers, version bumps, protected `main`, pinned Actions and test commands. They apply to every
   agent, not only Claude.
3. [`docs/TESTING.md`](docs/TESTING.md): every automated check, how to run it locally, the baselines new code
   must not regress, and the recorded exceptions.
4. [`docs/RELEASE_CHECKLIST.md`](docs/RELEASE_CHECKLIST.md): what must pass before a release. Do not publish a
   release, deploy to production or change live credentials without the maintainer's authorization.
