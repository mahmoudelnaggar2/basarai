const supabaseUrl = process.env.NEXT_PUBLIC_SUPABASE_URL;
const remotePatterns = [];

if (supabaseUrl) {
  const { protocol, hostname, port } = new URL(supabaseUrl);

  remotePatterns.push({
    protocol: protocol.replace(':', ''),
    hostname,
    port,
    pathname: '/storage/v1/object/public/**',
  });
}

/** @type {import('next').NextConfig} */
const nextConfig = {
  output: 'standalone',
  images: {
    remotePatterns,
  },
  async rewrites() {
    return {
      beforeFiles: [],
      afterFiles: [
        // Not in fallback: the /[brandId] page would catch /mcp first.
        // The MCP server, and the metadata that tells Agents where to sign in.
        {
          source: '/mcp',
          destination: 'http://127.0.0.1:8000/mcp',
        },
        {
          source: '/.well-known/oauth-protected-resource/:path*',
          destination:
            'http://127.0.0.1:8000/.well-known/oauth-protected-resource/:path*',
        },
      ],
      fallback: [
        {
          // Build-time destination. Standalone does not re-read next.config at
          // start, so this must match the container default BACKEND_PORT (8000).
          source: '/api/:path*',
          destination: 'http://127.0.0.1:8000/:path*',
        },
      ],
    };
  },
};

export default nextConfig;
