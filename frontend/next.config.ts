import type { NextConfig } from "next";

const apiOrigin = process.env.ERP_API_ORIGIN ?? "http://localhost:8010";

const nextConfig: NextConfig = {
  async rewrites() {
    return [
      {
        source: "/api/:path*",
        destination: `${apiOrigin}/api/:path*`,
      },
    ];
  },
};

export default nextConfig;
