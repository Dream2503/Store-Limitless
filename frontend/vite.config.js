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

// Local dev and preview use the same content negotiation as Vercel.
// A real document navigation stays in React; a media client gets a redirect.
function sharedMediaRedirect() {
    const install = server => {
        server.middlewares.use((req, res, next) => {
            if (!["GET", "HEAD"].includes(req.method || "")) return next();
            const match = /^\/s\/([A-Za-z0-9_-]{1,128})\/?(?:\?.*)?$/.exec(req.url || "");
            if (!match) return next();
            const acceptsHtml = /text\/html/i.test(String(req.headers.accept || ""));
            if (acceptsHtml && !req.headers.range && !/vlc/i.test(String(req.headers["user-agent"] || ""))) return next();
            let host;
            try {
                const incoming = new URL("http://" + req.headers.host);
                if (incoming.username || incoming.password || incoming.pathname !== "/" || incoming.search || incoming.hash) return next();
                host = incoming.hostname;
            } catch { return next(); }
            const scheme = req.socket.encrypted ? "https" : "http";
            const target = new URL(scheme + "://" + host + ":8000/public/stream/" + match[1]);
            target.searchParams.set("external", "1");
            res.writeHead(307, {"Location": target.href, "Cache-Control": "private, no-store", "Vary": "Accept, Range, User-Agent"});
            res.end();
        });
    };
    return {name:"storelimitless-shared-media", configureServer:install, configurePreviewServer:install};
}

export default defineConfig({
    plugins: [react(), androidAppLinks(), sharedMediaRedirect()],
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
