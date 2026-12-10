/* Select an indicator in the existing compact HTML tables. The Dash Store
   is the only selection state; re-rendered rows recover their highlight
   from the server-rendered definition. No quote, membership or file writes. */
(function () {
    "use strict";
    let queued = false;
    function syncHighlight() {
        queued = false;
        const selected = document.querySelector(
            "#stored-indicator-definition [data-selected-indicator]"
        );
        const table = document.getElementById("indicators-panel");
        if (!selected || !table) return;
        const target = selected.dataset.selectedIndicator;
        table.querySelectorAll("tr[data-indicator-target]").forEach(row => {
            const active = row.dataset.indicatorTarget === target;
            row.classList.toggle("indicator-row-selected", active);
            const button = row.querySelector(".indicator-row-select");
            if (button) button.setAttribute("aria-pressed", String(active));
        });
    }
    function scheduleHighlight() {
        if (queued) return;
        queued = true;
        requestAnimationFrame(syncHighlight);
    }
    document.addEventListener("click", event => {
        const row = event.target.closest?.("#indicators-panel tr[data-indicator-target]");
        if (!row || !document.getElementById("stored-indicator-definition")) return;
        if (window.dash_clientside && window.dash_clientside.set_props) {
            window.dash_clientside.set_props("stored-indicator-plot-target", {
                data: row.dataset.indicatorTarget
            });
        }
    });
    // Native button activation by Enter/Space produces the same click event.
    // Watch child replacement, not our own class/ARIA attribute changes.
    const observer = new MutationObserver(scheduleHighlight);
    observer.observe(document.documentElement, {childList:true,subtree:true});
    scheduleHighlight();
}());
