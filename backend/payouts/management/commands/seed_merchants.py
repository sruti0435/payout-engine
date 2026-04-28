from django.core.management.base import BaseCommand
from django.db import transaction
from payouts.models import Merchant, BankAccount, LedgerEntry


SEED_DATA = [
    {
        'name': 'Arjun Sharma Design Studio',
        'email': 'arjun@designstudio.in',
        'bank': {
            'account_number': '1234567890123456',
            'ifsc_code': 'HDFC0001234',
            'account_holder_name': 'Arjun Sharma',
        },
        'credits': [
            (500000, 'Payment from Acme Corp - Logo Design'),
            (250000, 'Payment from TechStart Inc - Brand Kit'),
            (175000, 'Payment from GlobalCo - Social Media Assets'),
        ],
    },
    {
        'name': 'Priya Nair Freelance Dev',
        'email': 'priya@freelancedev.in',
        'bank': {
            'account_number': '9876543210987654',
            'ifsc_code': 'ICIC0005678',
            'account_holder_name': 'Priya Nair',
        },
        'credits': [
            (1000000, 'Payment from StartupXYZ - Full Stack Development'),
            (300000, 'Payment from FinTech Co - API Integration'),
            (450000, 'Payment from EduPlatform - LMS Development'),
        ],
    },
    {
        'name': 'Ravi Kumar Content Agency',
        'email': 'ravi@contentagency.in',
        'bank': {
            'account_number': '1122334455667788',
            'ifsc_code': 'SBIN0009012',
            'account_holder_name': 'Ravi Kumar',
        },
        'credits': [
            (200000, 'Payment from MediaHouse - Blog Content Package'),
            (350000, 'Payment from SaaS Co - Technical Writing'),
            (125000, 'Payment from E-commerce Brand - Product Descriptions'),
        ],
    },
]


class Command(BaseCommand):
    help = 'Seed the database with test merchants, bank accounts, and credit history'

    def add_arguments(self, parser):
        parser.add_argument(
            '--clear',
            action='store_true',
            help='Clear existing data before seeding',
        )

    def handle(self, *args, **options):
        if options['clear']:
            self.stdout.write('Clearing existing data...')
            LedgerEntry.objects.all().delete()
            BankAccount.objects.all().delete()
            Merchant.objects.all().delete()

        with transaction.atomic():
            for data in SEED_DATA:
                merchant, created = Merchant.objects.get_or_create(
                    email=data['email'],
                    defaults={'name': data['name']},
                )
                action = 'Created' if created else 'Found existing'
                self.stdout.write(f"{action} merchant: {merchant.name} ({merchant.id})")

                bank, _ = BankAccount.objects.get_or_create(
                    merchant=merchant,
                    account_number=data['bank']['account_number'],
                    defaults={
                        'ifsc_code': data['bank']['ifsc_code'],
                        'account_holder_name': data['bank']['account_holder_name'],
                    },
                )

                if created:
                    for amount, description in data['credits']:
                        LedgerEntry.objects.create(
                            merchant=merchant,
                            amount_paise=amount,
                            entry_type=LedgerEntry.EntryType.CREDIT,
                            description=description,
                        )
                    total = sum(a for a, _ in data['credits'])
                    self.stdout.write(
                        f"  Seeded {len(data['credits'])} credits, total balance: "
                        f"₹{total / 100:.2f} ({total} paise)"
                    )

        self.stdout.write(self.style.SUCCESS('\nSeed complete. Merchant IDs:'))
        for m in Merchant.objects.all():
            self.stdout.write(f"  {m.name}: {m.id}")
