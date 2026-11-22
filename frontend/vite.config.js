import {defineConfig} from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
    plugins: [react()],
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
