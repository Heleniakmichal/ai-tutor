/* The transcript of the current conversation, kept on this device only (localStorage) so that it survives a reload.
 * One record: {v, id, user, server, entries: [{k: 'me'|'al'|'gap', t: text, w: label}]}
 *   v      format of the record       id      this conversation (stays until "New conversation" / sign-out)
 *   user   whose it is                server  the server's conversation that the tutor's memory belongs to
 * Bounded in size; unusable data is removed; without storage everything simply does nothing.
 * `claim(account)` keeps all of that, and what else here belongs to a person, from the next person on this browser. */
(function (root, factory) {
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.TutorChat = api;
})(this, function () {
  'use strict';

  var KEY = 'alcall.chat', VERSION = 1;
  // whose the data below is. The server names the account (GET /api/conversation); without a name it is the owner's,
  // who was the only account when browsers stored nothing about this
  var ACCOUNT_KEY = 'alcall.account', OWNER = 'owner';
  // what one person wrote or opened: the transcript, the open conversation, the end phrase they typed. The other
  // settings (voice, mode, downloads) describe the device
  var PRIVATE_KEYS = [KEY, 'alcall.conv', 'alcall.phrase', 'stttest.results', 'stttest.busy', 'stttest.mic'];
  var PRIVATE_DATABASE = 'ai-tutor-stttest';        // the recordings of /stt-test (stt-test.js)
  var MAX_ENTRIES = 200, MAX_CHARS = 100000, MAX_TEXT = 8000, MAX_LABEL = 120, MAX_ID = 64;
  var KINDS = { me: 1, al: 1, gap: 1 };       // the learner, the tutor, "the tutor does not remember what is above"

  function str(v, max) { return typeof v === 'string' ? v.slice(0, max) : ''; }

  /* the newest entries that fit */
  function bound(entries, maxEntries) {
    var out = [], chars = 0;
    for (var i = entries.length - 1; i >= 0 && out.length < maxEntries; i--) {
      var e = { k: entries[i].k, t: str(entries[i].t, MAX_TEXT), w: str(entries[i].w, MAX_LABEL) };
      chars += e.t.length + e.w.length;
      if (chars > MAX_CHARS) break;
      out.unshift(e);
    }
    while (out.length && out[0].k === 'gap') out.shift();       // nothing above it any more
    return out;
  }

  /* -> a clean copy of a stored record, or null when it is not one */
  function parse(raw) {
    var d;
    try { d = JSON.parse(raw); } catch (e) { return null; }
    if (!d || typeof d !== 'object' || d.v !== VERSION || !d.id || !Array.isArray(d.entries)) return null;
    var ok = d.entries.every(function (e) { return !!e && KINDS.hasOwnProperty(e.k) && typeof e.t === 'string'; });
    if (!ok) return null;
    return { v: VERSION, id: str(d.id, MAX_ID), user: str(d.user, MAX_ID), server: str(d.server, MAX_ID),
             entries: bound(d.entries, MAX_ENTRIES) };
  }

  /* `storage()` returns localStorage; it may throw (blocked) just like every call on it */
  function createStore(storage) {
    function clear() { try { storage().removeItem(KEY); } catch (e) { /* no storage */ } }
    return {
      load: function () {
        var raw;
        try { raw = storage().getItem(KEY); } catch (e) { return null; }
        if (raw === null || raw === undefined) return null;
        var record = parse(raw);
        if (!record) clear();
        return record;
      },
      save: function (record) {
        var limit = MAX_ENTRIES;
        for (var attempt = 0; attempt < 3; attempt++) {
          try {
            storage().setItem(KEY, JSON.stringify({ v: VERSION, id: record.id, user: record.user, server: record.server,
                                                    entries: bound(record.entries, limit) }));
            return true;
          } catch (e) { limit = Math.floor(Math.min(limit, record.entries.length) / 2); }       // full: keep less
        }
        clear();                          // rather no transcript than an outdated one
        return false;
      },
      clear: clear,
      /* -> true when something of another account was here and has been removed */
      claim: function (account) {
        if (typeof account !== 'string' || !account) return false;        // a server without accounts
        try {
          var s = storage(), was = s.getItem(ACCOUNT_KEY) || OWNER, removed = false;
          if (was !== account) {
            PRIVATE_KEYS.forEach(function (k) {
              if (s.getItem(k) !== null) { s.removeItem(k); removed = true; }
            });
            if (typeof indexedDB !== 'undefined') indexedDB.deleteDatabase(PRIVATE_DATABASE);
          }
          s.setItem(ACCOUNT_KEY, account);
          return removed;
        } catch (e) { return false; }
      }
    };
  }

  return { KEY: KEY, ACCOUNT_KEY: ACCOUNT_KEY, VERSION: VERSION, MAX_ENTRIES: MAX_ENTRIES, MAX_CHARS: MAX_CHARS, MAX_TEXT: MAX_TEXT,
           createStore: createStore };
});
