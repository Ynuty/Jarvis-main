import { defineConfig, type Plugin } from "vite";

// file:// в Electron не отдаёт модуль и css с атрибутом crossorigin:
// страница остаётся белой, хотя окно уже открыто.
const stripCrossorigin: Plugin = {
  name: "strip-crossorigin",
  transformIndexHtml: (html) => html.replace(/ crossorigin/g, ""),
};

// base "./" — сборка открывается из файла внутри Electron (file://)
export default defineConfig({
  base: "./",
  plugins: [stripCrossorigin],
  server: { port: 5173, strictPort: true, host: "127.0.0.1" },
  build: { outDir: "dist", emptyOutDir: true, target: "es2022", assetsInlineLimit: 0 },
  test: {
    environment: "jsdom",
    include: ["../tests/app/**/*.test.ts"],
  },
});
