const BASE_URL = process.env.REACT_APP_API_URL || 'http://localhost:8000/api/v1';

export async function fetchMerchants() {
  const res = await fetch(`${BASE_URL}/merchants/`);
  if (!res.ok) throw new Error('Failed to fetch merchants');
  return res.json();
}

export async function fetchDashboard(merchantId) {
  const res = await fetch(`${BASE_URL}/merchants/${merchantId}/`);
  if (!res.ok) throw new Error('Failed to fetch dashboard');
  return res.json();
}

export async function createPayout(merchantId, amountPaise, bankAccountId) {
  const idempotencyKey = crypto.randomUUID();
  const res = await fetch(`${BASE_URL}/merchants/${merchantId}/payouts/`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Idempotency-Key': idempotencyKey,
    },
    body: JSON.stringify({
      amount_paise: amountPaise,
      bank_account_id: bankAccountId,
    }),
  });
  const data = await res.json();
  return { data, status: res.status, ok: res.ok };
}

export async function fetchPayouts(merchantId) {
  const res = await fetch(`${BASE_URL}/merchants/${merchantId}/payouts/`);
  if (!res.ok) throw new Error('Failed to fetch payouts');
  return res.json();
}
