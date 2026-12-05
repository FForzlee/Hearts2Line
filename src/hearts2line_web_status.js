// This script is served only when a manually started check is running.
async function checkStatus() {
    try {
        const response = await fetch("/sync/status", { cache: "no-store" });
        if (response.ok && !(await response.json()).running) {
            window.location.reload();
            return;
        }
    } catch {
        // The reader remains usable if its status endpoint is temporarily unavailable.
    }
    window.setTimeout(checkStatus, 1200);
}
window.setTimeout(checkStatus, 500);
