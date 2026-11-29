import {defineConfig} from "vite";
import react from "@vitejs/plugin-react";

// Public certificate digest only; never package the Android keystore.
function androidAppLinks() {
    return {
        name: "storelimitless-android-app-links",
        apply: "build",
        generateBundle() {
            const fingerprint = process.env.STORELIMITLESS_APP_LINK_SHA256?.trim().toUpperCase();
            if (!fingerprint) return;
            if (!/^(?:[0-9A-F]{2}:){31}[0-9A-F]{2}$/.test(fingerprint)) {
                throw new Error("Invalid Android signing certificate SHA-256 fingerprint");
            }
            this.emitFile({
                type: "asset",
                fileName: ".well-known/assetlinks.json",
                source: JSON.stringify([{
                    relation: ["delegate_permission/common.handle_all_urls"],
                    target: {
                        namespace: "android_app",
                        package_name: "com.storelimitless.mobile",
                        sha256_cert_fingerprints: [fingerprint],
                    },
                }], null, 2) + "\n",
            });
        },
    };
}

export default defineConfig({
    plugins: [react(), androidAppLinks()],
    server: {
        host: "0.0.0.0",
        port: 5173,
        strictPort: true,
        allowedHosts: [".trycloudflare.com"],
    },
    build: {
        // The PDF.js parser is a large, on-demand feature. Keep its dedicated
        // lazy chunk separate from the application shell and allow that one
        // vendor chunk to be larger without hiding oversized entry bundles.
        chunkSizeWarningLimit: 1500,
        rollupOptions: {
            output: {
                manualChunks(id) {
                    const modulePath = id.replaceAll("\\", "/");
                    if (modulePath.includes("/node_modules/pdfjs-dist/")) return "pdf-viewer";
                    if (
                        modulePath.includes("/node_modules/react-router/")
                        || modulePath.includes("/node_modules/react-router-dom/")
                        || modulePath.includes("/node_modules/@remix-run/router/")
                    ) return "router";
                    if (
                        modulePath.includes("/node_modules/react/")
                        || modulePath.includes("/node_modules/react-dom/")
                        || modulePath.includes("/node_modules/scheduler/")
                    ) return "react-vendor";
                    return undefined;
                },
            },
        },
    },
});
