/*
 * attribution.js - first-touch sign-up attribution (ENG-REQ-002, frontend half).
 *
 * Keeps the campaign tags (utm_*), landing path, external referrer host and the
 * first-seen date of a visitor's first visit in localStorage key "wb_attr" for
 * 90 days, so the sign-up form can send them with /auth/signup.
 * First-party localStorage only; no network calls, no third parties, no personal data.
 * Values are validated here and again on the server. Never throws.
 */
(function () {
  'use strict';

  var KEY = 'wb_attr';
  var TTL_MS = 90 * 24 * 60 * 60 * 1000;
  var UTM_KEYS = ['utm_source', 'utm_medium', 'utm_campaign', 'utm_content', 'utm_term'];
  var UTM_RE = /^[a-z0-9_-]{1,64}$/;
  var PATH_RE = /^\/[A-Za-z0-9\/_.~%-]*$/;
  var LABEL_RE = /^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/;
  var DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
  var LONG_DIGITS_RE = /\d{9,}/;

  function looksPersonal(v) {
    var decoded = v;
    try { decoded = decodeURIComponent(v); } catch (e) { /* keep raw */ }
    return v.indexOf('@') !== -1 || decoded.indexOf('@') !== -1 ||
      LONG_DIGITS_RE.test(v) || LONG_DIGITS_RE.test(decoded);
  }

  function cleanUtm(v) {
    v = String(v).trim().toLowerCase();
    return UTM_RE.test(v) ? v : null;
  }

  function cleanPath(v) {
    v = String(v).split('#')[0].split('?')[0];
    if (v.charAt(0) !== '/' || v.charAt(1) === '/' || v.length > 128) return null;
    return PATH_RE.test(v) ? v : null;
  }

  function cleanHost(v) {
    v = String(v).trim().toLowerCase();
    if (v.charAt(v.length - 1) === '.') v = v.slice(0, -1);
    if (!v || v.length > 253) return null;
    var labels = v.split('.');
    for (var i = 0; i < labels.length; i++) {
      if (!LABEL_RE.test(labels[i])) return null;
    }
    return v;
  }

  function cleanDate(v) {
    v = String(v);
    return DATE_RE.test(v) ? v : null;
  }

  var CLEANERS = {
    landing_path: cleanPath,
    referrer_host: cleanHost,
    first_seen: cleanDate
  };
  for (var u = 0; u < UTM_KEYS.length; u++) CLEANERS[UTM_KEYS[u]] = cleanUtm;

  // Keep only whitelisted, well-formed string values. Returns null when nothing survives.
  function sanitize(raw) {
    if (!raw || typeof raw !== 'object') return null;
    var out = {};
    var n = 0;
    for (var k in CLEANERS) {
      if (!Object.prototype.hasOwnProperty.call(CLEANERS, k)) continue;
      var v = raw[k];
      if (typeof v !== 'string' || !v || v.length > 512) continue;
      if (looksPersonal(v)) continue;
      var c = CLEANERS[k](v);
      if (c && !looksPersonal(c)) { out[k] = c; n++; }
    }
    return n ? out : null;
  }

  function today() {
    var d = new Date();
    var m = d.getMonth() + 1;
    var day = d.getDate();
    return d.getFullYear() + '-' + (m < 10 ? '0' : '') + m + '-' + (day < 10 ? '0' : '') + day;
  }

  function readStored() {
    var raw = window.localStorage.getItem(KEY);
    if (!raw) return null;
    var obj = null;
    try { obj = JSON.parse(raw); } catch (e) { return null; }   // corrupt value: recapture
    if (!obj || typeof obj !== 'object' || typeof obj.exp !== 'number' || obj.exp < Date.now()) {
      return null;
    }
    return sanitize(obj.v);
  }

  function capture() {
    var data = {};
    var params = null;
    try { params = new URLSearchParams(window.location.search); } catch (e) { params = null; }
    if (params) {
      for (var i = 0; i < UTM_KEYS.length; i++) {
        var val = params.get(UTM_KEYS[i]);
        if (val) data[UTM_KEYS[i]] = val;
      }
    }
    data.landing_path = window.location.pathname;
    try {
      if (document.referrer) {
        var ref = new URL(document.referrer);
        if (ref.hostname && ref.hostname !== window.location.hostname) {
          data.referrer_host = ref.hostname;
        }
      }
    } catch (e) { /* ignore unparsable referrer */ }
    data.first_seen = today();
    return sanitize(data);
  }

  // First touch: store only when nothing valid (and unexpired) is stored yet.
  try {
    if (!readStored()) {
      var fresh = capture();
      if (fresh) {
        window.localStorage.setItem(KEY, JSON.stringify({ v: fresh, exp: Date.now() + TTL_MS }));
      } else {
        window.localStorage.removeItem(KEY);
      }
    }
  } catch (e) { /* storage blocked or unavailable: attribution is optional */ }

  window.wbGetAttribution = function () {
    try {
      return readStored();
    } catch (e) {
      return null;
    }
  };
})();
