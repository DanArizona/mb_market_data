(function () {
    "use strict";

    // Expansion choices are local to this browser page, independent of the
    // Dash data refresh and the full clipboard export. Worker run IDs provide
    // stable keys even when a new worker joins an existing channel.
    const choices = new Map();
    const selector = "details.information-group[data-information-key]";
    let panel = null;
    let panelObserver = null;

    function reconcile() {
        if (!panel || !panel.isConnected) return;
        panel.querySelectorAll(selector).forEach(details => {
            const key = details.dataset.informationKey;
            if (!choices.has(key)) {
                choices.set(key, details.dataset.informationDefaultOpen === "true");
            }
            const desired = choices.get(key);
            if (details.open !== desired) details.open = desired;
        });
    }

    function attach() {
        const current = document.getElementById("sidebar-information");
        if (!current || current === panel) return;
        if (panelObserver) panelObserver.disconnect();
        panel = current;
        panelObserver = new MutationObserver(reconcile);
        panelObserver.observe(panel, {
            childList: true, subtree: true,
            attributes: true, attributeFilter: ["open", "data-information-key", "data-information-default-open"]
        });
        reconcile();
    }

    // Summary activation is accessible by mouse or keyboard. Capture the
    // choice synchronously before a refresh can replace/reset the element.
    document.addEventListener("click", event => {
        if (!(event.target instanceof Element)) return;
        const summary = event.target.closest("#sidebar-information details.information-group > summary");
        if (!summary) return;
        const details = summary.parentElement;
        if (!details.matches(selector)) return;
        event.preventDefault();
        const key = details.dataset.informationKey;
        const next = !details.open;
        choices.set(key, next);
        details.open = next;
    }, true);

    new MutationObserver(attach).observe(document.documentElement, {
        childList: true, subtree: true
    });
    attach();
}());
