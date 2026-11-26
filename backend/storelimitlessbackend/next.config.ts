import type {NextConfig} from "next";

const nextConfig: NextConfig = {/* config options here */
    experimental: {agentUpgrade: false, agentFeedback: false,},
    cacheComponents: true,
    partialPrefetching: true,
    turbopack: {rules: {"*.css": {loaders: ["@tailwindcss/turbopack"], as: "*.css",},},},
};
export default nextConfig;
