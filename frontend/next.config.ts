import type { NextConfig } from "next";

const config: NextConfig = {
  devIndicators: false,
  agentRules: false,
  output: process.env.NEXT_BUILD_STANDALONE === "1" ? "standalone" : undefined,
};
export default config;
