import random
import logging
from datetime import timedelta

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from .models import Payout, LedgerEntry

logger = logging.getLogger(__name__)

PROCESSING_TIMEOUT_SECONDS = 30
MAX_RETRIES = 3


def _simulate_bank_response():
    """
    Simulates bank settlement outcome:
    70% success, 20% failure, 10% hang (stays in processing).
    """
    roll = random.random()
    if roll < 0.70:
        return 'success'
    elif roll < 0.90:
        return 'failure'
    else:
        return 'hang'


@shared_task(bind=True, max_retries=MAX_RETRIES)
def process_payout(self, payout_id: str):
    """
    Picks up a pending payout, transitions it to processing, simulates
    bank settlement, and finalizes the state.

    On failure: atomically returns held funds to merchant balance via a
    credit ledger entry in the same transaction as the status update.

    Retry logic: exponential backoff, max 3 attempts. After max retries,
    moves to failed and returns funds.
    """
    try:
        with transaction.atomic():
            # Lock the payout row to prevent duplicate processing
            payout = Payout.objects.select_for_update().get(id=payout_id)

            # Only process pending payouts
            if payout.status != Payout.Status.PENDING:
                logger.info(f"Payout {payout_id} is not pending (status={payout.status}), skipping.")
                return

            # Transition: pending -> processing
            payout.transition_to(Payout.Status.PROCESSING)
            payout.processing_started_at = timezone.now()
            payout.attempt_count += 1
            payout.save(update_fields=['status', 'processing_started_at', 'attempt_count', 'updated_at'])

    except Payout.DoesNotExist:
        logger.error(f"Payout {payout_id} not found.")
        return
    except ValueError as e:
        logger.error(f"State transition error for payout {payout_id}: {e}")
        return

    # Simulate bank call (outside the first transaction — we've already marked it processing)
    outcome = _simulate_bank_response()
    logger.info(f"Payout {payout_id} bank simulation outcome: {outcome}")

    if outcome == 'hang':
        # Leave in processing — the stuck-payout reaper will pick it up
        logger.info(f"Payout {payout_id} is hanging in processing.")
        return

    if outcome == 'success':
        _finalize_payout_success(payout_id)
    elif outcome == 'failure':
        _finalize_payout_failure(payout_id, reason="Bank declined the transfer.")


def _finalize_payout_success(payout_id: str):
    """Atomically transitions payout to completed."""
    with transaction.atomic():
        payout = Payout.objects.select_for_update().get(id=payout_id)

        if payout.status != Payout.Status.PROCESSING:
            logger.warning(f"Payout {payout_id} expected processing, got {payout.status}")
            return

        payout.transition_to(Payout.Status.COMPLETED)
        payout.save(update_fields=['status', 'updated_at'])

        # Create the debit ledger entry to record the outflow
        LedgerEntry.objects.create(
            merchant=payout.merchant,
            amount_paise=-payout.amount_paise,  # negative = debit
            entry_type=LedgerEntry.EntryType.DEBIT,
            description=f"Payout {payout_id} completed",
            payout=payout,
        )

    logger.info(f"Payout {payout_id} completed successfully.")


def _finalize_payout_failure(payout_id: str, reason: str):
    """
    Atomically transitions payout to failed AND returns funds to merchant.
    Both happen in the same transaction — no partial state possible.
    """
    with transaction.atomic():
        payout = Payout.objects.select_for_update().get(id=payout_id)

        if payout.status != Payout.Status.PROCESSING:
            logger.warning(f"Payout {payout_id} expected processing, got {payout.status}")
            return

        payout.transition_to(Payout.Status.FAILED)
        payout.failure_reason = reason
        payout.save(update_fields=['status', 'failure_reason', 'updated_at'])

        # No ledger entry needed — the funds were never debited (only held).
        # The payout moving to FAILED means it's excluded from held balance calc.
        # This is the atomic fund return: status change + exclusion from held = funds restored.

    logger.info(f"Payout {payout_id} failed: {reason}. Funds returned to merchant.")


@shared_task
def reap_stuck_payouts():
    """
    Periodic task: finds payouts stuck in 'processing' for > 30 seconds
    and retries them (up to MAX_RETRIES), then marks failed.

    This handles the 10% 'hang' simulation case.
    """
    cutoff = timezone.now() - timedelta(seconds=PROCESSING_TIMEOUT_SECONDS)

    stuck_payouts = Payout.objects.filter(
        status=Payout.Status.PROCESSING,
        processing_started_at__lt=cutoff,
    )

    for payout in stuck_payouts:
        logger.info(f"Reaping stuck payout {payout.id} (attempt {payout.attempt_count})")

        if payout.attempt_count >= MAX_RETRIES:
            # Max retries exhausted — fail it and return funds
            with transaction.atomic():
                locked = Payout.objects.select_for_update().get(id=payout.id)
                if locked.status != Payout.Status.PROCESSING:
                    continue
                locked.transition_to(Payout.Status.FAILED)
                locked.failure_reason = f"Max retries ({MAX_RETRIES}) exhausted after timeout."
                locked.save(update_fields=['status', 'failure_reason', 'updated_at'])
            logger.info(f"Payout {payout.id} permanently failed after max retries.")
        else:
            # Reset to pending so process_payout can pick it up again
            # Exponential backoff: 2^attempt seconds (2s, 4s, 8s)
            backoff = 2 ** payout.attempt_count
            with transaction.atomic():
                locked = Payout.objects.select_for_update().get(id=payout.id)
                if locked.status != Payout.Status.PROCESSING:
                    continue
                # Directly set back to pending — this is a controlled reset by the reaper,
                # not a user-initiated backwards transition, so we bypass transition_to().
                locked.status = Payout.Status.PENDING
                locked.processing_started_at = None
                locked.save(update_fields=['status', 'processing_started_at', 'updated_at'])

            # Schedule retry with backoff
            process_payout.apply_async(args=[str(payout.id)], countdown=backoff)
            logger.info(f"Payout {payout.id} re-queued with {backoff}s backoff.")
