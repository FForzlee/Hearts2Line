(() => {
    const themeButton = document.querySelector(".theme-switch");
    if (themeButton) {
        const key = "hearts2line.theme";
        const themes = ["system", "light", "dark"];
        const labels = ["跟随系统", "浅色", "深色"];
        let index = 0;
        try {
            index = Math.max(0, themes.indexOf(localStorage.getItem(key)));
        } catch { /* Storage may be disabled. */ }
        function renderTheme() {
            document.documentElement.dataset.theme = themes[index];
            themeButton.textContent = labels[index];
            themeButton.title = "切换至" + labels[(index + 1) % themes.length];
            themeButton.setAttribute("aria-label", "当前主题为" + labels[index] + "，" + themeButton.title);
        }
        themeButton.addEventListener("click", () => {
            index = (index + 1) % themes.length;
            renderTheme();
            try {
                localStorage.setItem(key, themes[index]);
            } catch { /* The selected theme still applies to this page. */ }
        });
        renderTheme();
        themeButton.hidden = false;
    }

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

    function fold(day, groups, hide) {
        for (const animation of moving.values()) animation.cancel();
        moving.clear();

        const startScroll = window.scrollY;
        const positions = new Map();
        let anchor;
        for (const card of timelineCards) {
            if (card.hidden || day.contains(card)) continue;
            const rect = card.getBoundingClientRect();
            if (rect.bottom < -200 || rect.top > window.innerHeight + 200) continue;
            positions.set(card, rect.top);
            if (!anchor && rect.top >= 0 && rect.top < window.innerHeight) anchor = card;
        }
        const dayTop = day.getBoundingClientRect().top;
        for (const { thread, cards } of groups) {
            thread.hidden = hide;
            for (const card of cards) card.hidden = hide;
        }

        // Measure real layout including thread padding, borders and gaps.
        // The browser may already have clamped scrollY when collapsing near the end.
        if (anchor) {
            const offset = anchor.getBoundingClientRect().top - positions.get(anchor);
            window.scrollTo(0, window.scrollY + offset);
        } else if (hide && dayTop < 0) {
            window.scrollTo(0, startScroll + dayTop);
        }
        if (reduced.matches) return;
        for (const [card, top] of positions) {
            const delta = top - card.getBoundingClientRect().top;
            if (Math.abs(delta) < 1 || Math.abs(delta) > window.innerHeight) continue;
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
        if (cards.length) {
            const button = document.createElement("button");
            button.type = "button";
            button.className = "quiet";
            button.textContent = `收起当天`;
            button.setAttribute("aria-expanded", "true");
            button.setAttribute("aria-controls", cards.map(card => card.id).join(" "));
            button.addEventListener("click", () => {
                const expanded = button.getAttribute("aria-expanded") === "true";
                fold(day, groups, expanded);
                button.textContent = `${expanded ? "展开" : "收起"}当天`;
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
