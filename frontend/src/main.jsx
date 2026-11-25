/** Bootstrap the React application after resolving the current cloud API tunnel. */
import {StrictMode} from "react";
import {createRoot} from "react-dom/client";
import "./index.css";
import App from "./App.jsx";
import {initializeApiUrl, TUNNEL_REFRESH_INTERVAL_MS} from "./api.js";

const rootElement = document.getElementById("root");

if (!rootElement) {
    throw new Error('Could not find the root element with id "root".');
}

async function startApplication() {
    // For CLOUD deployments this makes one uncached control-plane request to
    // discover the current random Quick Tunnel. All API requests issued after
    // render use the returned Cloudflare URL directly instead of Vercel.
    await initializeApiUrl();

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
