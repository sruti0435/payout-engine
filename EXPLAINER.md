# EXPLAINER.md — Playto Payout Engine

---

## 1. The Ledger

### Balance calculation query

```python
# From Merchant.get_balance() in models.py
result = self.ledger_entries.aggregate(total=Sum('amount_paise'))
return result['total'] or 0
```

Which translates to:

```sql
SELECT SUM(amount_paise) FROM payouts_ledgerentry WHERE merchant_id = %s;
```

Available balance (what the merchant can actually withdraw):

```python
total = locked_merchant.ledger_entries.aggregate(total=Sum('amount_paise'))['total'] or 0
held  = locked_merchant.payouts.filter(
    status__in=['pending', 'processing']
).aggregate(total=Sum('amount_paise'))['total'] or 0
available = total - held
```

### Why this model?

Credits are stored as **positive** integers, debits as **negative** integers in a single `amount_paise` column. This means balance is always `SUM(amount_paise)` — one query, no conditional logic, no chance of miscounting.

The alternative (separate credit/debit columns, or separate tables) requires `SUM(credits) - SUM(debits)` which is two aggregations and more surface area for bugs.

**Held funds are not a ledger entry.** When a payout is created, no debit is written yet — the payout row in `pending` or `processing` status is excluded from available balance by the held-balance query. The debit ledger entry is only written when the payout reaches `completed`. If it fails, no debit is ever written, so funds are automatically restored — there's nothing to "undo".

This is intentional: the ledger is a record of settled money movement, not in-flight holds.

---

## 2. The Lock

### Exact code that prevents concurrent overdraw

```python
# In views.py, inside _create_payout()
with transaction.atomic():
    # This is the critical line. SELECT FOR UPDATE acquires a row-level
    # exclusive lock on the merchant row. Any other transaction that tries
    # to SELECT FOR UPDATE the same merchant will block here until we commit.
    locked_merchant = Merchant.objects.select_for_update().get(id=merchant_id)

    # Now we compute available balance — safe because no other transaction
    # can be in this block for the same merchant simultaneously.
    total = locked_merchant.ledger_entries.aggregate(total=Sum('amount_paise'))['total'] or 0
    held  = locked_merchant.payouts.filter(
        status__in=[Payout.Status.PENDING, Payout.Status.PROCESSING]
    ).aggregate(total=Sum('amount_paise'))['total'] or 0
    available = total - held

    if available < amount_paise:
        # Reject — insufficient funds
        ...

    # Create payout — this is now safe, no other transaction can sneak in
    payout = Payout.objects.create(...)
```

### What database primitive it relies on

**PostgreSQL row-level exclusive lock** via `SELECT FOR UPDATE`.

When transaction A executes `SELECT FOR UPDATE` on merchant row M, PostgreSQL places an exclusive lock on that row. Transaction B attempting the same `SELECT FOR UPDATE` on M will **block** (not fail) until A commits or rolls back. This turns the check-then-act into an atomic operation at the database level.

This is fundamentally different from Python-level locking (threading.Lock, etc.) which only works within a single process. With multiple Gunicorn workers or multiple servers, Python locks are useless. `SELECT FOR UPDATE` works across all connections to the same PostgreSQL instance.

**Why not optimistic locking?** Optimistic locking (version counters) would require a retry loop on the caller side and is more complex to reason about. For a money-moving system, the simpler and more correct approach is pessimistic locking — block the second request until the first is done.

---

## 3. The Idempotency

### How the system knows it has seen a key before

The `IdempotencyKey` model stores `(merchant_id, key)` with a `UNIQUE` constraint. When a request arrives:

1. **Fast path** (before acquiring any lock): Query `IdempotencyKey` for `(merchant, key)`. If found and not expired, return the stored `response_body` and `response_status` immediately.

2. **Safe path** (inside the `SELECT FOR UPDATE` transaction): Re-check the idempotency key with `select_for_update()`. This handles the race condition where two requests with the same key arrive simultaneously — the second one will find the key created by the first.

The stored response is the **exact JSON** returned on the first call, so the second call is byte-for-byte identical.

### What happens if the first request is in flight when the second arrives

Two simultaneous requests with the same key:

- Both pass the fast-path check (key doesn't exist yet)
- Both enter `transaction.atomic()` and try `SELECT FOR UPDATE` on the merchant row
- One wins the lock, the other blocks
- The winner creates the payout and writes the `IdempotencyKey` row, then commits
- The loser unblocks, re-checks the idempotency key inside the transaction, **finds it**, and returns the stored response

The `unique_together` constraint on `(merchant, key)` is a safety net — if somehow both transactions tried to insert the key simultaneously, one would get a `IntegrityError` and the transaction would roll back cleanly.

### Key expiry

Keys expire after 24 hours (`expires_at = now() + timedelta(hours=24)`). After expiry, the same key can be reused (treated as a new request). This matches standard payment API behavior (Stripe, etc.).

Keys are scoped per merchant — the same UUID used by two different merchants creates two independent idempotency records.

---

## 4. The State Machine

### Where failed-to-completed is blocked

In `Payout.transition_to()` in `models.py`:

```python
LEGAL_TRANSITIONS = {
    Status.PENDING:     {Status.PROCESSING},
    Status.PROCESSING:  {Status.COMPLETED, Status.FAILED},
    Status.COMPLETED:   set(),   # terminal — no transitions allowed
    Status.FAILED:      set(),   # terminal — no transitions allowed
}

def transition_to(self, new_status):
    allowed = self.LEGAL_TRANSITIONS.get(self.status, set())
    if new_status not in allowed:
        raise ValueError(
            f"Illegal state transition: {self.status} -> {new_status}"
        )
    self.status = new_status
```

`LEGAL_TRANSITIONS[Status.FAILED]` is an empty set. Any call to `transition_to()` from a failed payout raises `ValueError`. This is enforced at the model layer, not just the API layer — so it's impossible to bypass via the ORM.

The tasks.py functions `_finalize_payout_success` and `_finalize_payout_failure` both call `transition_to()` inside a `SELECT FOR UPDATE` transaction, so the state check and the state write are atomic.

---

## 5. The AI Audit

### What AI got wrong: the fund return on failure

When I asked an AI assistant to write the failure handler, it produced this:

```python
# AI-generated (WRONG)
def _finalize_payout_failure(payout_id, reason):
    payout = Payout.objects.get(id=payout_id)
    payout.status = 'failed'
    payout.failure_reason = reason
    payout.save()

    # Return funds by creating a credit entry
    LedgerEntry.objects.create(
        merchant=payout.merchant,
        amount_paise=payout.amount_paise,  # positive = credit back
        entry_type='credit',
        description=f'Refund for failed payout {payout_id}',
        payout=payout,
    )
```

**Three problems with this:**

1. **No `SELECT FOR UPDATE`**: The status check and update are not locked. A concurrent reaper task could also be processing this payout, leading to double state transitions or double refund credits.

2. **No `transaction.atomic()`**: The status update and the ledger credit are two separate DB writes. If the process crashes between them, the payout is marked failed but the funds are never returned — merchant loses money.

3. **Wrong mental model for fund return**: The ledger-based model doesn't need a credit entry on failure. Credits are only written for actual money received. The "held" balance is computed from pending/processing payouts — when a payout moves to `failed`, it's automatically excluded from the held calculation, so the funds are "returned" implicitly. Adding a credit entry would double-count the funds.

**What I replaced it with:**

```python
def _finalize_payout_failure(payout_id: str, reason: str):
    with transaction.atomic():
        payout = Payout.objects.select_for_update().get(id=payout_id)

        if payout.status != Payout.Status.PROCESSING:
            logger.warning(f"Payout {payout_id} expected processing, got {payout.status}")
            return

        payout.transition_to(Payout.Status.FAILED)
        payout.failure_reason = reason
        payout.save(update_fields=['status', 'failure_reason', 'updated_at'])

        # No ledger entry — funds are returned implicitly because
        # failed payouts are excluded from held balance calculation.
```

The key insight: **the ledger records settled money movement only**. Holds are tracked via payout status, not ledger entries. This is simpler, less error-prone, and means the ledger invariant (SUM = balance) is always true without needing compensating entries.
