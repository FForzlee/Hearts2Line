// This script is served only when a manually started check is running.
async function checkStatus() {
    try {
        const progress = document.getElementById("check-progress");
        const response = await fetch(progress ? "/check-progress" : "/sync/status", { cache: "no-store" });
        if (response.ok) {
            const status = await response.json();
            if (!status.running) {
                window.hearts2lineReading?.save();
                window.location.reload();
                return;
            }
            if (progress) progress.textContent = status.text;
        }
    } catch {
        // The reader remains usable if its status endpoint is temporarily unavailable.
    }
    window.setTimeout(checkStatus, 1200);
}
window.setTimeout(checkStatus, 500);
