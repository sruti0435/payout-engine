import uuid
from django.db import models
from django.db.models import Sum
from django.utils import timezone


class Merchant(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255)
    email = models.EmailField(unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name

    def get_balance(self):
        """
        Balance = SUM of all ledger entries (credits are positive, debits are negative).
        This is a DB-level aggregation — never Python arithmetic on fetched rows.
        """
        result = self.ledger_entries.aggregate(total=Sum('amount_paise'))
        return result['total'] or 0

    def get_available_balance(self):
        """Available = total balance minus held (pending payout) amounts."""
        total = self.get_balance()
        held = self.payouts.filter(
            status__in=[Payout.Status.PENDING, Payout.Status.PROCESSING]
        ).aggregate(total=Sum('amount_paise'))['total'] or 0
        return total - held

    def get_held_balance(self):
        held = self.payouts.filter(
            status__in=[Payout.Status.PENDING, Payout.Status.PROCESSING]
        ).aggregate(total=Sum('amount_paise'))['total'] or 0
        return held


class BankAccount(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    merchant = models.ForeignKey(Merchant, on_delete=models.CASCADE, related_name='bank_accounts')
    account_number = models.CharField(max_length=20)
    ifsc_code = models.CharField(max_length=11)
    account_holder_name = models.CharField(max_length=255)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.account_holder_name} - {self.account_number[-4:].rjust(len(self.account_number), '*')}"


class LedgerEntry(models.Model):
    """
    Append-only ledger. Credits are positive, debits are negative (in paise).
    Balance is always derived from SUM — never stored directly.
    """
    class EntryType(models.TextChoices):
        CREDIT = 'credit', 'Credit'
        DEBIT = 'debit', 'Debit'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    merchant = models.ForeignKey(Merchant, on_delete=models.PROTECT, related_name='ledger_entries')
    # Positive for credits, negative for debits — single column makes SUM trivial
    amount_paise = models.BigIntegerField()
    entry_type = models.CharField(max_length=10, choices=EntryType.choices)
    description = models.CharField(max_length=500)
    # Link to payout if this entry is a debit/refund for a payout
    payout = models.ForeignKey(
        'Payout', on_delete=models.PROTECT, null=True, blank=True, related_name='ledger_entries'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.entry_type} {self.amount_paise} paise for {self.merchant.name}"


class IdempotencyKey(models.Model):
    """
    Stores idempotency keys scoped per merchant. Expires after 24 hours.
    The response_body stores the exact JSON we returned on first call.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    merchant = models.ForeignKey(Merchant, on_delete=models.CASCADE, related_name='idempotency_keys')
    key = models.CharField(max_length=255)
    response_status = models.IntegerField()
    response_body = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    class Meta:
        # Key uniqueness is scoped per merchant
        unique_together = [('merchant', 'key')]
        indexes = [models.Index(fields=['merchant', 'key'])]

    def is_expired(self):
        return timezone.now() > self.expires_at

    def __str__(self):
        return f"IdempotencyKey({self.key}) for {self.merchant.name}"


class Payout(models.Model):
    """
    State machine: pending -> processing -> completed | failed
    Backwards transitions are rejected at the model level.
    """
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        PROCESSING = 'processing', 'Processing'
        COMPLETED = 'completed', 'Completed'
        FAILED = 'failed', 'Failed'

    # Legal forward transitions only
    LEGAL_TRANSITIONS = {
        Status.PENDING: {Status.PROCESSING},
        Status.PROCESSING: {Status.COMPLETED, Status.FAILED},
        Status.COMPLETED: set(),
        Status.FAILED: set(),
    }

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    merchant = models.ForeignKey(Merchant, on_delete=models.PROTECT, related_name='payouts')
    bank_account = models.ForeignKey(BankAccount, on_delete=models.PROTECT, related_name='payouts')
    amount_paise = models.BigIntegerField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    attempt_count = models.IntegerField(default=0)
    failure_reason = models.CharField(max_length=500, blank=True)
    # Tracks when processing started, used for stuck-payout detection
    processing_started_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def transition_to(self, new_status):
        """
        Enforces the state machine. Raises ValueError on illegal transitions.
        Does NOT save — caller must call save() or use update() for atomicity.
        """
        allowed = self.LEGAL_TRANSITIONS.get(self.status, set())
        if new_status not in allowed:
            raise ValueError(
                f"Illegal state transition: {self.status} -> {new_status}"
            )
        self.status = new_status

    def __str__(self):
        return f"Payout({self.id}) {self.amount_paise} paise [{self.status}]"
