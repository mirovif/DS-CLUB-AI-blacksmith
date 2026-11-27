'use strict';

const backend = (() => {
  async function request(path, body, signal) {
    const timeout = AbortSignal.timeout(path === '/explanations' ? 155000 : 12000);
    const response = await fetch(path, {
      credentials: 'same-origin',
      cache: 'no-store',
      signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
      ...(body === undefined ? {} : {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      }),
    });
    const result = await response.json();
    if (!response.ok && !(path === '/explanations' && response.status === 403 && result.status === 'forbidden')) {
      const error = new Error(`HTTP ${response.status}`);
      error.status = response.status;
      throw error;
    }
    return result;
  }

  function source(value) {
    if (typeof value !== 'string' || !value.trim()) return null;
    try {
      const url = new URL(value, location.href);
      return ['https:', 'http:'].includes(url.protocol) && !url.username && !url.password ? url.href : null;
    } catch {
      return null;
    }
  }

  function decision(payload) {
    if (!payload.profile || !Array.isArray(payload.profile.purchases) ||
        !Array.isArray(payload.cards) || typeof payload.decision_id !== 'string') {
      throw new Error('Invalid recommendations response');
    }
    const offers = payload.cards.filter((card) =>
      card.available === true && typeof card.offer_ref === 'string' && card.offer_ref &&
      Number.isFinite(card.amount) && card.amount > 0 && /^[A-Z]{3}$/.test(card.currency)
    ).slice(0, 3).map((card) => ({
      id: card.offer_ref,
      offerId: card.offer_id,
      evidenceId: `${card.offer_id}:${card.version}`,
      name: card.name,
      relation: card.relation_type,
      itemId: card.item_id,
      sku: card.sku,
      amount: card.amount,
      currency: card.currency,
      amountUnit: card.amount_unit === 'address' ? 'address' : null,
      reason: card.fact,
      checkedAt: card.checked_at,
      source: source(card.source_url),
    }));
    return { id: payload.decision_id, profile: payload.profile, offers,
      graph: payload.graph, rejected: payload.rejected ?? [] };
  }

  function explanation(payload, offers) {
    const refs = new Set(Array.isArray(payload.remove_offer_refs) ? payload.remove_offer_refs : []);
    if (typeof payload.remove_offer_ref === 'string') refs.add(payload.remove_offer_ref);
    const evidence = new Set(Array.isArray(payload.evidence_ids) ? payload.evidence_ids : []);
    return {
      status: payload.status,
      text: payload.text,
      removeRefs: [...refs],
      sources: payload.status === 'ok' ? offers.filter((offer) => evidence.has(offer.evidenceId)) : [],
      cost: payload.cost,
      checkedAt: payload.checked_at,
      latency: payload.latency_ms,
      usage: payload.usage,
      fallback: payload.fallback,
    };
  }

  return {
    profiles: async () => (await request('/api/profiles')).profiles,
    open: (profileId) => request('/api/session', { profile_id: profileId }),
    load: async () => decision(await request('/api/recommendations')),
    explain: async (offerRef, intent, offers, signal) => explanation(
      await request('/explanations', { offer_ref: offerRef, intent }, signal), offers
    ),
    snapshot: (action) => request('/api/demo/snapshot', { action }),
    impressions: (decisionId, refs) => request('/api/impressions', { decision_id: decisionId, offer_refs: refs }),
    source, decision, explanation,
  };
})();
