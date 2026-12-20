# FAILURES

Honest list of limitations and failure modes. Grows step by step; final version in Step 14.

## Known limitations (so far)
- **Starting is not idempotent.** `POST /instances` has no client idempotency key. If the response is lost after the commit (client timeout, API crash right after commit), a client retry creates a second instance.
- **Join after an exclusive gateway is not supported**, and is not detected at load time. Loops, sub-processes, message events, compensation and migrating running instances to a new version are also unsupported (loops are rejected at load).
- **No authentication.** `actor` will be a trusted free-text string.
