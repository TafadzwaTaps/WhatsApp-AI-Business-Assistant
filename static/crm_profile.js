/*
 * Customer profile and history inside the existing customer drawer.
 * Customers are addressed by numeric id. Loaded after dashboard.js and uses its helpers
 * (apiFetch, escHtml, fmtTime, getCurrencySymbol).
 */
(function () {
  'use strict';

  const MUTED = 'font-family:var(--mono);font-size:11px;color:var(--text-dim);';
  const ROW = 'display:flex;justify-content:space-between;gap:8px;padding:7px 0;border-bottom:1px solid var(--border);font-family:var(--mono);font-size:11px;';
  const CONSENT = { opted_in: 'Opted in', opted_out: 'Opted out', unknown: 'Not recorded' };
  const PARTS = { memory: 'preferences', orders: 'orders', bookings: 'bookings', consent: 'consent', notes: 'notes', acquisition: 'first contact' };

  let token = 0;   // a newer drawer makes older responses irrelevant

  const byId = (id) => document.getElementById(id);
  const money = (v) => getCurrencySymbol() + parseFloat(v || 0).toFixed(2);
  const words = (v) => String(v || '').replace(/_/g, ' ');

  function message(el, text) {
    el.innerHTML = '<div style="' + MUTED + '">' + escHtml(text) + '</div>';
  }

  function facts(p) {
    const out = [];
    const add = (label, value) => { if (value !== null && value !== undefined && value !== '') out.push([label, value]); };
    add('Customer since', p.customer.first_seen ? fmtTime(p.customer.first_seen) : null);
    add('First message', p.first_contact_at ? fmtTime(p.first_contact_at) : null);
    add('Marketing consent', p.marketing_consent ? CONSENT[p.marketing_consent] : null);
    add('Pays by', words(p.preferences.payment_method));
    add('Gets orders by', words(p.preferences.fulfillment));
    add('Bookings', p.booking_count);
    add('Internal notes', p.notes_count);
    return out.map(([k, v]) =>
      '<div style="' + ROW + '"><span style="color:var(--text-dim);">' + escHtml(k) + '</span><span>' + escHtml(v) + '</span></div>'
    ).join('');
  }

  function orderRow(o) {
    const items = (o.items || []).map(i => (i.quantity > 1 ? i.quantity + '× ' : '') + i.name).join(', ') || '—';
    const state = [o.status, o.payment_status].filter(Boolean).map(words).join(' · ');
    return '<div style="padding:8px 0;border-bottom:1px solid var(--border);font-family:var(--mono);font-size:11px;">' +
      '<div style="display:flex;justify-content:space-between;gap:8px;">' +
      '<span><span class="badge badge-amber" style="font-size:10px;">#' + escHtml(o.id) + '</span> ' + escHtml(items) + '</span>' +
      '<span style="color:var(--green);white-space:nowrap;">' + escHtml(money(o.total_price)) + '</span></div>' +
      '<div style="color:var(--text-dim);margin-top:3px;">' + escHtml(fmtTime(o.created_at)) + ' · ' + escHtml(state) + '</div></div>';
  }

  function bookingRow(b) {
    const when = [b.booking_date, String(b.start_time || '').slice(0, 5)].filter(Boolean).join(' ');
    return '<div style="' + ROW + '"><span>' + escHtml(b.service_name || 'Booking') + '</span>' +
      '<span style="color:var(--text-dim);">' + escHtml(when) + ' · ' + escHtml(words(b.status)) + '</span></div>';
  }

  async function orders(id, mine, before) {
    const list = byId('drawer-orders-list');
    const old = byId('drawer-orders-more');
    if (old) old.disabled = true;
    try {
      const page = await apiFetch('/crm/customers/' + id + '/orders?limit=10' + (before ? '&before=' + before : ''));
      if (mine !== token) return;
      if (!page) throw new Error('Could not load orders.');
      if (old) old.remove();
      if (!before) list.innerHTML = '';
      if (!before && !page.items.length) return message(list, 'No orders yet.');
      list.insertAdjacentHTML('beforeend', page.items.map(orderRow).join(''));
      if (page.next_before) {
        const more = document.createElement('button');
        more.id = 'drawer-orders-more';
        more.className = 'btn btn-ghost';
        more.style.cssText = 'font-size:12px;width:100%;margin-top:8px;';
        more.textContent = 'Show older orders';
        more.addEventListener('click', () => orders(id, mine, page.next_before));
        list.appendChild(more);
      }
    } catch (e) {
      if (mine !== token) return;
      if (old) { old.disabled = false; old.textContent = 'Could not load. Try again'; }
      else message(list, '⚠ ' + e.message);
    }
  }

  async function bookings(id, mine) {
    const list = byId('drawer-bookings-list');
    try {
      const data = await apiFetch('/crm/customers/' + id + '/bookings?limit=10');
      if (mine !== token || !data || !data.items.length) return;   // null: apiFetch already told the user
      list.innerHTML = data.items.map(bookingRow).join('');
      if (data.items.length === 10) list.insertAdjacentHTML('beforeend', '<div style="' + MUTED + 'padding-top:8px;">Showing the latest 10.</div>');
      byId('drawer-bookings').style.display = '';
    } catch (e) {
      if (mine !== token) return;
      message(list, '⚠ ' + e.message);
      byId('drawer-bookings').style.display = '';
    }
  }

  async function profile(id, mine) {
    const box = byId('drawer-profile');
    try {
      const p = await apiFetch('/crm/customers/' + id + '/profile');
      if (mine !== token || !p) return;
      if (p.stats) {
        byId('drawer-orders').textContent = p.stats.order_count;
        byId('drawer-spent').textContent = money(p.stats.paid_total);
      }
      box.innerHTML = facts(p);
      if (p.partial.length) {
        box.insertAdjacentHTML('beforeend', '<div style="' + MUTED + 'padding-top:8px;">Could not load: ' +
          escHtml(p.partial.map(n => PARTS[n] || n).join(', ')) + '.</div>');
      }
      if (p.booking_count) bookings(id, mine);
    } catch (e) {
      if (mine === token) message(box, '⚠ ' + e.message);
    }
  }

  function clear() {
    token += 1;
    byId('drawer-profile').innerHTML = '';
    byId('drawer-bookings-list').innerHTML = '';
    byId('drawer-bookings').style.display = 'none';
  }

  // Returns false when the row has no customer id, so the drawer keeps its previous order list.
  function load(customer) {
    clear();
    const id = Number(customer && customer.customer_id);
    if (!Number.isInteger(id) || id <= 0) return false;
    profile(id, token);
    orders(id, token);
    return true;
  }

  window.CrmProfile = { load };
})();
