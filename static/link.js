// The panel that links this computer to an account, on /link and in the
// setup's account step (templates/_link_panel.html). It polls /link/status and
// shows the view for what telemetry reports. RetinaLink.start() and .stop()
// bracket the time the panel is on screen.
// See docs/features/desktop-mode.md#linking-to-an-account
window.RetinaLink = (function() {
    var POLL_MS = 2000;
    var GIVE_UP_MS = 6000;          // one request
    var ANSWER_MS = 30000;          // telemetry taking up an ask
    var FAILURES_SHOWN = 3;
    var LONGEST_CODE_MINUTES = 15;  // what the server gives a code

    var panel = document.getElementById('linkPanel');
    var title = document.getElementById('linkTitle');
    var live = document.getElementById('linkLive');
    var copyBtn = document.getElementById('linkCopy');

    var status = JSON.parse(panel.getAttribute('data-status'));
    var started = false, timer = null, polling = false, failures = 0;
    var onSessionExpired = null;
    // The press telemetry has not answered yet: {at, before, since}. `at` is
    // null until the node has written it down.
    var ask = null;
    var error = null;               // {text, reload, shown}
    var shown = null, offlineShown = false, unreachableShown = false;

    // ── Which view ───────────────────────────────────────────────

    // Must match src/link_view.py.
    function viewOf(s) {
        if (s.telemetry !== 'running') return 'not_running';
        var link = s.link || {};
        if (link.state === 'unavailable') return link.reason === 'no_machine_id' ? 'no_machine_id' : 'server_off';
        if (link.state === 'refused') return link.reason === 'desktop_limit' ? 'desktop_limit' : 'config';
        var known = ['unlinked', 'starting', 'waiting', 'approved', 'linked', 'denied',
                     'expired', 'link_again', 'other_computer'];
        return known.indexOf(link.state) === -1 ? 'checking' : link.state;
    }

    function askedAt() { return (status.link || {}).asked_at || null; }

    // Until telemetry names this ask, what it reports is about an earlier one.
    // A later ask, from another tab, replaced ours, so its answer counts too.
    function answered() {
        var at = askedAt();
        return !!(ask.at && at && (at === ask.at || (at > ask.at && at !== ask.before)));
    }

    function currentView() {
        if (ask && answered()) ask = null;
        var reported = viewOf(status);
        if (!ask) return reported;
        if (Date.now() - ask.since < ANSWER_MS) return 'starting';
        return reported === 'not_running' ? reported : 'no_answer';
    }

    // ── Drawing it ───────────────────────────────────────────────

    function viewEl(name) { return panel.querySelector('[data-view="' + name + '"]'); }

    function fill(field, text) {
        var el = panel.querySelector('[data-field="' + field + '"]');
        if (el.textContent !== text) el.textContent = text;
    }

    // Telemetry's sentence where the view has a place for one, else the page's own.
    function fillDetail(view) {
        var field = view.querySelector('[data-field="detail"]');
        if (!field) return;
        var text = status.detail || field.getAttribute('data-without');
        if (field.textContent !== text) field.textContent = text;
        view.querySelectorAll('[data-with-detail]').forEach(function(el) { el.hidden = !status.detail; });
        view.querySelectorAll('[data-without-detail]').forEach(function(el) { el.hidden = !!status.detail; });
    }

    // A hint only: telemetry's state decides when a code is over.
    function timeLeft(expiresAt) {
        var minutes = Math.floor((Date.parse(expiresAt) - Date.now()) / 60000);
        if (isNaN(minutes)) return '';
        if (minutes < 1) return 'The code is about to run out.';
        minutes = Math.min(minutes, LONGEST_CODE_MINUTES);
        return 'The code is good for ' + minutes + ' more minute' + (minutes === 1 ? '.' : 's.');
    }

    function fillWaiting(link) {
        var address = link.verification_uri || '';
        var open = document.getElementById('linkOpen');
        fill('user_code', link.user_code || '');
        fill('address', address.replace(/^https:\/\//, ''));
        fill('time_left', timeLeft(link.expires_at));
        document.getElementById('linkElsewhere').hidden = !address;
        open.hidden = !(link.verification_uri_complete || address);
        if (!open.hidden) open.setAttribute('href', link.verification_uri_complete || address);
    }

    // The code is spelled out: a screen reader would try to say it as a word.
    function inWords(view, link) {
        if (view === 'waiting') {
            return title.textContent + '. The code is '
                + (link.user_code || '').replace('-', '').split('').join(' ') + '.';
        }
        return title.textContent + '. ' + viewEl(view).querySelector('[data-lead]').textContent;
    }

    function render() {
        var view = currentView();
        var link = status.link || {};
        // A new code while one is shown is news too.
        var now = view === 'waiting' ? view + link.user_code : view;
        var changed = now !== shown;
        var focused = panel.contains(document.activeElement) ? document.activeElement : null;
        var news = [];

        if (view === 'waiting') fillWaiting(link);
        fillDetail(viewEl(view));
        if (view === 'linked') {
            fill('node_id', status.node_id || '');
            panel.querySelector('.link-id').hidden = !status.node_id;
            // The setup's page has no such footer.
            var footerId = document.getElementById('footerNodeId');
            if (footerId && status.node_id) footerId.textContent = status.node_id;
            fill('account', status.account || '');
            panel.querySelector('.link-account').hidden = !status.account;
        }
        if (changed) {
            panel.querySelectorAll('[data-view]').forEach(function(el) {
                el.hidden = el.getAttribute('data-view') !== view;
            });
            panel.setAttribute('data-tone', viewEl(view).getAttribute('data-tone'));
            title.textContent = viewEl(view).getAttribute('data-title');
            // Not on the first drawing: the page itself is read then.
            if (shown !== null) news.push(inWords(view, link));
            shown = now;
        }

        // Said once, when it starts.
        var offline = view !== 'not_running' && link.offline === true;
        var offlineEl = document.getElementById('linkOffline');
        offlineEl.hidden = !offline;
        if (offline && !offlineShown) news.push(offlineEl.textContent);
        offlineShown = offline;

        var unreachable = failures >= FAILURES_SHOWN;
        var unreachableEl = document.getElementById('linkUnreachable');
        unreachableEl.hidden = !unreachable;
        if (unreachable && !unreachableShown) news.push(unreachableEl.textContent);
        unreachableShown = unreachable;

        // A failed press stays on screen until the state it left moves on.
        if (error && error.shown && error.shown !== now) error = null;
        var errorEl = document.getElementById('linkError');
        errorEl.hidden = !error;
        if (error && !error.shown) {
            error.shown = now;
            errorEl.querySelector('span').textContent = error.text;
            errorEl.querySelector('a').hidden = !error.reload;
            news = [error.text];
        }

        if (news.length) live.textContent = news.join(' ');
        if (focused && !focused.getClientRects().length) title.focus();
        drawStep(view);
    }

    // The setup's step around the panel: its footer button and what "later" means.
    function drawStep(view) {
        var next = document.getElementById('linkNextBtn');
        if (!next) return;
        var done = view === 'approved' || view === 'linked';
        if (done === next.classList.contains('primary')) return;
        next.textContent = done ? 'Continue' : 'Do it later';
        next.className = 'ds-btn ' + (done ? 'primary' : 'ghost');
        document.getElementById('linkLater').hidden = done;
    }

    // ── Talking to the node ──────────────────────────────────────

    // Resolves to {status, body}; rejects when nothing readable came in time.
    function call(url, options) {
        var controller = new AbortController();
        var giveUp = setTimeout(function() { controller.abort(); }, GIVE_UP_MS);
        options = options || {};
        options.signal = controller.signal;
        return fetch(url, options).then(function(r) {
            return r.json().then(function(body) { return { status: r.status, body: body || {} }; });
        }).then(function(answer) {
            clearTimeout(giveUp);
            return answer;
        }, function(err) {
            clearTimeout(giveUp);
            throw err;
        });
    }

    function active() { return started && !document.hidden; }

    function poll() {
        clearTimeout(timer);
        if (polling || !active()) return;
        polling = true;
        call('/link/status').then(function(answer) {
            if (answer.status !== 200 || !answer.body.telemetry) throw new Error('not a status');
            status = answer.body;
            failures = 0;
        }).catch(function() {
            failures += 1;
        }).then(function() {
            polling = false;
            if (started) render();
            if (active()) timer = setTimeout(poll, POLL_MS);
        });
    }

    function press() {
        var mine = ask = { at: null, before: askedAt(), since: Date.now() };
        error = null;
        render();

        function failed(text, reload) {
            if (ask !== mine) return;
            ask = null;
            error = { text: text, reload: !!reload, shown: null };
            render();
            poll();
        }

        call('/link/request', {
            method: 'POST',
            headers: {
                'Accept': 'application/json',
                'X-CSRFToken': document.querySelector('meta[name="csrf-token"]').content
            }
        }).then(function(answer) {
            if (answer.status === 202) {
                mine.at = answer.body.requested_at;
                poll();
            } else if (answer.body.session_expired) {
                failed('This page was open for too long.', true);
                if (onSessionExpired) onSessionExpired();
            } else {
                failed(answer.body.error || 'That did not work. Try again.');
            }
        }, function() {
            failed('This page could not reach the node on this computer. Try again.');
        });
    }

    // ── Copying the code ─────────────────────────────────────────

    // Without the clipboard API: select the code and copy the selection. The
    // focus stays on the button.
    function copySelected() {
        var selection = window.getSelection();
        selection.selectAllChildren(panel.querySelector('[data-field="user_code"]'));
        var ok = false;
        try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
        if (ok) selection.removeAllRanges();
        return ok;
    }

    var copiedTimer = null;
    function sayCopied(ok) {
        clearTimeout(copiedTimer);
        copyBtn.textContent = ok ? 'Copied' : 'Selected';
        live.textContent = ok ? 'The code is copied.' : 'The code is selected. Copy it with the keyboard.';
        copiedTimer = setTimeout(function() {
            copyBtn.textContent = 'Copy';
            live.textContent = '';
        }, 2500);
    }

    copyBtn.addEventListener('click', function() {
        var code = panel.querySelector('[data-field="user_code"]').textContent;
        if (!navigator.clipboard) { sayCopied(copySelected()); return; }
        navigator.clipboard.writeText(code).then(
            function() { sayCopied(true); },
            function() { sayCopied(copySelected()); });
    });

    panel.querySelectorAll('[data-link-ask]').forEach(function(btn) {
        btn.addEventListener('click', press);
    });

    document.addEventListener('visibilitychange', function() {
        if (document.hidden) clearTimeout(timer);
        else poll();
    });

    return {
        // expired: what to do when the session is gone, for a page that has
        // its own way to say so.
        start: function(expired) {
            onSessionExpired = expired || null;
            started = true;
            render();
            poll();
        },
        // Leaving the setup's step. Its last step says where linking stands.
        stop: function() {
            started = false;
            clearTimeout(timer);
            var note = document.getElementById('completeClaimNote');
            var view = currentView();
            note.textContent = view === 'approved'
                ? 'You confirmed this computer. It gets its node ID in a moment.'
                : 'This computer isn’t linked to an account yet. The home page offers it whenever you are ready.';
            note.style.display = view === 'linked' ? 'none' : '';
        }
    };
})();
