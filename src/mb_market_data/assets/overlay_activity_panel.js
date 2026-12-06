(function () {
    "use strict";

    const bound = new WeakSet();

    function attach() {
        const shell = document.getElementById("dashboard-page");
        const slot = document.getElementById("activity-panel-slot");
        if (!shell || !slot || bound.has(slot)) return;
        bound.add(slot);

        const requestResize = () => requestAnimationFrame(() => {
            // Let Dash/Plotly perform its usual responsive resize. No server
            // figure callback or chart remount is needed.
            window.dispatchEvent(new Event("resize"));
        });
        const syncVisibility = () => {
            const closed = shell.dataset.panelsRetracted === "true";
            slot.inert = closed;
            if (closed && slot.contains(document.activeElement)) {
                document.activeElement.blur();
            }
            if (window.matchMedia("(prefers-reduced-motion: reduce), (max-width: 900px)").matches) {
                requestResize();
            }
        };

        // Native horizontal resizing writes an inline width. Retain that
        // width for all activities and keep their contents fixed-width during
        // both slide directions. Do not measure the animated clipping width.
        const syncManualWidth = () => {
            const raw = slot.style.width;
            if (!raw || !raw.endsWith("px")) return;
            const width = parseFloat(raw);
            if (!Number.isFinite(width)) return;
            const clamped = Math.max(260, Math.min(width, 600, window.innerWidth / 2));
            const value = clamped + "px";
            if (slot.style.getPropertyValue("--activity-panel-width") !== value) {
                slot.style.setProperty("--activity-panel-width", value);
            }
            if (raw !== value) slot.style.width = value;
        };
        new MutationObserver(syncManualWidth).observe(slot, {
            attributes: true, attributeFilter: ["style"]
        });
        new MutationObserver(syncVisibility).observe(shell, {
            attributes: true, attributeFilter: ["data-panels-retracted"]
        });
        slot.addEventListener("pointerdown", event => {
            if (event.target === slot) slot.dataset.manualResize = "true";
        });
        function finishManualResize() {
            if (slot.dataset.manualResize !== "true") return;
            delete slot.dataset.manualResize;
            requestResize();
        }
        window.addEventListener("pointerup", finishManualResize);
        window.addEventListener("pointercancel", finishManualResize);
        window.addEventListener("blur", finishManualResize);
        slot.addEventListener("transitionend", event => {
            if (event.target === slot && event.propertyName === "width") requestResize();
        });
        syncVisibility();
        syncManualWidth();
    }

    new MutationObserver(attach).observe(document.documentElement, {
        childList: true, subtree: true
    });
    attach();
}());
