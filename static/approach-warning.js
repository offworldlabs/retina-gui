// The approach warning: small boxes, top right of every page, for tracks
// closing on the node. Developer mode only (base.html loads this then).
// The server decides what is approaching; this draws it and counts down
// between polls. See docs/features/approach-warning.md
(function () {
    var POLL_MS = 1000;
    var OFF_KEY = 'approachWarning.off';          // per browser, set on the Developer tab
    var DISMISSED_KEY = 'approachWarning.dismissed'; // per tab session
    var SIZE_KEY = 'approachWarning.size';           // per tab session: cards the viewer minimized or opened
    var CARDS_KEY = 'approachWarning.cards';         // per tab session: the cards on screen, to carry over a page change
    var CARRY_MS = 8000;                             // cards saved longer ago than this are not carried over
    var stack = null, pill = null, pillText = null, pillCount = null, shown = {}, timer = null;

    function store(s, key, fallback) { try { var v = s.getItem(key); return v === null ? fallback : v; } catch (e) { return fallback; } }
    function off() { return store(localStorage, OFF_KEY, '') === '1'; }
    function dismissed() { try { return JSON.parse(store(sessionStorage, DISMISSED_KEY, '[]')); } catch (e) { return []; } }
    function dismiss(id) {
        var d = dismissed(); d.push(id);
        try { sessionStorage.setItem(DISMISSED_KEY, JSON.stringify(d.slice(-200))); } catch (e) { /* not remembered */ }
    }
    // A card the viewer minimized ('min') or opened again ('max') keeps that through page
    // changes. A card with neither is sized by layout(). See the doc's Minimized cards.
    function sizes() { try { return JSON.parse(store(sessionStorage, SIZE_KEY, '{}')) || {}; } catch (e) { return {}; } }
    function setSize(id, size) {
        var all = sizes(), keys; all[id] = size; keys = Object.keys(all);
        keys.slice(0, Math.max(0, keys.length - 200)).forEach(function (k) { delete all[k]; });
        try { sessionStorage.setItem(SIZE_KEY, JSON.stringify(all)); } catch (e) { /* not remembered */ }
    }
    // Feet and miles unless the Units toggle has been set to metric.
    function metric() { return store(localStorage, 'display.units', '') === 'metric'; }
    function dist(m) {
        if (metric()) return m < 1000 ? Math.round(m / 10) * 10 + ' m' : (m / 1000).toFixed(1) + ' km';
        var ft = m * 3.28084;
        return ft < 3000 ? Math.round(ft / 50) * 50 + ' ft' : (m / 1609.344).toFixed(1) + ' mi';
    }
    function clock(s) { s = Math.max(0, Math.round(s)); return Math.floor(s / 60) + ':' + ('0' + s % 60).slice(-2); }
    function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; }

    // A card's stages. See docs/features/approach-warning.md#stages
    var HERE_HOLD_MS = 10000;    // "near" lasts at least this long after the closest point (ETA 0:00)
    var LEAVING_MS = 30000;      // then it is watched leaving for this long
    var LOST_AFTER_MS = 2500;    // unreported this long: the track is marked lost
    var LOST_GRACE_MS = 3000;    // a lost track's card goes this long after its ETA runs out
    var LOST_FAR_S = 30;         // lost with more ETA than this left: it is not waited for
    var LOST_FAR_MS = 10000;     // such a card goes after this long with no track
    var LOST_LEAVING_MS = 5000;  // a lost track that was near or leaving goes after this long
    var MAX_APPROACHING = 3;     // approaching cards on screen at once; closing one lets the next in

    function build(w) {
        var box = el('div', 'aw'); box.dataset.id = w.id;
        var x = el('button', 'aw-x', '\u00d7'); x.type = 'button'; x.setAttribute('aria-label', 'Close this warning');
        x.addEventListener('click', function () { dismiss(w.id); remove(w.id); layout(); });
        var m = el('button', 'aw-m'); m.type = 'button';
        m.addEventListener('click', function () {
            var s = shown[w.id]; if (!s) return;
            s.size = s.box.classList.contains('aw-min') ? 'max' : 'min'; setSize(w.id, s.size); layout();
        });
        // The one-line form: label, distance and which way, and the time counting down.
        var mini = el('div', 'aw-mini'); var mk = el('b'); var md = el('span', 'aw-mini-d'); var mt = el('span', 'aw-t');
        mini.append(mk, md, mt);
        var l1 = el('div', 'aw-l1'); var title = el('span'); var kind = el('b'); l1.append(title, kind);
        var lost = el('div', 'aw-lost-tag', 'Track lost'); lost.hidden = true;
        var l2 = el('div', 'aw-l2');
        var l3 = el('div', 'aw-l3'); var label = el('span'); var t = el('span', 'aw-t'); l3.append(label, t);
        // The distance bar: the distance, a line that long, and a head saying which way it is going.
        var bar = el('div', 'aw-dist'); var far = el('span', 'aw-far'); var track = el('span', 'aw-track');
        var warn = el('span', 'aw-warn', '\u26a0'); warn.hidden = true;
        var line = el('i'); var head = el('span', 'aw-head'); track.append(line, head); bar.append(far, warn, track);
        box.append(x, m, mini, l1, lost, l2, l3, bar);
        stack.appendChild(box);
        return { box: box, title: title, kind: kind, lost: lost, l2: l2, label: label, t: t, far: far, warn: warn, line: line, head: head,
                 m: m, mk: mk, md: md, mt: mt, size: sizes()[w.id] || null,
                 stage: 'approaching', since: Date.now(), seen: Date.now(), longest: 0, nearest: Infinity };
    }
    function remove(id) { if (shown[id]) { shown[id].box.remove(); delete shown[id]; } }
    function stage(s, name) { if (s.stage !== name) { s.stage = name; s.since = Date.now(); } }
    // How long ago the ETA ran out: negative while it is still counting.
    function pastClosest(s, now) { return now - (s.at + s.eta * 1000); }

    // Where the object is now: the last reported distance carried forward at its
    // last reported rate, so the card moves every second between reports.
    function distanceNow(s) {
        var dt = (Date.now() - s.dAt) / 1000;
        if (s.stage === 'leaving' && s.away) return s.d + s.away.rate_mps * dt;
        var floor = s.w.closest_m !== null ? s.w.closest_m : 0;
        return Math.max(floor, s.d - s.w.rate_mps * dt);
    }

    // One poll's news about one card. w is its approaching entry, away its
    // leaving entry; at most one is given, and neither when the node says nothing.
    function update(id, w, away) {
        var s = shown[id], now = Date.now();
        if (w) {
            // A guess does not go back from plane to drone as the target slows to turn;
            // an ADS-B confirmed label always replaces a guess.
            if (s.w && s.w.kind === 'Possible Plane' && w.kind === 'Possible Drone') w.kind = s.w.kind;
            // While near, the ETA only runs down: a slow turn at the closest point would
            // otherwise make it jump to minutes.
            var running = s.stage === 'near' ? s.eta - (now - s.at) / 1000 : Infinity;
            s.w = w; s.d = w.now_m; s.dAt = now; s.away = null;
            if (w.eta_s <= running) { s.eta = w.eta_s; s.at = now; }
            // Near holds while the object lingers: a slow turn at the closest point reads as a
            // long ETA. It is approaching again only once it has gone well out and come back.
            stage(s, w.here || (s.stage === 'near' && w.now_m < 2 * Math.max(s.nearest, 150)) ? 'near' : 'approaching');
        } else if (away) {
            s.away = away; s.d = away.now_m; s.dAt = now;
            // Turned away far out goes straight to leaving; from near, once it has been held.
            if (s.stage === 'approaching' || (s.stage === 'near' && pastClosest(s, now) >= HERE_HOLD_MS)) stage(s, 'leaving');
        }
        if (w || away) s.seen = now;
        s.isLost = now - s.seen > LOST_AFTER_MS;
        if (s.isLost) {
            // Still counted down from the last report. It goes once it should have arrived
            // and has not been seen, or soon after if it was already near or leaving.
            var left = s.eta - (now - s.at) / 1000;
            // Lost far out, it is not worth holding a card for minutes: it goes after a few seconds.
            var farOut = s.eta - (s.seen - s.at) / 1000 > LOST_FAR_S;
            if (s.stage !== 'approaching' ? now - s.seen > LOST_LEAVING_MS
                    : farOut ? now - s.seen > LOST_FAR_MS : left * 1000 < -LOST_GRACE_MS) return remove(id);
        }
        if (s.stage === 'near' && !w && !away && !s.isLost && pastClosest(s, now) >= HERE_HOLD_MS) stage(s, 'leaving');
        if (s.stage === 'leaving' && now - s.since >= LEAVING_MS) return remove(id);
        paint(s);
    }

    // "+" marks a least distance: all one node knows of a target with no ADS-B.
    function shownDist(s, m) { return dist(m) + (s.w.basis === 'range' && !(s.away && s.away.basis === 'position') ? '+' : ''); }

    function paint(s) {
        var w = s.w;
        // Green when ADS-B identifies it, orange when it does not, for the life of the card.
        s.box.className = 'aw aw-' + s.stage + (w.confirmed ? ' aw-identified' : ' aw-unidentified') + (s.isLost ? ' aw-lost' : '') +
            (s.box.classList.contains('aw-min') ? ' aw-min' : '');
        s.lost.hidden = !s.isLost;
        s.kind.textContent = w.kind;
        s.title.textContent = s.stage === 'approaching' ? 'Object Detected: ' : s.stage === 'near' ? 'Object Near: ' : 'Object Leaving: ';
        s.label.textContent = s.stage === 'approaching' ? 'ETA' : s.stage === 'near' ? 'Now' : 'Clears in';
        // The line and its head always show: pointing in while it closes, out once it is
        // moving away. Near adds the warning sign beside the distance.
        s.warn.hidden = s.stage !== 'near';
        s.head.textContent = s.stage === 'leaving' || (s.stage === 'near' && s.away) ? '\u25b6' : '\u25c0';
        tick(s);
    }
    function tick(s) {
        // The shown distance eases toward the estimate instead of jumping to it, so a
        // correction from a new report is taken up over about half a second.
        var now = Date.now(), target = distanceNow(s);
        s.dShown = s.dShown === undefined ? target : s.dShown + (target - s.dShown) * 0.2;
        var d = s.dShown;
        s.longest = Math.max(s.longest, d); s.nearest = Math.min(s.nearest, d);
        if (s.stage === 'approaching') {
            s.l2.textContent = s.w.closest_m !== null ? 'Closest approach: ' + dist(s.w.closest_m) : 'Closest approach: not known';
            s.t.textContent = clock(s.eta - (now - s.at) / 1000);
        } else if (s.stage === 'near') {
            s.l2.textContent = 'Passing at: ' + shownDist(s, s.w.closest_m !== null ? s.w.closest_m : s.nearest);
            // The ETA keeps counting through Near, down to 0:00, and then reads Now.
            var left = s.eta - (now - s.at) / 1000;
            s.label.textContent = left >= 0.5 ? 'ETA' : 'Now';
            s.t.textContent = clock(left);
        } else {
            s.l2.textContent = 'Currently at: ' + shownDist(s, d);
            s.t.textContent = clock(Math.max(0, LEAVING_MS - (now - s.since)) / 1000);
        }
        s.far.textContent = shownDist(s, d);
        s.mk.textContent = (s.stage === 'near' ? '\u26a0 ' : '') + s.w.kind.replace(', ADS-B Confirmed', ' (ADS-B)') + (s.isLost ? ' (lost)' : '');
        s.md.textContent = shownDist(s, d) + ' ' + s.head.textContent;
        s.mt.textContent = s.stage === 'near' && s.label.textContent === 'Now' ? 'Now' : s.t.textContent;
        s.line.style.width = Math.max(3, Math.min(100, 100 * d / s.longest)) + '%';
    }

    // A card past its approach is not in the route's list any more, so a new page could not
    // rebuild it. The cards on screen are saved after every poll and picked up again by the
    // next page, if it loads within a few seconds. See the doc's Stages.
    var KEEP = ['w', 'stage', 'since', 'seen', 'eta', 'at', 'd', 'dAt', 'away', 'longest', 'nearest'];
    function saveCards() {
        var out = { at: Date.now(), cards: {} };
        Object.keys(shown).forEach(function (id) { var c = {}; KEEP.forEach(function (k) { c[k] = shown[id][k]; }); out.cards[id] = c; });
        try { sessionStorage.setItem(CARDS_KEY, JSON.stringify(out)); } catch (e) { /* not carried over */ }
    }
    function restoreCards() {
        var saved; try { saved = JSON.parse(store(sessionStorage, CARDS_KEY, 'null')); } catch (e) { saved = null; }
        if (!saved || !saved.cards || Date.now() - saved.at > CARRY_MS || off()) return;
        var gone = dismissed();
        Object.keys(saved.cards).forEach(function (id) {
            var c = saved.cards[id]; if (!c.w || gone.indexOf(id) >= 0) return;
            var s = shown[id] = build(c.w); KEEP.forEach(function (k) { if (c[k] !== undefined && c[k] !== null) s[k] = c[k]; });
            if (s.nearest === undefined || s.nearest === null) s.nearest = Infinity;
            paint(s);
        });
        layout();
    }

    // The Warning Mode pill in the top bar, which stays in view on every page: proof
    // that the warning is on and being fed. Nothing is shown when it is switched off.
    // See docs/features/approach-warning.md#the-pill
    function buildPill() {
        pill = el('a', 'wm-pill'); pill.href = '/developer#approach'; pill.hidden = true;
        pill.title = 'Warning Mode is on in this browser. Its settings are on the Developer tab.';
        pillText = el('span', '', 'Warning Mode'); pillCount = el('b'); pillCount.hidden = true;
        pill.append(el('i'), pillText, pillCount);
        var spacer = document.querySelector('nav.nav .nav-spacer');
        if (spacer) spacer.after(pill); else { pill.classList.add('wm-floating'); document.body.appendChild(pill); }
    }
    function paintPill(fed) {
        if (!pill) return;
        pill.hidden = off();
        pill.classList.toggle('wm-unfed', !fed);
        pillText.textContent = fed ? 'Warning Mode' : 'Warning Mode: no tracker';
        var n = Object.keys(shown).length;
        pillCount.hidden = !fed || n === 0; pillCount.textContent = n;
    }

    // Minimized cards: the viewer's own choice first, then, if the stack would run off the
    // bottom of the window, the cards nobody has opened are minimized from the bottom up
    // (leaving first, then the furthest approaching) until it fits.
    function layout() {
        if (!stack) return;
        var ids = Array.prototype.map.call(stack.children, function (b) { return b.dataset.id; }).filter(function (id) { return shown[id]; });
        ids.forEach(function (id) { setMin(shown[id], shown[id].size === 'min'); });
        stack.classList.remove('aw-scroll');
        var limit = window.innerHeight - 12;
        for (var i = ids.length - 1; i >= 0 && stack.getBoundingClientRect().bottom > limit; i--) {
            if (shown[ids[i]].size !== 'max') setMin(shown[ids[i]], true);
        }
        // Still too tall (many cards opened by hand, or a very short window): the stack scrolls.
        stack.classList.toggle('aw-scroll', stack.getBoundingClientRect().bottom > limit);
    }
    function setMin(s, on) {
        if (s.box.classList.contains('aw-min') === on && s.m.textContent) return;
        s.box.classList.toggle('aw-min', on);
        s.m.textContent = on ? '+' : '\u2212';
        s.m.setAttribute('aria-label', on ? 'Show this warning in full' : 'Minimize this warning to one line');
        s.m.title = on ? 'Show in full' : 'Minimize to one line';
    }

    function poll() {
        if (off()) { Object.keys(shown).forEach(remove); paintPill(true); return; }
        if (document.hidden) { Object.keys(shown).forEach(remove); return; }
        fetch('/tracker/approach.json', { cache: 'no-store' }).then(function (r) { return r.ok ? r.json() : null; }).then(function (body) {
            var gone = dismissed(), coming = {}, away = {};
            ((body && body.warnings) || []).forEach(function (w) { if (gone.indexOf(w.id) < 0) coming[w.id] = w; });
            ((body && body.leaving) || []).forEach(function (a) { away[a.id] = a; });
            // A card starts only from an approach; a track that was always leaving gets none.
            // The soonest few that have not been closed: the route sends them soonest first.
            var approaching = Object.keys(shown).filter(function (id) { return shown[id].stage === 'approaching'; }).length;
            ((body && body.warnings) || []).forEach(function (w) {
                if (!coming[w.id] || shown[w.id] || approaching >= MAX_APPROACHING) return;
                shown[w.id] = build(w); approaching++;
            });
            Object.keys(shown).forEach(function (id) { update(id, coming[id], coming[id] ? null : away[id]); });
            // Near first, then soonest, with cards past their approach after them.
            // Cards are moved only when the order really changes: re-inserting a card while
            // its button is being pressed swallows the click.
            var want = Object.keys(shown).sort(function (a, b) { return order(shown[a]) - order(shown[b]); });
            var have = Array.prototype.map.call(stack.children, function (b) { return b.dataset.id; });
            if (want.join('|') !== have.join('|')) want.forEach(function (id) { stack.appendChild(shown[id].box); });
            layout();
            saveCards();
            paintPill(!!(body && body.available));
        }).catch(function () { paintPill(false); /* the next poll tries again */ });
    }
    function order(s) { return s.stage === 'near' ? -1 : s.stage === 'leaving' ? 1e6 : s.eta; }

    document.addEventListener('DOMContentLoaded', function () {
        stack = el('div', 'aw-stack'); stack.setAttribute('aria-live', 'polite');
        document.body.appendChild(stack);
        buildPill();
        window.addEventListener('resize', layout);
        restoreCards();
        poll();
        timer = setInterval(poll, POLL_MS);
        setInterval(function () { Object.keys(shown).forEach(function (id) { tick(shown[id]); }); }, 100);
    });
    window.ApproachWarning = { OFF_KEY: OFF_KEY, poll: poll };
})();
