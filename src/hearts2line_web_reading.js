(() => {
    const quoteObserver = new ResizeObserver(records => {
        for (const { target: body } of records) {
            const quote = body.closest(".context-quote");
            if (!body.clientHeight || quote.classList.contains("is-open")) continue;
            quote.classList.add("is-clamped");
            const clipped = body.scrollHeight > body.clientHeight + 1;
            quote.classList.toggle("is-clamped", clipped);
            quote.querySelector(".quote-toggle").hidden = !clipped;
        }
    });
    for (const [index, body] of [...document.querySelectorAll(".context-quote .body-copy")].entries()) {
        const quote = body.closest(".context-quote");
        body.id = "quote-body-" + index;
        const button = document.createElement("button");
        button.type = "button";
        button.className = "quiet quote-toggle";
        button.hidden = true;
        button.textContent = "展开";
        button.setAttribute("aria-expanded", "false");
        button.setAttribute("aria-controls", body.id);
        button.addEventListener("click", () => {
            const opened = quote.classList.toggle("is-open");
            button.textContent = opened ? "收起" : "展开";
            button.setAttribute("aria-expanded", String(opened));
        });
        quote.append(button);
        quoteObserver.observe(body);
    }

    const timelineCards = [...document.querySelectorAll(".card")];
    const reduced = matchMedia("(prefers-reduced-motion: reduce)");
    const moving = new Map();

    function switchCards(groups, affected, hide) {
        for (const { thread, cards } of groups) {
            for (const card of cards) {
                if (affected.has(card)) card.hidden = hide;
            }
            thread.hidden = cards.every(card => card.hidden);
        }
    }

    function cardHeights(groups, affected) {
        const heights = new Map();
        for (const { thread, cards } of groups) {
            const changed = cards.filter(card => affected.has(card));
            if (!changed.length) continue;
            for (const card of changed) heights.set(card, card.getBoundingClientRect().height);
            if (cards.every(card => affected.has(card) || card.hidden)) {
                const root = thread.querySelector(".thread-root");
                if (root) heights.set(changed[0], heights.get(changed[0]) + root.getBoundingClientRect().height);
            }
        }
        return heights;
    }

    function expandedHeights(day, groups, affected) {
        const mirror = document.createElement("div");
        mirror.className = "fold-measure";
        mirror.inert = true;
        const copy = groups.map(({ thread }) => {
            const clone = thread.cloneNode(true);
            mirror.append(clone);
            const entries = [...clone.querySelectorAll(":scope > .card")];
            for (const node of clone.querySelectorAll("[id]")) node.removeAttribute("id");
            return { thread: clone, cards: entries };
        });
        const clones = new Map(groups.flatMap(({ cards }, group) =>
            cards.map((card, index) => [card, copy[group].cards[index]])));
        const changed = new Set([...affected].map(card => clones.get(card)));
        switchCards(copy, changed, false);
        day.append(mirror);
        try {
            const heights = cardHeights(copy, changed);
            return new Map([...affected].map(card => [card, heights.get(clones.get(card))]));
        } finally {
            mirror.remove();
        }
    }

    function fold(day, groups, ownCards, hide) {
        for (const animation of moving.values()) animation.cancel();
        moving.clear();

        const affected = new Set(ownCards);
        const startScroll = window.scrollY;
        const height = window.innerHeight;
        const positions = new Map();
        for (const card of timelineCards) {
            if (card.hidden) continue;
            const rect = card.getBoundingClientRect();
            positions.set(card, { top: rect.top + startScroll, bottom: rect.bottom + startScroll });
        }
        const anchor = timelineCards.find(card => {
            const rect = positions.get(card);
            return !affected.has(card) && rect && rect.top >= startScroll && rect.top < startScroll + height;
        });

        // Hidden entries have no box. Measure their expanded copies before changing
        // the live flow, so browser scroll clamping cannot change the reference point.
        const heights = anchor && (hide ? cardHeights(groups, affected) : expandedHeights(day, groups, affected));
        switchCards(groups, affected, hide);
        if (!anchor) return;

        let shift = 0;
        const shifts = new Map();
        for (const card of timelineCards) {
            shifts.set(card, shift);
            shift += heights.get(card) || 0;
        }
        const direction = hide ? -1 : 1;
        const anchorShift = shifts.get(anchor);
        window.scrollTo(0, startScroll + direction * anchorShift);
        if (reduced.matches) return;
        for (const [card, rect] of positions) {
            const delta = direction * (anchorShift - shifts.get(card));
            if (affected.has(card) || !delta || rect.bottom < startScroll - 200
                || rect.top > startScroll + height + 200) continue;
            const animation = card.animate([{ transform: "translateY(" + delta + "px)" }, { transform: "none" }],
                { duration: 200, easing: "ease-out" });
            moving.set(card, animation);
            animation.addEventListener("finish", () => moving.delete(card), { once: true });
        }
    }

    for (const day of document.querySelectorAll(".timeline-day")) {
        const controls = day.querySelector(".day-controls");
        const groups = [...day.querySelectorAll(".thread")].map(thread => ({
            thread,
            cards: [...thread.querySelectorAll(":scope > .entry")],
        }));
        const cards = groups.flatMap(group => group.cards);
        for (const [member, name] of [["ian", "Ian"], ["stella", "Stella"]]) {
            const ownCards = cards.filter(card => card.dataset.member === member);
            if (!ownCards.length) continue;
            const button = document.createElement("button");
            button.type = "button";
            button.className = "quiet";
            button.textContent = `收起 ${name}`;
            button.setAttribute("aria-expanded", "true");
            button.setAttribute("aria-controls", ownCards.map(card => card.id).join(" "));
            button.addEventListener("click", () => {
                const expanded = button.getAttribute("aria-expanded") === "true";
                fold(day, groups, ownCards, expanded);
                button.textContent = `${expanded ? "展开" : "收起"} ${name}`;
                button.setAttribute("aria-expanded", String(!expanded));
            });
            controls.append(button);
        }
    }

    const cloud = document.body.hasAttribute("data-cloud");
    const form = document.querySelector("#reader-search");
    if (!form) return;
    const query = form.elements.q;
    const searching = form.hasAttribute("data-searching");
    const shortcut = document.querySelector(".search-shortcut");
    const entries = [...document.querySelectorAll(".entry")];
    const key = "hearts2line.reading-position";
    const reloadKey = "hearts2line.reading-reload-position";
    let lastVisible;

    const checkDetails = document.querySelector(".sync-details");
    if (checkDetails && !cloud) {
        const wide = matchMedia("(min-width: 61rem)");
        checkDetails.open = wide.matches;
        wide.addEventListener("change", event => { checkDetails.open = event.matches; });
    }

    // The position belongs to this tab and contains no body text or search terms.
    function position() {
        const headingHeight = document.querySelector(".day-heading")?.offsetHeight || 0;
        const entry = entries.find(item => {
            if (item.hidden) return false;
            const rect = item.getBoundingClientRect();
            return rect.bottom > headingHeight && rect.top < window.innerHeight;
        });
        return {
            path: location.pathname + location.search,
            scroll: window.scrollY,
            anchor: entry?.dataset.eventId,
            top: entry?.getBoundingClientRect().top,
        };
    }

    function track() {
        const belowSearch = form.getBoundingClientRect().bottom <= 0;
        shortcut.classList.toggle("is-visible", belowSearch);
        if (!searching && belowSearch) lastVisible = position();
    }

    function resume(event) {
        try {
            const saved = JSON.parse(sessionStorage.getItem(key));
            if (!saved?.path) return;
            const target = new URL(saved.path, location.origin);
            if (target.origin !== location.origin || target.pathname !== "/" || target.searchParams.get("q")) return;
            sessionStorage.setItem(key, JSON.stringify({ ...saved, returning: true }));
            event.preventDefault();
            location.assign(target.href);
        } catch {
            // The regular GET form and clear link work with browser storage disabled.
        }
    }

    function save(storageKey, current, returning) {
        try {
            sessionStorage.setItem(storageKey, JSON.stringify({ ...current, returning }));
        } catch {
            // Reading works even if session storage is unavailable.
        }
    }

    window.hearts2lineReading = { save: () => save(reloadKey, position(), true) };

    function savedPosition(storageKey) {
        const saved = JSON.parse(sessionStorage.getItem(storageKey));
        sessionStorage.removeItem(storageKey);
        return saved?.returning && saved.path === location.pathname + location.search ? saved : null;
    }

    window.addEventListener("pageshow", () => {
        try {
            const reloaded = savedPosition(reloadKey);
            const returned = searching ? null : savedPosition(key);
            const saved = reloaded || returned;
            if (saved) {
                const anchor = entries.find(entry => entry.dataset.eventId === saved.anchor);
                requestAnimationFrame(() => {
                    const top = anchor ? window.scrollY + anchor.getBoundingClientRect().top - saved.top : saved.scroll;
                    window.scrollTo(0, top);
                });
            }
        } catch {
            // Browsing can continue if no saved position is available.
        }
        track();
    });
    window.addEventListener("scroll", track, { passive: true });
    window.addEventListener("resize", track);

    shortcut.addEventListener("click", () => {
        if (!searching) lastVisible = position();
        form.scrollIntoView({ block: "start" });
        query.focus({ preventScroll: true });
    });
    form.addEventListener("submit", event => {
        if (searching) {
            if (!query.value) resume(event);
        } else if (query.value) {
            save(key, lastVisible || position(), false);
        }
    });
    form.querySelector("[data-clear-search]")?.addEventListener("click", event => {
        if (!event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) resume(event);
    });
    if (document.body.hasAttribute("data-snapshot-loading")) {
        async function waitForSnapshot() {
            try {
                const response = await fetch("/__health", { cache: "no-store" });
                if (response.ok && (await response.json()).loading === false) {
                    window.hearts2lineReading.save();
                    window.location.reload();
                    return;
                }
            } catch {
                // Keep the current snapshot visible while the status is unavailable.
            }
            window.setTimeout(waitForSnapshot, 1000);
        }
        window.setTimeout(waitForSnapshot, 1000);
    }
})();
