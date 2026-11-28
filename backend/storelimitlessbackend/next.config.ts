import type {NextConfig} from "next";

const nextConfig: NextConfig = {/* config options here */
    experimental: {agentUpgrade: false, agentFeedback: false,},
    // DAV collection URLs must retain their trailing slash; redirects can
    // interfere with PROPFIND and other non-GET methods.
    skipTrailingSlashRedirect: true,
    cacheComponents: true,
    partialPrefetching: true,
    turbopack: {rules: {"*.css": {loaders: ["@tailwindcss/turbopack"], as: "*.css",},},},
};
export default nextConfig;
