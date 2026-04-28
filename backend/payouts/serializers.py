from rest_framework import serializers
from .models import Merchant, BankAccount, LedgerEntry, Payout


class BankAccountSerializer(serializers.ModelSerializer):
    class Meta:
        model = BankAccount
        fields = ['id', 'account_number', 'ifsc_code', 'account_holder_name', 'is_active']


class LedgerEntrySerializer(serializers.ModelSerializer):
    class Meta:
        model = LedgerEntry
        fields = ['id', 'amount_paise', 'entry_type', 'description', 'payout', 'created_at']


class PayoutSerializer(serializers.ModelSerializer):
    class Meta:
        model = Payout
        fields = [
            'id', 'merchant', 'bank_account', 'amount_paise', 'status',
            'attempt_count', 'failure_reason', 'created_at', 'updated_at'
        ]
        read_only_fields = ['id', 'merchant', 'status', 'attempt_count', 'failure_reason', 'created_at', 'updated_at']


class CreatePayoutSerializer(serializers.Serializer):
    amount_paise = serializers.IntegerField(min_value=1)
    bank_account_id = serializers.UUIDField()

    def validate_amount_paise(self, value):
        # Minimum payout: 1 rupee (100 paise)
        if value < 100:
            raise serializers.ValidationError("Minimum payout is 100 paise (1 rupee).")
        return value


class MerchantDashboardSerializer(serializers.ModelSerializer):
    available_balance_paise = serializers.SerializerMethodField()
    held_balance_paise = serializers.SerializerMethodField()
    total_balance_paise = serializers.SerializerMethodField()
    recent_ledger_entries = serializers.SerializerMethodField()
    recent_payouts = serializers.SerializerMethodField()
    bank_accounts = BankAccountSerializer(many=True)

    class Meta:
        model = Merchant
        fields = [
            'id', 'name', 'email',
            'available_balance_paise', 'held_balance_paise', 'total_balance_paise',
            'recent_ledger_entries', 'recent_payouts', 'bank_accounts',
        ]

    def get_available_balance_paise(self, obj):
        return obj.get_available_balance()

    def get_held_balance_paise(self, obj):
        return obj.get_held_balance()

    def get_total_balance_paise(self, obj):
        return obj.get_balance()

    def get_recent_ledger_entries(self, obj):
        entries = obj.ledger_entries.all()[:20]
        return LedgerEntrySerializer(entries, many=True).data

    def get_recent_payouts(self, obj):
        payouts = obj.payouts.all()[:20]
        return PayoutSerializer(payouts, many=True).data
