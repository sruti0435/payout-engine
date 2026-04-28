import uuid
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from datetime import timedelta
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .models import Merchant, BankAccount, LedgerEntry, Payout, IdempotencyKey
from .serializers import (
    MerchantDashboardSerializer, CreatePayoutSerializer, PayoutSerializer
)
from .tasks import process_payout


@api_view(['GET'])
def merchant_list(request):
    merchants = Merchant.objects.all()
    data = [{'id': str(m.id), 'name': m.name, 'email': m.email} for m in merchants]
    return Response(data)


@api_view(['GET'])
def merchant_dashboard(request, merchant_id):
    try:
        merchant = Merchant.objects.prefetch_related('bank_accounts').get(id=merchant_id)
    except Merchant.DoesNotExist:
        return Response({'error': 'Merchant not found'}, status=404)

    serializer = MerchantDashboardSerializer(merchant)
    return Response(serializer.data)


@api_view(['GET', 'POST'])
def create_or_list_payouts(request, merchant_id):
    if request.method == 'GET':
        return _list_payouts(request, merchant_id)
    return _create_payout(request, merchant_id)


@api_view(['POST'])
def create_payout_v1(request):
    """
    POST /api/v1/payouts — spec-required endpoint.
    merchant_id must be in the request body.
    """
    merchant_id = request.data.get('merchant_id')
    if not merchant_id:
        return Response({'error': 'merchant_id is required'}, status=400)
    return _create_payout(request, merchant_id)


def _list_payouts(request, merchant_id):
    try:
        merchant = Merchant.objects.get(id=merchant_id)
    except Merchant.DoesNotExist:
        return Response({'error': 'Merchant not found'}, status=404)

    payouts = merchant.payouts.all()
    serializer = PayoutSerializer(payouts, many=True)
    return Response(serializer.data)


def _create_payout(request, merchant_id):
    """
    Core payout creation logic.

    Concurrency safety: SELECT FOR UPDATE on the merchant row ensures
    only one transaction can check-and-deduct at a time.

    Idempotency: We check for an existing key BEFORE acquiring the lock
    (cheap path), then re-check INSIDE the transaction (safe path for
    simultaneous duplicate requests).
    """
    # --- Validate idempotency key header ---
    idempotency_key = request.headers.get('Idempotency-Key', '').strip()
    if not idempotency_key:
        return Response(
            {'error': 'Idempotency-Key header is required'},
            status=status.HTTP_400_BAD_REQUEST
        )
    try:
        uuid.UUID(idempotency_key)
    except ValueError:
        return Response(
            {'error': 'Idempotency-Key must be a valid UUID'},
            status=status.HTTP_400_BAD_REQUEST
        )

    try:
        merchant = Merchant.objects.get(id=merchant_id)
    except (Merchant.DoesNotExist, Exception):
        return Response({'error': 'Merchant not found'}, status=404)

    # --- Fast path: check idempotency key before acquiring any lock ---
    existing_key = IdempotencyKey.objects.filter(
        merchant=merchant, key=idempotency_key
    ).first()
    if existing_key and not existing_key.is_expired():
        return Response(existing_key.response_body, status=existing_key.response_status)

    # --- Validate request body ---
    serializer = CreatePayoutSerializer(data=request.data)
    if not serializer.is_valid():
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    amount_paise = serializer.validated_data['amount_paise']
    bank_account_id = serializer.validated_data['bank_account_id']

    try:
        bank_account = BankAccount.objects.get(id=bank_account_id, merchant=merchant, is_active=True)
    except BankAccount.DoesNotExist:
        return Response({'error': 'Bank account not found or inactive'}, status=404)

    payout = None
    response_body = None
    response_status_code = None

    # --- Critical section: acquire row-level lock on merchant ---
    # SELECT FOR UPDATE prevents any other transaction from reading/writing
    # this merchant row until we commit. This is the database primitive that
    # makes check-then-deduct atomic.
    try:
        with transaction.atomic():
            # Re-lock the merchant row — no other transaction can proceed past
            # this point for the same merchant until we commit or rollback.
            locked_merchant = Merchant.objects.select_for_update().get(id=merchant_id)

            # Re-check idempotency key INSIDE the transaction to handle the
            # case where two requests arrive simultaneously with the same key.
            existing_key = IdempotencyKey.objects.filter(
                merchant=locked_merchant, key=idempotency_key
            ).select_for_update().first()
            if existing_key and not existing_key.is_expired():
                return Response(existing_key.response_body, status=existing_key.response_status)

            # Compute available balance at DB level — SUM of all ledger entries
            # minus held amounts from pending/processing payouts.
            total = locked_merchant.ledger_entries.aggregate(
                total=Sum('amount_paise')
            )['total'] or 0

            held = locked_merchant.payouts.filter(
                status__in=[Payout.Status.PENDING, Payout.Status.PROCESSING]
            ).aggregate(total=Sum('amount_paise'))['total'] or 0

            available = total - held

            if available < amount_paise:
                response_body = {
                    'error': 'Insufficient balance',
                    'available_paise': available,
                    'requested_paise': amount_paise,
                }
                response_status_code = status.HTTP_422_UNPROCESSABLE_ENTITY

                IdempotencyKey.objects.create(
                    merchant=locked_merchant,
                    key=idempotency_key,
                    response_status=response_status_code,
                    response_body=response_body,
                    expires_at=timezone.now() + timedelta(hours=24),
                )
                return Response(response_body, status=response_status_code)

            # Create the payout — funds are now "held" (pending status)
            payout = Payout.objects.create(
                merchant=locked_merchant,
                bank_account=bank_account,
                amount_paise=amount_paise,
                status=Payout.Status.PENDING,
            )

            response_body = {
                'id': str(payout.id),
                'merchant': str(payout.merchant_id),
                'bank_account': str(payout.bank_account_id),
                'amount_paise': payout.amount_paise,
                'status': payout.status,
                'attempt_count': payout.attempt_count,
                'failure_reason': payout.failure_reason,
                'created_at': payout.created_at.isoformat(),
                'updated_at': payout.updated_at.isoformat(),
            }
            response_status_code = status.HTTP_201_CREATED

            IdempotencyKey.objects.create(
                merchant=locked_merchant,
                key=idempotency_key,
                response_status=response_status_code,
                response_body=response_body,
                expires_at=timezone.now() + timedelta(hours=24),
            )

    except Exception as e:
        return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    # Dispatch background task AFTER the transaction commits
    # so the worker always sees the committed payout row.
    if payout:
        process_payout.delay(str(payout.id))

    return Response(response_body, status=response_status_code)


@api_view(['GET'])
def payout_detail(request, merchant_id, payout_id):
    try:
        payout = Payout.objects.get(id=payout_id, merchant_id=merchant_id)
    except Payout.DoesNotExist:
        return Response({'error': 'Payout not found'}, status=404)

    serializer = PayoutSerializer(payout)
    return Response(serializer.data)
