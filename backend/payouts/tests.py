"""
Tests for the Playto Payout Engine.

Two required tests:
1. Concurrency: Two simultaneous 60-rupee payout requests against a 100-rupee balance.
   Exactly one must succeed, the other must be rejected.

2. Idempotency: Same Idempotency-Key sent twice returns identical response,
   no duplicate payout created.
"""
import uuid
import threading
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from rest_framework.test import APIClient

from .models import Merchant, BankAccount, LedgerEntry, Payout, IdempotencyKey


def create_test_merchant(name='Test Merchant', email=None, balance_paise=10000):
    """Helper: create a merchant with a given balance and a bank account."""
    email = email or f'{uuid.uuid4()}@test.com'
    merchant = Merchant.objects.create(name=name, email=email)
    bank = BankAccount.objects.create(
        merchant=merchant,
        account_number='1234567890',
        ifsc_code='HDFC0001234',
        account_holder_name=name,
    )
    if balance_paise > 0:
        LedgerEntry.objects.create(
            merchant=merchant,
            amount_paise=balance_paise,
            entry_type=LedgerEntry.EntryType.CREDIT,
            description='Test credit',
        )
    return merchant, bank


class IdempotencyTest(TestCase):
    """
    Test that the same Idempotency-Key returns the exact same response
    and does not create a duplicate payout.
    """

    def setUp(self):
        self.client = APIClient()
        # 100 rupees = 10000 paise
        self.merchant, self.bank = create_test_merchant(balance_paise=10000)
        self.url = f'/api/v1/merchants/{self.merchant.id}/payouts/'
        self.idempotency_key = str(uuid.uuid4())

    def test_same_key_returns_same_response(self):
        payload = {
            'amount_paise': 5000,
            'bank_account_id': str(self.bank.id),
        }
        headers = {'HTTP_IDEMPOTENCY_KEY': self.idempotency_key}

        response1 = self.client.post(self.url, payload, format='json', **headers)
        response2 = self.client.post(self.url, payload, format='json', **headers)

        self.assertEqual(response1.status_code, 201)
        self.assertEqual(response2.status_code, 201)

        # Exact same response body
        self.assertEqual(response1.data['id'], response2.data['id'])
        self.assertEqual(response1.data['amount_paise'], response2.data['amount_paise'])

        # Only one payout created
        payout_count = Payout.objects.filter(merchant=self.merchant).count()
        self.assertEqual(payout_count, 1)

    def test_different_keys_create_different_payouts(self):
        payload = {'amount_paise': 2000, 'bank_account_id': str(self.bank.id)}

        r1 = self.client.post(self.url, payload, format='json',
                               **{'HTTP_IDEMPOTENCY_KEY': str(uuid.uuid4())})
        r2 = self.client.post(self.url, payload, format='json',
                               **{'HTTP_IDEMPOTENCY_KEY': str(uuid.uuid4())})

        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r2.status_code, 201)
        self.assertNotEqual(r1.data['id'], r2.data['id'])
        self.assertEqual(Payout.objects.filter(merchant=self.merchant).count(), 2)

    def test_missing_idempotency_key_returns_400(self):
        payload = {'amount_paise': 5000, 'bank_account_id': str(self.bank.id)}
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('Idempotency-Key', response.data['error'])

    def test_idempotency_key_scoped_per_merchant(self):
        """Same key used by two different merchants should create two separate payouts."""
        merchant2, bank2 = create_test_merchant(
            name='Merchant 2', email='m2@test.com', balance_paise=10000
        )
        shared_key = str(uuid.uuid4())
        payload = {'amount_paise': 3000, 'bank_account_id': str(self.bank.id)}
        payload2 = {'amount_paise': 3000, 'bank_account_id': str(bank2.id)}

        r1 = self.client.post(
            f'/api/v1/merchants/{self.merchant.id}/payouts/',
            payload, format='json', **{'HTTP_IDEMPOTENCY_KEY': shared_key}
        )
        r2 = self.client.post(
            f'/api/v1/merchants/{merchant2.id}/payouts/',
            payload2, format='json', **{'HTTP_IDEMPOTENCY_KEY': shared_key}
        )

        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r2.status_code, 201)
        # Different payouts — key is scoped per merchant
        self.assertNotEqual(r1.data['id'], r2.data['id'])


class ConcurrencyTest(TransactionTestCase):
    """
    Test that two simultaneous payout requests for 60 rupees against a
    100-rupee balance result in exactly one success and one rejection.

    Uses TransactionTestCase (not TestCase) because we need real DB transactions
    to test SELECT FOR UPDATE behavior — TestCase wraps everything in one
    transaction which would make the lock a no-op.
    """

    def setUp(self):
        self.client = APIClient()
        # 100 rupees = 10000 paise
        self.merchant, self.bank = create_test_merchant(balance_paise=10000)
        self.url = f'/api/v1/merchants/{self.merchant.id}/payouts/'

    def test_concurrent_overdraw_prevention(self):
        """
        Two threads each try to withdraw 6000 paise (60 rupees) from a
        10000 paise (100 rupee) balance. Exactly one should succeed.
        """
        results = []
        errors = []

        def make_payout_request():
            client = APIClient()
            try:
                response = client.post(
                    self.url,
                    {'amount_paise': 6000, 'bank_account_id': str(self.bank.id)},
                    format='json',
                    **{'HTTP_IDEMPOTENCY_KEY': str(uuid.uuid4())}
                )
                results.append(response.status_code)
            except Exception as e:
                errors.append(str(e))

        t1 = threading.Thread(target=make_payout_request)
        t2 = threading.Thread(target=make_payout_request)

        t1.start()
        t2.start()
        t1.join()
        t2.join()

        self.assertEqual(len(errors), 0, f"Unexpected errors: {errors}")
        self.assertEqual(len(results), 2)

        success_count = results.count(201)
        rejection_count = results.count(422)

        self.assertEqual(success_count, 1,
                         f"Expected exactly 1 success, got {success_count}. Results: {results}")
        self.assertEqual(rejection_count, 1,
                         f"Expected exactly 1 rejection, got {rejection_count}. Results: {results}")

        # Verify only one payout was created
        payout_count = Payout.objects.filter(merchant=self.merchant).count()
        self.assertEqual(payout_count, 1)

        # Verify balance integrity: available + held = total
        merchant = Merchant.objects.get(id=self.merchant.id)
        total = merchant.get_balance()
        available = merchant.get_available_balance()
        held = merchant.get_held_balance()
        self.assertEqual(available + held, total)
        # Total credits are still 10000 — ledger entries don't change
        from django.db.models import Sum
        credits_total = merchant.ledger_entries.filter(
            entry_type=LedgerEntry.EntryType.CREDIT
        ).aggregate(total=Sum('amount_paise'))['total'] or 0
        self.assertEqual(credits_total, 10000)

    def test_balance_integrity_invariant(self):
        """
        The sum of credits minus debits must always equal the displayed balance.
        This is the core ledger invariant.
        """
        from django.db.models import Sum

        merchant = Merchant.objects.get(id=self.merchant.id)

        # Compute balance two ways and assert they match
        db_sum = merchant.ledger_entries.aggregate(total=Sum('amount_paise'))['total'] or 0
        method_balance = merchant.get_balance()

        self.assertEqual(db_sum, method_balance)
        self.assertEqual(db_sum, 10000)


class StateMachineTest(TestCase):
    """Tests that illegal state transitions are rejected."""

    def setUp(self):
        self.merchant, self.bank = create_test_merchant(balance_paise=10000)

    def _make_payout(self, status=Payout.Status.PENDING):
        return Payout.objects.create(
            merchant=self.merchant,
            bank_account=self.bank,
            amount_paise=1000,
            status=status,
        )

    def test_legal_transitions(self):
        p = self._make_payout(Payout.Status.PENDING)
        p.transition_to(Payout.Status.PROCESSING)
        self.assertEqual(p.status, Payout.Status.PROCESSING)

        p.transition_to(Payout.Status.COMPLETED)
        self.assertEqual(p.status, Payout.Status.COMPLETED)

    def test_illegal_completed_to_pending(self):
        p = self._make_payout(Payout.Status.COMPLETED)
        with self.assertRaises(ValueError):
            p.transition_to(Payout.Status.PENDING)

    def test_illegal_failed_to_completed(self):
        p = self._make_payout(Payout.Status.FAILED)
        with self.assertRaises(ValueError):
            p.transition_to(Payout.Status.COMPLETED)

    def test_illegal_pending_to_completed(self):
        p = self._make_payout(Payout.Status.PENDING)
        with self.assertRaises(ValueError):
            p.transition_to(Payout.Status.COMPLETED)
