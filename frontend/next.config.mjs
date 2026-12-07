/** @type {import('next').NextConfig} */
const nextConfig = {
  // Standalone output keeps the Docker image small: `next start`
  // serves the built app with no dev dependencies at runtime.
  output: "standalone",
};
export default nextConfig;
