const isDev = process.env.NODE_ENV === "development";

/** Origins the browser calls. The API default mirrors lib/api.ts. */
function apiOrigins() {
  return [
    process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8000/api/v1",
    process.env.NEXT_PUBLIC_SUPABASE_URL,
  ].flatMap((url) => (url ? [new URL(url).origin] : []));
}

// Mainly limits where a page can send data, in case an answer slips markup past the renderer.
// Inline scripts stay allowed: Next's bootstrap needs them unless every response gets a nonce.
const contentSecurityPolicy = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${isDev ? " 'unsafe-eval'" : ""}`,
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data:",
  "font-src 'self'",
  `connect-src 'self' ${apiOrigins().join(" ")}${isDev ? " ws:" : ""}`,
  "object-src 'none'",
  "base-uri 'none'",
  "form-action 'self'",
  "frame-ancestors 'none'",
].join("; ");

/** @type {import('next').NextConfig} */
const nextConfig = {
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "Content-Security-Policy", value: contentSecurityPolicy },
          // A looked-up hostname can carry data too.
          { key: "X-DNS-Prefetch-Control", value: "off" },
        ],
      },
    ];
  },
};

export default nextConfig;
