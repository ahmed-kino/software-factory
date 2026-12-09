import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Internal admin UI: every page reads live data from the factory API on the client,
  // so Cache Components / Partial Prefetching are left off.
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
