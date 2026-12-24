# AI Team

A reusable, GitHub Actions–based AI QA engine. Each consumer runs the engine in its own workflow and supplies its own Gemini API key and GitHub App credentials. No additional application server is required.

## First release

Sam is the built-in QA agent. He reviews pull requests, examines requirements and architecture, and triages issues. This release preserves the existing static-review workflow, bounded Gemini requests, deferred QA tasks and native COMMENT reviews. It is not yet a multi-agent runtime.

## Install in another repository

1. Allow the action under the consumer repository's GitHub Actions settings. For private sharing, configure the source repository's Actions access policy and ensure both repositories are eligible.
2. Create/install a GitHub App with Contents: read, Issues: read/write, Pull requests: read/write, Metadata: read. Install it on the consumer repository.
3. Set `GEMINI_API_KEY` (or `GOOGLE_API_KEY`), `SAM_CLIENT_ID` and `SAM_PRIVATE_KEY` as GitHub Actions secrets in the consumer repository. Do not commit credentials.
4. Copy the caller workflow example from `examples/.github/workflows/ai-team.yml`. Replace `USERNAME` with the engine repository owner and pin the action to the verified release commit SHA. The default trigger policy is same-repository, non-draft PRs to the default branch, a daily scheduled run and manual dispatch.
5. Optionally add `.ai-team/config.yaml` and `.ai-team/agents/sam.md` to the consumer repository's trusted default branch. The engine can run without either file.
6. Run a manual `dry-run` first, then `work` on an open PR. Never execute PR-head code in a privileged review workflow.

## Role customization

```yaml
agents:
  sam:
    prompt:
      mode: extend
      path: .ai-team/agents/sam.md
```

Modes: `default` uses the shipped role; `extend` adds the local role to it; `replace` replaces the shipped role only. The mandatory `policies/core.md`, workflow constraints and runtime checks remain in effect. The custom path is fixed in v1, and files must not be symlinks. Invalid configuration stops the session. The role and configuration are read from the checked-out default branch, never from PR-head content.

Model IDs and enable/disable controls remain caller workflow inputs; the YAML configuration currently only supports role customization. The bot name, queue markers and supported QA operations are still Sam-specific. Comment replies and automatic follow-up on new commits are not included yet.

## Local development

```sh
python -m pip install -r agents/requirements.txt
python -m unittest discover -s agents/tests -v
```

Tests use mocks; no live API credentials are required. The consumer project root is separate from the action's installation directory and is supplied using `AI_TEAM_PROJECT_ROOT`.

## Security and cost

Use a trusted, reviewed full commit SHA for the central action. The caller passes only the required credentials. The composite action checks out the consumer default branch; it reads PR patches via GitHub rather than running untrusted PR code. Do not include secrets in prompts, source code or project documentation. Secret detection is heuristic and not a guarantee. Source snippets and project documents are sent to Gemini: ensure your repository's data handling rules and API plan permit this. GitHub Actions usage and Gemini quota/cost are borne by the consumer. Separate API keys do not necessarily imply separate Google project quotas.

This first release reuses the Sam stability update; the shared engine and role configuration are new. No live GitHub Actions integration has been verified as part of the migration package.
