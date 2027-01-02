/* Saved conversations (docs/adr/0006): the list, the question whether to save, and the "not saved" line. Loaded by
 * app.js only when the server says it has a database, so none of this exists with any other server.
 * The server is the record; what app.js keeps on the device is a copy. All text is set as text, never as HTML. */
(function () {
  'use strict';

  var CONV_KEY = 'alcall.conv';           // what this device has open: a conversation id, or 'new'
  var FIRST_POLL_MS = 2500, POLL_MS = 6000;

  function node(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function button(cls, text, onclick) {
    var b = node('button', cls, text);
    b.type = 'button'; b.onclick = onclick;
    return b;
  }

  window.TutorShelf = { create: function (app) {
    var store = null, memoryOk = true, waiting = false, poll = null, gen = 0;

    function remember(v) { try { window.localStorage.setItem(CONV_KEY, v); } catch (e) { /* no storage */ } }
    function remembered() { try { return window.localStorage.getItem(CONV_KEY) || ''; } catch (e) { return ''; } }

    // -- requests: -> {status, data}; status 0 = the server itself did not answer
    function call(url, body) {
      var opts = { credentials: 'same-origin', cache: 'no-store' };
      if (body) { opts.method = 'POST'; opts.body = JSON.stringify(body); opts.headers = { 'Content-Type': 'application/json' }; }
      return fetch(url, opts).then(function (r) {
        if (r.status === 401) { close(); app.signedOut(); }
        return r.json().catch(function () { return {}; }).then(function (d) {
          if (d.store) apply(d.store);
          return { status: r.status, data: d };
        });
      }, function () { return { status: 0, data: {} }; });
    }
    function problem(res) { return res.data.error || (res.status ? 'Server said ' + res.status : 'No connection to the server.'); }

    // -- the page's elements
    var open = button('chats', 'Chats', function () { showList(); });
    var bar = document.querySelector('.bar-row');
    bar.insertBefore(open, document.getElementById('timer'));
    var line = node('div', 'storenote');
    line.hidden = true; line.setAttribute('role', 'status');
    var stage = document.querySelector('.stage');
    stage.insertBefore(line, document.getElementById('notice'));

    var cover = node('div', 'shelf'), sheet = node('div', 'sheet');
    cover.hidden = true; cover.setAttribute('role', 'dialog'); cover.setAttribute('aria-modal', 'true');
    cover.appendChild(sheet); document.body.appendChild(cover);
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && !cover.hidden) close(); });
    var view = '';                        // '' closed, 'list', 'ask'

    function close() { view = ''; cover.hidden = true; sheet.textContent = ''; }
    function frame(name, title, withClose) {
      view = name; sheet.textContent = ''; cover.hidden = false; cover.setAttribute('aria-label', title);
      var head = node('div', 'head');
      head.appendChild(node('h2', '', title));
      if (withClose) head.appendChild(button('link close', 'Close', close));
      sheet.appendChild(head);
    }
    function notesLine() {
      var names = (store && store.notes) || [];
      return names.length
        ? 'Your notes (' + names.join(', ') + ') are kept there too and are sent to the model provider (Anthropic) with every reply.'
        : 'Notes you import are kept there too and are sent to the model provider (Anthropic) with every reply.';
    }

    // -- "save my conversations?"
    function ask() {
      frame('ask', 'Save your conversations?', false);
      sheet.appendChild(node('p', '', 'They would be stored in your tutor’s database on your server, including the one ' +
        'open now, so that you can continue them on any device where you sign in.'));
      sheet.appendChild(node('p', '', 'You can delete them at any time. Database backups expire after 60 days, so a ' +
        'deleted conversation is completely gone by then.'));
      sheet.appendChild(node('p', '', notesLine()));
      sheet.appendChild(node('p', 'dim', 'Not now: nothing changes. Only the current conversation is kept, until you ' +
        'start a new one or sign out.'));
      var error = node('p', 'error'), row = node('div', 'controls');
      var yes = button('btn call', 'Accept', function () { answer(true, error, [yes, no]); });
      var no = button('btn mute', 'Not now', function () { answer(false, error, [yes, no]); });
      row.appendChild(yes); row.appendChild(no);
      sheet.appendChild(error); sheet.appendChild(row);
    }
    function answer(on, error, buttons) {
      buttons.forEach(function (b) { b.disabled = true; });
      error.textContent = '';
      call('/api/saving', { on: on }).then(function (res) {
        if (res.status !== 200) {
          buttons.forEach(function (b) { b.disabled = false; });
          error.textContent = problem(res);
          if (!on) close();                             // "not now" never has to wait for the database
          return;
        }
        close();
        if (!on) return;
        app.stopTurn(); app.saving(true);
        var id = res.data.conversation;
        if (id) { remember(id); load(id); app.note('Saving is on. Your conversations are under “Chats”.'); }
        else { remember('new'); app.empty('Saving is on. Your conversations are under “Chats”.'); }
      });
    }

    // -- one conversation
    function load(id, quiet) {
      var mine = ++gen, turn = app.turn();
      return call('/api/conversations/' + encodeURIComponent(id)).then(function (res) {
        if (mine !== gen || (quiet && (turn !== app.turn() || app.busy()))) return res;    // overtaken by a turn
        if (res.status === 200) { app.show(res.data.id, res.data.messages); remember(res.data.id); }
        else if (res.status === 404) { remember('new'); app.empty('That conversation was deleted.'); }
        return res;                                     // (503: the copy on this device stays on screen)
      });
    }
    function latest() {
      var turn = app.turn();
      call('/api/conversations').then(function (res) {
        var rows = res.data.conversations;
        if (res.status === 200 && rows.length && turn === app.turn() && !app.busy() && !app.current()) load(rows[0].id, true);
      });
    }

    // -- the list
    function when(seconds) {
      if (!seconds) return '';
      var d = new Date(seconds * 1000), today = new Date().toDateString() === d.toDateString();
      return today ? d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })
                   : d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
    }
    function showList(message) {
      var saving = !!store && store.saving;
      frame('list', 'Conversations', true);
      var error = node('p', 'error', message || '');
      if (saving) {
        sheet.appendChild(button('btn send', 'New conversation', function () { close(); app.newConversation(); }));
      } else {
        sheet.appendChild(node('p', '', 'Saving is off: only the current conversation is kept, until you start a new ' +
          'one or sign out.'));
        sheet.appendChild(button('btn send', 'Save my conversations…', ask));
      }
      sheet.appendChild(error);
      var list = node('ul', 'convs'), status = node('p', 'dim', 'Loading…');
      sheet.appendChild(status); sheet.appendChild(list);
      var foot = node('div', 'foot');
      sheet.appendChild(foot);
      call('/api/conversations').then(function (res) {
        if (view !== 'list' || !list.isConnected) return;
        if (res.status !== 200) { status.textContent = problem(res); return finish(false); }
        var rows = res.data.conversations;
        status.textContent = rows.length ? '' : 'No saved conversations yet.';
        rows.forEach(function (c) { list.appendChild(item(c, saving, error)); });
        finish(rows.length > 0);
      });
      function finish(any) {
        if (any) foot.appendChild(button('link', 'Delete all saved conversations', function () { removeAll(error); }));
        if (saving) foot.appendChild(button('link', 'Stop saving conversations', function () { stopSaving(error); }));
        foot.appendChild(node('p', 'dim', notesLine()));
      }
    }
    function item(c, saving, error) {
      var li = node('li'), title = c.title || 'Short conversation';
      var pick = button('conv' + (saving && c.id === app.current() ? ' on' : ''), null, function () { choose(c.id, error); });
      pick.appendChild(node('span', 'title', title));
      pick.appendChild(node('small', '', [when(c.updated), c.messages + (c.messages === 1 ? ' message' : ' messages'),
        c.pending ? 'not saved yet' : ''].filter(Boolean).join(' · ')));
      pick.disabled = !saving;
      var del = button('del', 'Delete', function () { remove(c.id, title, error); });
      del.setAttribute('aria-label', 'Delete “' + title + '”');
      li.appendChild(pick); li.appendChild(del);
      return li;
    }
    function choose(id, error) {
      app.stopTurn();
      load(id).then(function (res) {
        if (res.status === 200) close();
        else if (res.status === 404) showList('That conversation was deleted.');
        else error.textContent = problem(res);
      });
    }
    function remove(id, title, error) {
      if (!window.confirm('Delete “' + title + '”?\n\nIt is removed from the database now; backups expire after 60 days.')) return;
      if (id === app.current()) app.stopTurn();
      call('/api/conversations/delete', { id: id }).then(function (res) {
        if (res.status !== 200) { error.textContent = problem(res); return; }
        if (id === app.current()) { remember('new'); app.empty('Conversation deleted.'); }
        if (view === 'list') showList();
      });
    }
    function removeAll(error) {
      if (!window.confirm('Delete ALL saved conversations?\n\nThey are removed from the database now; backups expire after 60 days.')) return;
      app.stopTurn();
      call('/api/conversations/delete-all', { all: true }).then(function (res) {
        if (res.status !== 200) { error.textContent = problem(res); return; }
        remember('new'); app.empty('All saved conversations are deleted.');
        if (view === 'list') showList();
      });
    }
    function stopSaving(error) {
      if (!window.confirm('Stop saving conversations?\n\nThe saved ones stay until you delete them.')) return;
      app.stopTurn();
      call('/api/saving', { on: false }).then(function (res) {
        if (res.status !== 200) { error.textContent = problem(res); return; }
        app.saving(false); app.empty('Saving is off. A new, temporary conversation starts.');
        if (view === 'list') showList();
      });
    }

    // -- what is (not) saved. `fromPoll`: a write still waiting then is worth saying; right after a reply it is normal
    function apply(s, fromPoll) {
      store = s;
      if (fromPoll) waiting = s.pending > 0;
      else if (!s.pending) waiting = false;
      var text = [];
      if (s.reachable === false) {
        text.push(s.saving
          ? 'Not saved: the database can’t be reached. You can keep talking; messages wait on the computer and are saved when it is back.'
          : 'The database can’t be reached: saved conversations are not available right now.');
      } else if (waiting) text.push('Some messages are not saved yet.');
      if (s.refused) text.push('Some messages could not be saved (the database refused them); they are kept in a file on the computer.');
      if (!memoryOk) text.push('Earlier messages of this conversation can’t be loaded right now, so ' + app.tutor + ' does not see them.');
      line.textContent = text.join(' ');
      line.hidden = !text.length;
      if (s.reachable === false || s.pending) watch(FIRST_POLL_MS);
    }
    function watch(ms) {
      if (poll) return;
      poll = setTimeout(function () {
        poll = null;
        fetch('/api/store', { credentials: 'same-origin', cache: 'no-store' }).then(function (r) {
          return r.ok ? r.json() : null;
        }).then(function (s) {
          if (!s) return;
          apply(s, true);
          if (s.ask && !app.inCall() && !view) ask();
          if (s.reachable === false || s.pending) { clearTimeout(poll); poll = null; watch(POLL_MS); }
        }).catch(function () { watch(POLL_MS); });
      }, ms);
    }

    return {
      // at the start and whenever the page comes back
      sync: function (s) {
        apply(s);
        app.saving(s.saving);
        if (s.ask && !app.inCall() && !view) ask();
        else if (!s.ask && view === 'ask' && s.reachable !== false && s.saving) close();   // answered elsewhere
        if (!s.saving || app.busy()) return;
        // a temporary conversation on screen: saving was just turned on elsewhere, what this device remembers is older
        var want = remembered(), here = app.current(), temporary = app.temporary();
        if (want === 'new' && !here && !temporary) return;
        var id = temporary ? '' : want && want !== 'new' ? want : here;
        if (id) load(id, true); else latest();
      },
      turn: function (s, ok) { if (ok !== undefined) memoryOk = ok; apply(s); },
      // what the next turn says it continues ('' = the server decides: the latest one)
      header: function () { return app.current() || (remembered() === 'new' || app.temporary() ? 'new' : ''); },
      opened: function (id) { remember(id); memoryOk = true; },
      started: function () { gen++; remember('new'); memoryOk = true; if (store) apply(store); },
      // nothing of the signed-out person stays in view, and a conversation still on its way is not shown
      signedOut: function () {
        gen++; close(); clearTimeout(poll); poll = null; store = null; waiting = false; memoryOk = true;
        line.textContent = ''; line.hidden = true;
      }
    };
  } };
})();
