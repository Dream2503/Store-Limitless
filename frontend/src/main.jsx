/** Bootstrap the React application after resolving the current cloud API tunnel. */
import {StrictMode} from "react";
import {createRoot} from "react-dom/client";
import "./index.css";
import App from "./App.jsx";
import {restoreReloadIndicator} from "./pullToRefresh.js";
import {initializeApiUrl, installApiFetchRecovery, TUNNEL_REFRESH_INTERVAL_MS} from "./api.js";

const rootElement = document.getElementById("root");

if (!rootElement) {
    throw new Error('Could not find the root element with id "root".');
}

async function startApplication() {
    // Restore a pull-to-refresh indicator before asynchronous tunnel discovery.
    restoreReloadIndicator();
    // Install recovery before startup discovery. The registry request itself is
    // hosted on Vercel and is deliberately excluded by the recovery layer.
    installApiFetchRecovery();

    // Discover the current random Quick Tunnel before React issues API requests.
    await initializeApiUrl();

    // Background tabs may miss a backend restart or have their timer throttled.
    // Refresh immediately when the user returns to the app or restores its page.
    const refreshTunnelOnResume = () => {
        if (document.visibilityState === "visible") {
            void initializeApiUrl({force: true});
        }
    };
    document.addEventListener("visibilitychange", refreshTunnelOnResume);
    window.addEventListener("pageshow", refreshTunnelOnResume);

    createRoot(rootElement).render(
        <StrictMode>
            <App/>
        </StrictMode>,
    );

    // A Quick Tunnel URL changes when the backend restarts. Refresh the registry
    // periodically so already-open tabs switch to the new origin without a reload.
    if (TUNNEL_REFRESH_INTERVAL_MS > 0) {
        window.setInterval(() => {
            void initializeApiUrl({force: true});
        }, TUNNEL_REFRESH_INTERVAL_MS);
    }
}

void startApplication();
