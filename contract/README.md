# Contract between the agent and the app pipeline

Source of truth for the two messages. CI tests both sides against it.

| File | What it is |
|---|---|
| `request.schema.json` | Agent to pipeline: the run parameters of `pipelines/app.yml` |
| `result.schema.json` | Pipeline to agent: `result.json` |
| `examples/` | Valid messages, used by the tests on both sides |

Check a message by hand:

```bash
python -m hsagent validate request contract/examples/request-deploy.json
python -m hsagent validate result  contract/examples/result-failed.json
```

## How the messages travel

| Point | Agreed | Agent setting |
|---|---|---|
| Pipeline name in Azure DevOps | `app` (file `pipelines/app.yml`). Azure DevOps may give it another name: rename it | `PIPELINE_NAME` |
| Request | Each field is a runtime parameter of `app.yml`. The agent sends them all as text; empty values as one space, which the pipeline trims | — |
| Result | `result.json` published as the artifact `result`, with `condition: always()` | `RESULT_ARTIFACT` |
| Refused request | The pipeline answers `status: failed`, `failed_stage: request`, and blanks the fields it refused | — |
| Finding a run by `request_id` | The agent looks for it among the runs before it starts one, so the same request never runs twice | — |

## Rules the schemas cannot express

- `region` and `team` are required only for `deploy`; Terraform must be able to destroy without them.
- `backup` is `true` on `destroy` when the app has worked: if the backup fails, nothing is deleted.
- `front_url` and `api_url` are the same `http://<ip>`, without port or path.
- `app_name` never ends with a hyphen (Terraform names resources with it).
- Only the agent retries, once, with a new `request_id` (`42-deploy-2`). The pipeline never retries.
- Nothing secret in either message: no key, no password, no link with an access token.
