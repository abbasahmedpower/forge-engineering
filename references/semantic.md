# Semantic integrity

For each changed function, type, or error behavior, answer for every caller.
Search the callers; a name match is not proof that this symbol is the one called.

| Ask | Look for |
|---|---|
| What does it promise? | values, errors, units, side effects |
| Who calls it in production? | list separately from tests |
| What happens to each failure? | each reason traced to what the user or log shows |
| Who owns the state and resources? | create, serialize, release |
| Is it actually wired? | registration, injection, manifest, routes, generated code |
| What proves it from the caller's side? | a test through the caller, not a helper flag |

Do not let `getOrNull`, a nullable default, a broad catch, `false`, or a sentinel
merge failures that mean different things. Example: a rate limit must not be
logged as "this device has no battery sensor".
