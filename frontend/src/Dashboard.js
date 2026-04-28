import React, { useState, useEffect, useCallback } from 'react';
import { fetchDashboard, createPayout } from './api';

const paise = (p) => `₹${(p / 100).toFixed(2)}`;

const STATUS_COLORS = {
  pending: 'bg-yellow-100 text-yellow-800',
  processing: 'bg-blue-100 text-blue-800',
  completed: 'bg-green-100 text-green-800',
  failed: 'bg-red-100 text-red-800',
};

export default function Dashboard({ merchantId }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [payoutForm, setPayoutForm] = useState({ amount: '', bankAccountId: '' });
  const [submitting, setSubmitting] = useState(false);
  const [toast, setToast] = useState(null);

  const load = useCallback(() => {
    fetchDashboard(merchantId)
      .then(setData)
      .catch(console.error)
      .finally(() => setLoading(false));
  }, [merchantId]);

  useEffect(() => {
    setLoading(true);
    load();
  }, [load]);

  // Poll every 3 seconds for live status updates
  useEffect(() => {
    const interval = setInterval(load, 3000);
    return () => clearInterval(interval);
  }, [load]);

  const showToast = (msg, type = 'success') => {
    setToast({ msg, type });
    setTimeout(() => setToast(null), 4000);
  };

  const handlePayout = async (e) => {
    e.preventDefault();
    const amountPaise = Math.round(parseFloat(payoutForm.amount) * 100);
    if (!amountPaise || amountPaise < 100) {
      showToast('Minimum payout is ₹1.00', 'error');
      return;
    }
    if (!payoutForm.bankAccountId) {
      showToast('Select a bank account', 'error');
      return;
    }

    setSubmitting(true);
    try {
      const { data: result, ok, status } = await createPayout(
        merchantId, amountPaise, payoutForm.bankAccountId
      );
      if (ok) {
        showToast(`Payout of ${paise(amountPaise)} requested successfully`);
        setPayoutForm({ amount: '', bankAccountId: '' });
        load();
      } else {
        const msg = result.error || `Error ${status}`;
        const detail = result.available_paise !== undefined
          ? ` (available: ${paise(result.available_paise)})`
          : '';
        showToast(msg + detail, 'error');
      }
    } catch (err) {
      showToast(err.message, 'error');
    } finally {
      setSubmitting(false);
    }
  };

  if (loading && !data) {
    return <div className="p-8 text-slate-400">Loading dashboard...</div>;
  }
  if (!data) return null;

  return (
    <div className="max-w-5xl mx-auto p-6 space-y-6">
      {toast && (
        <div className={`fixed top-4 right-4 z-50 px-4 py-3 rounded-lg shadow-lg text-sm font-medium ${
          toast.type === 'error' ? 'bg-red-500 text-white' : 'bg-green-500 text-white'
        }`}>
          {toast.msg}
        </div>
      )}

      {/* Balance Cards */}
      <div className="grid grid-cols-3 gap-4">
        <BalanceCard
          label="Available Balance"
          value={paise(data.available_balance_paise)}
          sub={`${data.available_balance_paise} paise`}
          color="sky"
        />
        <BalanceCard
          label="Held Balance"
          value={paise(data.held_balance_paise)}
          sub="pending + processing payouts"
          color="amber"
        />
        <BalanceCard
          label="Total Balance"
          value={paise(data.total_balance_paise)}
          sub="credits − debits"
          color="slate"
        />
      </div>

      <div className="grid grid-cols-5 gap-6">
        {/* Payout Form */}
        <div className="col-span-2 bg-white rounded-xl border border-slate-200 p-5">
          <h2 className="font-semibold text-slate-800 mb-4">Request Payout</h2>
          <form onSubmit={handlePayout} className="space-y-4">
            <div>
              <label className="block text-sm text-slate-600 mb-1">Amount (₹)</label>
              <input
                type="number"
                step="0.01"
                min="1"
                placeholder="0.00"
                value={payoutForm.amount}
                onChange={(e) => setPayoutForm(f => ({ ...f, amount: e.target.value }))}
                className="w-full border border-slate-200 rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-sky-500"
              />
            </div>
            <div>
              <label className="block text-sm text-slate-600 mb-1">Bank Account</label>
              <select
                value={payoutForm.bankAccountId}
                onChange={(e) => setPayoutForm(f => ({ ...f, bankAccountId: e.target.value }))}
                className="w-full border border-slate-200 rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-sky-500"
              >
                <option value="">Select account</option>
                {data.bank_accounts.map((ba) => (
                  <option key={ba.id} value={ba.id}>
                    {ba.account_holder_name} — {ba.ifsc_code}
                  </option>
                ))}
              </select>
            </div>
            <button
              type="submit"
              disabled={submitting}
              className="w-full bg-sky-600 hover:bg-sky-700 disabled:opacity-50 text-white font-medium py-2 rounded-lg text-sm transition-colors"
            >
              {submitting ? 'Submitting...' : 'Request Payout'}
            </button>
          </form>
        </div>

        {/* Recent Ledger */}
        <div className="col-span-3 bg-white rounded-xl border border-slate-200 p-5">
          <h2 className="font-semibold text-slate-800 mb-4">Recent Transactions</h2>
          <div className="space-y-2 max-h-64 overflow-y-auto">
            {data.recent_ledger_entries.length === 0 && (
              <p className="text-sm text-slate-400">No transactions yet.</p>
            )}
            {data.recent_ledger_entries.map((entry) => (
              <div key={entry.id} className="flex items-center justify-between py-2 border-b border-slate-50 last:border-0">
                <div>
                  <p className="text-sm text-slate-700">{entry.description}</p>
                  <p className="text-xs text-slate-400">{new Date(entry.created_at).toLocaleString()}</p>
                </div>
                <span className={`text-sm font-semibold ${entry.amount_paise > 0 ? 'text-green-600' : 'text-red-600'}`}>
                  {entry.amount_paise > 0 ? '+' : ''}{paise(entry.amount_paise)}
                </span>
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* Payout History */}
      <div className="bg-white rounded-xl border border-slate-200 p-5">
        <div className="flex items-center justify-between mb-4">
          <h2 className="font-semibold text-slate-800">Payout History</h2>
          <span className="text-xs text-slate-400">Auto-refreshes every 3s</span>
        </div>
        {data.recent_payouts.length === 0 ? (
          <p className="text-sm text-slate-400">No payouts yet.</p>
        ) : (
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-xs text-slate-500 border-b border-slate-100">
                <th className="pb-2 font-medium">ID</th>
                <th className="pb-2 font-medium">Amount</th>
                <th className="pb-2 font-medium">Status</th>
                <th className="pb-2 font-medium">Attempts</th>
                <th className="pb-2 font-medium">Created</th>
                <th className="pb-2 font-medium">Note</th>
              </tr>
            </thead>
            <tbody>
              {data.recent_payouts.map((p) => (
                <tr key={p.id} className="border-b border-slate-50 last:border-0">
                  <td className="py-2 text-slate-400 font-mono text-xs">{p.id.slice(0, 8)}…</td>
                  <td className="py-2 font-medium text-slate-800">{paise(p.amount_paise)}</td>
                  <td className="py-2">
                    <span className={`px-2 py-0.5 rounded-full text-xs font-medium ${STATUS_COLORS[p.status] || 'bg-slate-100 text-slate-600'}`}>
                      {p.status}
                    </span>
                  </td>
                  <td className="py-2 text-slate-500">{p.attempt_count}</td>
                  <td className="py-2 text-slate-400 text-xs">{new Date(p.created_at).toLocaleString()}</td>
                  <td className="py-2 text-slate-400 text-xs truncate max-w-xs">{p.failure_reason || '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

function BalanceCard({ label, value, sub, color }) {
  const colors = {
    sky: 'border-sky-200 bg-sky-50',
    amber: 'border-amber-200 bg-amber-50',
    slate: 'border-slate-200 bg-white',
  };
  return (
    <div className={`rounded-xl border p-5 ${colors[color]}`}>
      <p className="text-xs text-slate-500 font-medium uppercase tracking-wide">{label}</p>
      <p className="text-2xl font-bold text-slate-800 mt-1">{value}</p>
      <p className="text-xs text-slate-400 mt-1">{sub}</p>
    </div>
  );
}
