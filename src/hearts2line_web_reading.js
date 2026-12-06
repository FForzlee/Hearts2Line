(() => {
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
                for (const card of ownCards) card.hidden = expanded;
                for (const { thread, cards } of groups) {
                    thread.hidden = cards.every(card => card.hidden);
                }
                button.textContent = `${expanded ? "展开" : "收起"} ${name}`;
                button.setAttribute("aria-expanded", String(!expanded));
            });
            controls.append(button);
        }
    }

    if (document.body.hasAttribute("data-cloud")) return;
    const form = document.querySelector("#reader-search");
    if (!form) return;
    const query = form.elements.q;
    const searching = form.hasAttribute("data-searching");
    const shortcut = document.querySelector(".search-shortcut");
    const entries = [...document.querySelectorAll(".entry")];
    const key = "hearts2line.reading-position";
    let lastVisible;

    const checkDetails = document.querySelector(".sync-details");
    if (checkDetails) {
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
        shortcut.hidden = !belowSearch;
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

    window.addEventListener("pageshow", () => {
        if (!searching) {
            try {
                const saved = JSON.parse(sessionStorage.getItem(key));
                sessionStorage.removeItem(key);
                if (saved?.returning && saved.path === location.pathname + location.search) {
                    const anchor = entries.find(entry => entry.dataset.eventId === saved.anchor);
                    requestAnimationFrame(() => {
                        const top = anchor ? window.scrollY + anchor.getBoundingClientRect().top - saved.top : saved.scroll;
                        window.scrollTo(0, top);
                    });
                }
            } catch {
                // Browsing can continue if no saved position is available.
            }
        }
        track();
    });
    window.addEventListener("scroll", track, { passive: true });

    shortcut.addEventListener("click", () => {
        if (!searching) lastVisible = position();
        form.scrollIntoView({ block: "start" });
        query.focus({ preventScroll: true });
    });
    form.addEventListener("submit", event => {
        if (searching) {
            if (!query.value) resume(event);
        } else if (query.value) {
            try {
                sessionStorage.setItem(key, JSON.stringify(lastVisible || position()));
            } catch {
                // Searching still uses the ordinary local GET request.
            }
        }
    });
    form.querySelector("[data-clear-search]")?.addEventListener("click", event => {
        if (!event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) resume(event);
    });
})();
