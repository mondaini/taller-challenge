# team insights

`generate_team_insight(team_id, events, llm_client)` in `insights.py`. Stdlib only, Python 3.10+.

    python -m unittest -v

## Notes

- PRs are matched by `id`. Cycle time only uses PRs where we saw both the open and the merge, unmatched ones are skipped. `merged_prs` still counts every merge.
- Timestamps must end in `Z`. 3.10's `fromisoformat` can't parse `Z`, hence the `+00:00` swap.
- Average is `null` when nothing matched, rounded to 2dp.
- Prompt gets the metrics dict only - no ids, timestamps or team name. It also tells the model not to talk about individuals.
- Retry: one retry, only on `TimeoutError` / `ConnectionError` (a real client adapter would map its own timeouts / 429 / 5xx onto those). Invalid JSON or wrong shape -> `LLMError` straight away, no retry.

## Production

**FastAPI** - `POST /teams/{team_id}/insights`, pydantic model for the body so obviously broken payloads 422 before we get here. Map `InvalidEventError` -> 422, `LLMError` -> 502 (or return the metrics with `insight: null`, they're deterministic and still useful when the LLM is down). Build the client once at startup, inject via `Depends`, swap in the fake with `dependency_overrides` in tests. The function is sync so keep the endpoint a plain `def`.

**Lambda** - handler parses the API GW event, same error mapping. Client at module scope so warm invocations reuse connections. Worst case is 2 x `timeout_seconds` and API GW cuts off at 29s, so ~10s per call.

**Both**
- timeouts: explicit per call, max two calls. Add jittered backoff if the provider rate limits.
- observability: structured logs with team_id, attempt, latency, error class. Never log the prompt, the events or the LLM output. Metrics on LLM latency / retry rate / rejected replies, propagate a request id.
- idempotency / caching: the insight is a function of (metrics, prompt version, model). Cache on a hash of those in Redis or DynamoDB with a TTL, accept an `Idempotency-Key` on the POST.
- rate limiting: per team / per tenant at the gateway, plus a concurrency cap on LLM calls. Cap body size and event count.
- privacy: only aggregates leave the service and nothing is per-engineer. Authz check that the caller belongs to the team. If we persist, store metrics + insight + prompt version, never the raw events.
